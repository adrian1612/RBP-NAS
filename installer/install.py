"""Safe RBP-NAS installer coordinator.

The coordinator supports read-only planning, isolated verified staging, transactional
payload/runtime/configuration phases, and deliberately separate service activation.
"""
import argparse
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

if __package__ in {None, ""}:
    import archive
    import identity
    import preflight
    import sudoers
    import payload
    import runtime
    import configuration
    import activation
else:
    from . import archive, identity, preflight, sudoers, payload, runtime, configuration, activation


CONFIRMATION_PHRASE = "INSTALL RBP-NAS"
DEFAULT_STAGE_ROOT = Path("/var/tmp/rbp-nas-staging")


class InstallPlanError(RuntimeError):
    """Raised when installation prerequisites or confirmation are not satisfied."""


def build_install_plan(archive_path, checksum_path=None, *, username="admin",
                       app_dir="/opt/rbp-nas", expected_commit=None,
                       preflight_report=None, template_path=None):
    """Build a read-only plan; no staging or host changes occur."""
    report = preflight_report if preflight_report is not None else preflight.collect_preflight()
    if not isinstance(report, dict) or report.get("can_install") is not True:
        raise InstallPlanError("Read-only preflight did not approve installation; no changes were made.")
    try:
        selected_identity = identity.resolve_service_identity(username)
        selected_app_dir = identity.validate_app_dir(app_dir)
        template_file = Path(template_path) if template_path else Path(__file__).resolve().parents[1] / "deploy/rbp-nas.service.in"
        template = template_file.read_text(encoding="utf-8")
        rendered_unit = identity.render_systemd_unit(template, selected_identity, selected_app_dir)
        archive_service_template = (Path(__file__).resolve().parents[1] / "deploy/rbp-nas-archive.service.in").read_text(encoding="utf-8")
        archive_timer_template = (Path(__file__).resolve().parents[1] / "deploy/rbp-nas-archive.timer.in").read_text(encoding="utf-8")
        rendered_archive_service = identity.render_systemd_unit(archive_service_template, selected_identity, selected_app_dir)
        rendered_archive_timer = archive_timer_template
        if "@NAS_" in rendered_archive_timer:
            raise InstallPlanError("Archive timer template must not contain unresolved identity placeholders.")
        identity_json = identity.render_identity_config(selected_identity)
        sudoers_text = sudoers.render_sudoers_policy(selected_identity.username)
        archive_report = archive.verify_archive(
            archive_path, checksum_path, expected_commit=expected_commit
        )
    except (OSError, ValueError) as exc:
        raise InstallPlanError(str(exc)) from exc

    return {
        "product": "RBP-NAS",
        "mode": "verified-install-plan",
        "preflight": report,
        "identity": {
            "username": selected_identity.username,
            "uid": selected_identity.uid,
            "gid": selected_identity.gid,
            "group": selected_identity.group_name,
        },
        "app_dir": selected_app_dir,
        "archive": archive_report,
        "planned_host_changes": [
            {"path": selected_app_dir, "purpose": "application files and runtime"},
            {"path": "/etc/rbp-nas/identity.json", "purpose": "trusted helper identity"},
            {"path": "/etc/rbp-nas/rbp-nas.env", "purpose": "persistent application secret and runtime settings"},
            {"path": "/etc/rbp-nas/runtime-manifest.json", "purpose": "runtime ownership and dependency record"},
            {"path": "/var/lib/rbp-nas", "purpose": "service-owned registration and administrator credential state"},
            {"path": "/var/lib/rbp-nas/auth.json", "purpose": "salted administrator password hash"},
            {"path": "/opt/rbp-nas/backend/.venv", "purpose": "service-account Python runtime"},
            {"path": "/etc/systemd/system/rbp-nas.service", "purpose": "validated inactive dashboard service unit"},
            {"path": "/etc/systemd/system/rbp-nas-archive.service", "purpose": "validated inactive non-destructive archive worker unit"},
            {"path": "/etc/systemd/system/rbp-nas-archive.timer", "purpose": "validated inactive five-minute archive timer; not enabled"},
            {"path": "/var/lib/rbp-nas-installer-candidates/sudoers/rbp-nas", "purpose": "validated private inactive sudoers candidate"},
            {"path": "/usr/local/libexec/rbp-nas-storage", "purpose": "storage helper"},
            {"path": "/usr/local/libexec/rbp-nas-samba", "purpose": "Samba helper"},
        ],
        "activation": "separately confirmed; no activation occurs during planning or candidate installation",
        "_candidates": {
            "systemd": rendered_unit,
            "archive_service": rendered_archive_service,
            "archive_timer": rendered_archive_timer,
            "identity": identity_json,
            "sudoers": sudoers_text,
            "identity_record": selected_identity,
        },
    }


