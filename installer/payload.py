"""Transactional installation of the static RBP-NAS core payload.

This phase installs application source/assets, fixed privileged helpers, and
root-controlled account identity metadata. It deliberately does not install
packages, write systemd/sudoers policy, or activate/start services.
"""
import hashlib
import json
import os
import re
import stat
from pathlib import Path

if __package__ in {None, ""}:
    import identity
    from transaction import FileTransaction, TransactionError
else:
    from . import identity
    from .transaction import FileTransaction, TransactionError


HELPER_NAMES = ("rbp-nas-storage", "rbp-nas-samba")
MANIFEST_NAME = "install-manifest.json"
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


class PayloadInstallError(RuntimeError):
    """Raised when a static payload cannot be installed safely."""


def _safe_directory(path, *, required_owner=None):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as exc:
        raise PayloadInstallError(f"Required installation directory is unavailable: {path}") from exc
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise PayloadInstallError(f"Installation path is not a real directory: {path}")
    if required_owner is not None and info.st_uid != required_owner:
        raise PayloadInstallError(f"Installation directory has unexpected ownership: {path}")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise PayloadInstallError(f"Installation directory is group/world writable: {path}")
    return path


def _collect_package(package_root):
    root = Path(package_root)
    _safe_directory(root)
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise PayloadInstallError("Verified package manifest is missing.")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PayloadInstallError("Staged package manifest is unreadable.") from exc
    if (not isinstance(manifest, dict) or manifest.get("product") != "RBP-NAS"
            or manifest.get("manifest_version") != 1
            or not isinstance(manifest.get("commit"), str)
            or not COMMIT_RE.fullmatch(manifest["commit"])
            or not isinstance(manifest.get("package_version"), str)
            or not manifest["package_version"]):
        raise PayloadInstallError("Staged package manifest is invalid.")

    directories = []
    files = []
    for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        for name in list(dirnames):
            item = current_path / name
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise PayloadInstallError("Staged package contains a link or non-directory entry.")
            directories.append(item.relative_to(root))
        for name in filenames:
            item = current_path / name
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise PayloadInstallError("Staged package contains a link or special file.")
            files.append(item.relative_to(root))

    required = {
        Path("manifest.json"), Path("backend/run.py"),
        Path("backend/requirements.txt"), Path("frontend/dist/index.html"),
        *(Path("backend/helpers") / name for name in HELPER_NAMES),
    }
    if not required.issubset(set(files)):
        raise PayloadInstallError("Staged package is missing required core application or helper files.")

    for helper in HELPER_NAMES:
        source = root / "backend/helpers" / helper
        try:
            compile(source.read_text(encoding="utf-8"), str(source), "exec")
        except (OSError, UnicodeError, SyntaxError) as exc:
            raise PayloadInstallError(f"Privileged helper failed Python syntax validation: {helper}") from exc

    return manifest, sorted(set(directories), key=lambda item: (len(item.parts), str(item))), sorted(files)


def install_core_payload(package_root, service_identity, *, confirmation,
                         app_dir="/opt/rbp-nas", config_dir="/etc/rbp-nas",
                         libexec_dir="/usr/local/libexec",
                         backup_root="/var/lib/rbp-nas-installer-backups"):
    """Install static core files transactionally; no packages or service activation."""
    if confirmation != "INSTALL RBP-NAS CORE FILES":
        raise PayloadInstallError("Explicit owner confirmation required: INSTALL RBP-NAS CORE FILES.")
    identity.validate_identity(service_identity)
    app_dir = Path(identity.validate_app_dir(str(app_dir)))
    config_dir = Path(config_dir)
    libexec_dir = Path(libexec_dir)
    backup_root = Path(backup_root)
    if not all(path.is_absolute() and path == Path(os.path.abspath(path))
               for path in (config_dir, libexec_dir, backup_root)):
        raise PayloadInstallError("Installer directories must be normalized absolute paths.")
    if app_dir.exists() or app_dir.is_symlink():
        raise PayloadInstallError("Application destination already exists; refusing to merge or overwrite it.")
    _safe_directory(app_dir.parent, required_owner=os.geteuid())
    _safe_directory(config_dir.parent, required_owner=os.geteuid())
    _safe_directory(libexec_dir, required_owner=os.geteuid())
    if config_dir.exists():
        _safe_directory(config_dir, required_owner=os.geteuid())

    manifest, directories, files = _collect_package(package_root)
    helper_sources = {name: Path(package_root) / "backend/helpers" / name for name in HELPER_NAMES}
    identity_target = config_dir / "identity.json"
    install_manifest_target = config_dir / MANIFEST_NAME
    collisions = [path for path in (
        *(libexec_dir / name for name in HELPER_NAMES),
        identity_target, install_manifest_target,
    ) if path.exists() or path.is_symlink()]
    if collisions:
        raise PayloadInstallError(
            "Installer-owned destination already exists; no files were changed: "
            + ", ".join(str(path) for path in collisions)
        )

    file_records = []
    for relative in files:
        source = Path(package_root) / relative
        mode = 0o755 if source.stat().st_mode & 0o111 else 0o644
        content = source.read_bytes()
        file_records.append({
            "path": str(app_dir / relative),
            "mode": mode,
            "sha256": hashlib.sha256(content).hexdigest(),
        })
    for name, source in helper_sources.items():
        content = source.read_bytes()
        file_records.append({
            "path": str(libexec_dir / name), "mode": 0o755,
            "sha256": hashlib.sha256(content).hexdigest(),
        })
    identity_content = identity.render_identity_config(service_identity).encode("utf-8")
    file_records.append({
        "path": str(identity_target), "mode": 0o644,
        "sha256": hashlib.sha256(identity_content).hexdigest(),
    })
    install_manifest = {
        "product": "RBP-NAS",
        "manifest_version": 1,
        "package_version": manifest["package_version"],
        "commit": manifest["commit"],
        "service_user": service_identity.username,
        "files": sorted(file_records, key=lambda item: item["path"]),
    }
    install_manifest_content = (json.dumps(install_manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")

    allowed_roots = tuple(dict.fromkeys((app_dir.parent, config_dir.parent, libexec_dir.parent)))
    try:
        with FileTransaction(backup_root, allowed_roots=allowed_roots) as transaction:
            transaction.create_directory(app_dir, mode=0o755)
            for relative in directories:
                transaction.create_directory(app_dir / relative, mode=0o755)
            if not config_dir.exists():
                transaction.create_directory(config_dir, mode=0o750)
            for relative in files:
                source = Path(package_root) / relative
                mode = 0o755 if source.stat().st_mode & 0o111 else 0o644
                transaction.replace_file(app_dir / relative, source.read_bytes(), mode=mode)
            for name, source in helper_sources.items():
                transaction.replace_file(libexec_dir / name, source.read_bytes(), mode=0o755)
            transaction.replace_file(identity_target, identity_content, mode=0o644)
            transaction.replace_file(install_manifest_target, install_manifest_content, mode=0o600)
            backup = transaction.commit()
    except (OSError, TransactionError) as exc:
        raise PayloadInstallError(f"Core payload transaction failed ({exc}); rollback was attempted.") from exc

    return {
        "state": "core-files-installed-awaiting-runtime",
        "app_dir": str(app_dir),
        "config_dir": str(config_dir),
        "libexec_dir": str(libexec_dir),
        "backup": backup,
        "file_count": len(file_records),
        "service_activation": "not performed",
        "sudoers_activation": "not performed",
        "packages_installed": False,
    }