def _prepare_stage_parent(parent):
    parent = Path(os.path.abspath(parent))
    for component in (parent, *parent.parents):
        if component == Path("/"):
            break
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise InstallPlanError("Unable to inspect staging path safely.") from exc
        if stat.S_ISLNK(info.st_mode):
            raise InstallPlanError("Staging path must not contain symbolic links.")
    if not parent.exists():
        ancestor = parent.parent
        try:
            info = ancestor.lstat()
        except OSError as exc:
            raise InstallPlanError("Staging parent must exist or be directly beneath a trusted temporary directory.") from exc
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or not (stat.S_IMODE(info.st_mode) & stat.S_ISVTX)):
            raise InstallPlanError("A missing staging parent may only be created directly beneath a sticky temporary directory.")
        try:
            parent.mkdir(mode=0o700)
        except FileExistsError:
            pass
        except OSError as exc:
            raise InstallPlanError("Unable to create the private staging parent.") from exc
    try:
        info = parent.lstat()
    except OSError as exc:
        raise InstallPlanError("Staging parent is unavailable.") from exc
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022):
        raise InstallPlanError("Staging parent ownership or permissions are unsafe.")
    return parent


def stage_install(plan, archive_path, destination, *, confirmation):
    """Extract and render candidate files only after an explicit owner phrase."""
    if confirmation != CONFIRMATION_PHRASE:
        raise InstallPlanError(
            f"Explicit owner confirmation required: type '{CONFIRMATION_PHRASE}'. No files were staged."
        )
    if not isinstance(plan, dict) or plan.get("mode") != "verified-install-plan":
        raise InstallPlanError("A valid verified installation plan is required.")
    destination = Path(os.path.abspath(destination))
    _prepare_stage_parent(destination.parent)
    if destination.exists() or destination.is_symlink():
        try:
            info = destination.lstat()
            if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
                raise InstallPlanError("Existing staging directory ownership or permissions are unsafe.")
            package_dir = destination / "package"
            candidates = destination / "candidates"
            for directory in (package_dir, candidates):
                child_info = directory.lstat()
                if not stat.S_ISDIR(child_info.st_mode) or stat.S_ISLNK(child_info.st_mode):
                    raise InstallPlanError("Existing staging tree contains an unsafe directory.")
            expected_candidates = {
                "rbp-nas.service": plan["_candidates"]["systemd"].encode("utf-8"),
                "rbp-nas-archive.service": plan["_candidates"]["archive_service"].encode("utf-8"),
                "rbp-nas-archive.timer": plan["_candidates"]["archive_timer"].encode("utf-8"),
                "identity.json": plan["_candidates"]["identity"].encode("utf-8"),
                "rbp-nas.sudoers": plan["_candidates"]["sudoers"].encode("utf-8"),
            }
            for name, expected in expected_candidates.items():
                candidate = candidates / name
                candidate_info = candidate.lstat()
                if (not stat.S_ISREG(candidate_info.st_mode) or stat.S_ISLNK(candidate_info.st_mode)
                        or stat.S_IMODE(candidate_info.st_mode) != 0o600
                        or candidate.read_bytes() != expected):
                    raise InstallPlanError("Existing staged configuration differs from the verified installation plan.")
            with tempfile.TemporaryDirectory(prefix=".rbp-nas-stage-check-", dir=destination.parent) as temporary:
                verification = Path(temporary) / "package"
                archive.extract_verified_archive(
                    archive_path, verification,
                    expected_commit=plan["archive"]["manifest"]["commit"],
                )
                def snapshot(root):
                    directories, files = [], {}
                    for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
                        current_path = Path(current)
                        for name in dirnames:
                            item = current_path / name
                            item_info = item.lstat()
                            if not stat.S_ISDIR(item_info.st_mode) or stat.S_ISLNK(item_info.st_mode):
                                raise InstallPlanError("Existing staged package contains an unsafe directory.")
                            directories.append(str(item.relative_to(root)))
                        for name in filenames:
                            item = current_path / name
                            item_info = item.lstat()
                            if not stat.S_ISREG(item_info.st_mode) or stat.S_ISLNK(item_info.st_mode):
                                raise InstallPlanError("Existing staged package contains a link or special file.")
                            files[str(item.relative_to(root))] = (
                                item.read_bytes(), stat.S_IMODE(item_info.st_mode)
                            )
                    return sorted(directories), files
                if snapshot(package_dir) != snapshot(verification):
                    raise InstallPlanError("Existing staged package differs from the verified archive.")
            return {
                "state": "staging-already-current",
                "staging_directory": str(destination),
                "package": {
                    "staging_directory": str(package_dir),
                    "sha256": plan["archive"]["sha256"],
                    "manifest": plan["archive"]["manifest"],
                },
                "host_modified": False,
                "activation_performed": False,
            }
        except InstallPlanError:
            raise
        except (OSError, archive.ArchiveError) as exc:
            raise InstallPlanError("Existing staging directory is incomplete or cannot be verified; refusing to overwrite it.") from exc

    destination.mkdir(mode=0o700)
    try:
        staged = archive.extract_verified_archive(
            archive_path, destination / "package",
            expected_commit=plan["archive"]["manifest"]["commit"],
        )
        candidates = destination / "candidates"
        candidates.mkdir(mode=0o700)
        (candidates / "rbp-nas.service").write_text(plan["_candidates"]["systemd"], encoding="utf-8")
        (candidates / "rbp-nas-archive.service").write_text(plan["_candidates"]["archive_service"], encoding="utf-8")
        (candidates / "rbp-nas-archive.timer").write_text(plan["_candidates"]["archive_timer"], encoding="utf-8")
        (candidates / "identity.json").write_text(plan["_candidates"]["identity"], encoding="utf-8")
        (candidates / "rbp-nas.sudoers").write_text(plan["_candidates"]["sudoers"], encoding="utf-8")
        for path in candidates.iterdir():
            path.chmod(0o600)
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return {
        "state": "staged-not-installed",
        "staging_directory": str(destination),
        "package": staged,
        "candidate_files": [str(path) for path in sorted(candidates.iterdir())],
        "host_modified": False,
        "activation_performed": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Install RBP-NAS in separately confirmed phases; service activation requires separate explicit confirmation.")
    parser.add_argument("--archive", required=True, help="Deployment .tar.gz archive.")
    parser.add_argument("--checksum", help="Detached .sha256 file; defaults to ARCHIVE.sha256.")
    parser.add_argument("--username", default="admin", help="Existing non-root Linux account (default: admin).")
    parser.add_argument("--app-dir", default="/opt/rbp-nas")
    parser.add_argument("--expected-commit")
    parser.add_argument("--stage-dir", default=str(DEFAULT_STAGE_ROOT / "pending"))
    parser.add_argument("--confirm", help=f"Required exact owner confirmation phrase: {CONFIRMATION_PHRASE}")
    parser.add_argument("--install-core", action="store_true", help="Install static core files transactionally; does not install packages or activate services.")
    parser.add_argument("--install-core-confirm", help="Required exact phrase: INSTALL RBP-NAS CORE FILES")
    parser.add_argument("--provision-runtime", action="store_true", help="Create the selected service account Python virtual environment.")
    parser.add_argument("--runtime-confirm", help="Required exact phrase: PROVISION RBP-NAS PYTHON RUNTIME")
    parser.add_argument("--install-config", action="store_true", help="Install and validate inactive systemd/sudoers candidates.")
    parser.add_argument("--activate", action="store_true", help="Publish the restricted sudo policy and activate the service after all install phases.")
    parser.add_argument("--activation-confirm", help="Required exact phrase: ACTIVATE RBP-NAS SERVICES")
    parser.add_argument("--listen-address", default="127.0.0.1", help="Loopback by default; optionally bind to a specific private LAN or Tailscale interface IP.")
    parser.add_argument("--config-confirm", help="Required exact phrase: INSTALL RBP-NAS CONFIGURATION")
    parser.add_argument("--archive-units-confirm", help="Required exact phrase: INSTALL RBP-NAS ARCHIVE UNITS")
    args = parser.parse_args(argv)
    try:
        plan = build_install_plan(
            args.archive, args.checksum, username=args.username, app_dir=args.app_dir,
            expected_commit=args.expected_commit,
        )
        public_plan = {key: value for key, value in plan.items() if not key.startswith("_")}
        print(json.dumps(public_plan, indent=2))
        if args.install_core and os.geteuid() != 0:
            raise InstallPlanError("--install-core must be run as root; no staging or host files were created.")
        if args.install_core and args.install_core_confirm != "INSTALL RBP-NAS CORE FILES":
            raise InstallPlanError("Explicit owner confirmation required: INSTALL RBP-NAS CORE FILES.")
        if args.provision_runtime and not args.install_core:
            raise InstallPlanError("--provision-runtime requires --install-core.")
        if args.provision_runtime and args.runtime_confirm != "PROVISION RBP-NAS PYTHON RUNTIME":
            raise InstallPlanError("Explicit owner confirmation required: PROVISION RBP-NAS PYTHON RUNTIME.")
        if args.install_config and not args.provision_runtime:
            raise InstallPlanError("--install-config requires --provision-runtime.")
        if args.install_config and args.config_confirm != "INSTALL RBP-NAS CONFIGURATION":
            raise InstallPlanError("Explicit owner confirmation required: INSTALL RBP-NAS CONFIGURATION.")
        if args.install_config and args.archive_units_confirm != "INSTALL RBP-NAS ARCHIVE UNITS":
            raise InstallPlanError("Explicit owner confirmation required: INSTALL RBP-NAS ARCHIVE UNITS.")
        if args.activate and not args.install_config:
            raise InstallPlanError("--activate requires --install-config in the same verified installation run.")
        if args.activate and args.activation_confirm != activation.CONFIRMATION_PHRASE:
            raise InstallPlanError(f"Explicit owner confirmation required: {activation.CONFIRMATION_PHRASE}.")
        if args.confirm is not None:
            result = stage_install(plan, args.archive, args.stage_dir, confirmation=args.confirm)
            print(json.dumps(result, indent=2))
            if args.install_core:
                installed = payload.install_core_payload(
                    result["package"]["staging_directory"],
                    plan["_candidates"]["identity_record"],
                    app_dir=args.app_dir,
                    confirmation=args.install_core_confirm,
                )
                print(json.dumps(installed, indent=2))
                if args.provision_runtime:
                    provisioned = runtime.provision_runtime(
                        plan["_candidates"]["identity_record"], app_dir=args.app_dir,
                    )
                    print(json.dumps(provisioned, indent=2))
                    if args.install_config:
                        configured = configuration.install_configuration_candidates(
                            plan["_candidates"]["systemd"], plan["_candidates"]["sudoers"],
                            confirmation=args.config_confirm,
                        )
                        print(json.dumps(configured, indent=2))
                        archive_units = configuration.install_archive_unit_candidates(
                            plan["_candidates"]["archive_service"], plan["_candidates"]["archive_timer"],
                            confirmation=args.archive_units_confirm,
                        )
                        print(json.dumps(archive_units, indent=2))
                        if args.activate:
                            activated = activation.activate_services(
                                username=plan["identity"]["username"],
                                expected_unit_content=plan["_candidates"]["systemd"],
                                confirmation=args.activation_confirm,
                                listen_address=args.listen_address,
                            )
                            print(json.dumps(activated, indent=2))
        elif args.install_core:
            raise InstallPlanError("--install-core requires --confirm to stage the verified archive first.")
        else:
            print(f"\nNo files staged. Review the plan, then rerun with --confirm '{CONFIRMATION_PHRASE}'.")
    except (InstallPlanError, archive.ArchiveError, payload.PayloadInstallError,
            runtime.RuntimeProvisionError, configuration.ConfigurationInstallError,
            activation.ActivationError) as exc:
        print(f"RBP-NAS installer stopped safely: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
