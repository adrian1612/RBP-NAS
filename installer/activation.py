"""Explicit, rollback-aware activation of the RBP-NAS systemd service."""
import ipaddress
import json
import os
import re
import stat
import subprocess
import urllib.request
from pathlib import Path

if __package__ in {None, ""}:
    import sudoers
    import validators
    from transaction import FileTransaction
else:
    from . import sudoers, validators
    from .transaction import FileTransaction

CONFIRMATION_PHRASE = "ACTIVATE RBP-NAS SERVICES"
SYSTEMCTL = "/usr/bin/systemctl"
SUDO = "/usr/bin/sudo"
SERVICE_NAME = "rbp-nas.service"
SUDOERS_NAME = "rbp-nas"
SUDOERS_MODE = 0o440
ENV_PATH = Path("/etc/rbp-nas/rbp-nas.env")
HEALTH_URL = "http://127.0.0.1:5000/api/health"
COMMAND_TIMEOUT = 30


class ActivationError(RuntimeError):
    """Raised when activation or its rollback cannot be completed safely."""


def _validate_listen_address(value):
    if not isinstance(value, str):
        raise ActivationError("Listen address must be an IP address.")
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ActivationError("Listen address must be a literal IP address, not a hostname.") from exc
    if address.is_unspecified or address.is_multicast or address.is_link_local:
        raise ActivationError("Listen address must be loopback or a specific private LAN address.")
    tailscale_shared = address.version == 4 and address in ipaddress.ip_network("100.64.0.0/10")
    if not address.is_loopback and not tailscale_shared and (address.is_global or not address.is_private):
        raise ActivationError("Public or non-private listen addresses are not allowed.")
    return str(address)


def _safe_regular_file(path, *, expected_mode=None, max_bytes=128 * 1024):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as exc:
        raise ActivationError(f"Required installer file is unavailable: {path}") from exc
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise ActivationError(f"Installer file must be a regular non-symlink file: {path}")
    for parent in path.parents:
        if parent == Path("/"):
            break
        try:
            parent_info = parent.lstat()
        except OSError as exc:
            raise ActivationError(f"Installer file parent is unavailable: {parent}") from exc
        if not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode):
            raise ActivationError(f"Installer file path contains an unsafe parent: {parent}")
    if info.st_uid != os.geteuid() or info.st_size > max_bytes:
        raise ActivationError(f"Installer file ownership or size is unsafe: {path}")
    if expected_mode is not None and stat.S_IMODE(info.st_mode) != expected_mode:
        raise ActivationError(f"Installer file permissions are unsafe: {path}")
    return info


def _safe_root_directory(path):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as exc:
        raise ActivationError(f"Required system directory is unavailable: {path}") from exc
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise ActivationError(f"System path must be a real directory: {path}")
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022:
        raise ActivationError(f"System directory ownership or permissions are unsafe: {path}")
    return path


def _updated_environment(path, listen_address):
    info = _safe_regular_file(path, max_bytes=64 * 1024)
    if stat.S_IMODE(info.st_mode) & 0o027:
        raise ActivationError("Runtime environment file must not be group-writable or accessible by other users.")
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ActivationError("Runtime environment file is unavailable or invalid UTF-8.") from exc
    lines = raw.splitlines()
    matches = [line for line in lines if line.startswith("NAS_HOST=")]
    if len(matches) > 1:
        raise ActivationError("Runtime environment contains duplicate NAS_HOST settings.")
    if matches:
        lines = [line for line in lines if not line.startswith("NAS_HOST=")]
    lines.append(f"NAS_HOST={listen_address}")
    return ("\n".join(lines) + "\n").encode("utf-8"), info


def _run(runner, command, *, timeout=COMMAND_TIMEOUT, stage="activation"):
    try:
        result = runner(command, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ActivationError(f"{stage} command timed out.") from exc
    except OSError as exc:
        raise ActivationError(f"{stage} command is unavailable.") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "command failed").strip()
        detail = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", detail)[:1200]
        raise ActivationError(f"{stage} failed: {detail}")
    return result


def _check_health(checker, url):
    try:
        response = checker(url, timeout=5)
        payload = json.loads(response.decode("utf-8") if isinstance(response, bytes) else response)
    except Exception as exc:
        raise ActivationError("Local RBP-NAS health endpoint did not return valid JSON.") from exc
    if not isinstance(payload, dict) or payload.get("status") != "ok" or payload.get("service") != "rbp-nas-api":
        raise ActivationError("Local RBP-NAS health endpoint returned an unexpected response.")


def _http_health(url, *, timeout):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        if response.status != 200:
            raise ActivationError("Local RBP-NAS health endpoint did not return HTTP 200.")
        return response.read(4096)


def _sudo_checks(username):
    samples = (
        ("/usr/local/libexec/rbp-nas-storage", "inventory"),
        ("/usr/local/libexec/rbp-nas-storage", "mount", "0000000000000000", "ntfs", "activation-check"),
        ("/usr/local/libexec/rbp-nas-storage", "unmount", "0000000000000000", "ntfs", "activation-check"),
        ("/usr/local/libexec/rbp-nas-storage", "role-mount", "activation-check", "0000000000000000", "ntfs", ""),
        ("/usr/local/libexec/rbp-nas-storage", "role-unmount", "activation-check", "0000000000000000", "ntfs", ""),
        ("/usr/local/libexec/rbp-nas-samba", "add", "0000000000000000", "activation-check"),
        ("/usr/local/libexec/rbp-nas-samba", "remove", "0000000000000000", "activation-check"),
        ("/usr/local/libexec/rbp-nas-samba", "status", "0000000000000000", "activation-check"),
        ("/usr/local/libexec/rbp-nas-samba", "disconnect", "0000000000000000", "activation-check"),
    )
    return [[SUDO, "-n", "-l", "-U", username, *sample] for sample in samples]


def activate_services(*, username, expected_unit_content, confirmation, listen_address="127.0.0.1",
                      systemd_dir=validators.SYSTEMD_UNIT_DIR,
                      sudoers_candidate_dir=validators.SUDOERS_CANDIDATE_DIR,
                      sudoers_live_dir="/etc/sudoers.d",
                      environment_path=ENV_PATH,
                      backup_root="/var/lib/rbp-nas-installer-backups",
                      runner=subprocess.run, health_checker=_http_health,
                      effective_uid=None):
    """Activate the service after explicit confirmation; retain a retryable journal on failed cleanup."""
    if confirmation != CONFIRMATION_PHRASE:
        raise ActivationError(f"Explicit owner confirmation required: {CONFIRMATION_PHRASE}.")
    if (not isinstance(username, str) or not sudoers.USERNAME_PATTERN.fullmatch(username)
            or username == "root"):
        raise ActivationError("A valid non-root service account is required.")
    if (os.geteuid() if effective_uid is None else effective_uid) != 0:
        raise ActivationError("Service activation must be run as root.")
    listen_address = _validate_listen_address(listen_address)

    systemd_dir = _safe_root_directory(systemd_dir)
    sudoers_live_dir = _safe_root_directory(sudoers_live_dir)
    candidate_dir = Path(sudoers_candidate_dir)
    _safe_root_directory(candidate_dir.parent)
    _safe_root_directory(candidate_dir)
    unit = systemd_dir / SERVICE_NAME
    candidate = candidate_dir / SUDOERS_NAME
    live_policy = sudoers_live_dir / SUDOERS_NAME
    _safe_regular_file(unit, expected_mode=0o644)
    _safe_regular_file(candidate, expected_mode=SUDOERS_MODE)
    if candidate.read_text(encoding="utf-8") != sudoers.render_sudoers_policy(username):
        raise ActivationError("Private sudoers candidate does not match the fixed least-privilege policy.")
    if not isinstance(expected_unit_content, str) or not expected_unit_content.strip():
        raise ActivationError("The exact rendered systemd unit candidate is required for activation.")
    unit_text = unit.read_text(encoding="utf-8")
    if unit_text != expected_unit_content:
        raise ActivationError("Installed systemd unit differs from the verified rendered candidate.")
    env_content, env_info = _updated_environment(environment_path, listen_address)

    if live_policy.exists() or live_policy.is_symlink():
        try:
            policy_info = live_policy.lstat()
            if (not stat.S_ISREG(policy_info.st_mode) or stat.S_ISLNK(policy_info.st_mode)
                    or policy_info.st_uid != os.geteuid()
                    or stat.S_IMODE(policy_info.st_mode) != SUDOERS_MODE):
                raise ActivationError("An existing RBP-NAS sudoers policy has unsafe type, ownership, or permissions.")
            if live_policy.read_bytes() != candidate.read_bytes():
                raise ActivationError("An existing RBP-NAS sudoers policy differs from the verified candidate; refusing to overwrite.")
            if Path(environment_path).read_bytes() != env_content:
                raise ActivationError("An existing active installation has a different runtime bind configuration; refusing to overwrite.")
        except ActivationError:
            raise
        except OSError as exc:
            raise ActivationError("Existing activation state cannot be safely verified.") from exc
        try:
            _run(runner, [validators.VISUDO, "-cf", str(live_policy)], stage="Existing live sudoers validation")
            for command in _sudo_checks(username):
                _run(runner, command, stage="Existing restricted helper authorization check")
            _run(runner, [SYSTEMCTL, "is-enabled", "--quiet", SERVICE_NAME], stage="existing service enabled-state verification")
            _run(runner, [SYSTEMCTL, "is-active", "--quiet", SERVICE_NAME], stage="existing service active-state verification")
            health_host = f"[{listen_address}]" if ":" in listen_address else listen_address
            _check_health(health_checker, f"http://{health_host}:5000/api/health")
        except ActivationError as exc:
            raise ActivationError(
                f"An RBP-NAS activation already exists but is not fully enabled, active, and healthy; "
                f"automatic repair is disabled. {exc}"
            ) from exc
        return {
            "state": "service-already-active-and-healthy",
            "service": SERVICE_NAME, "service_user": username,
            "listen_address": listen_address,
            "health_endpoint": f"http://{health_host}:5000/api/health",
            "sudoers_policy": str(live_policy),
            "sudoers_permissions_checked": len(_sudo_checks(username)),
            "host_modified": False, "systemd_reloaded": False,
            "service_enabled": True, "service_started": True,
            "health_verified": True,
        }

    health_host = f"[{listen_address}]" if ":" in listen_address else listen_address
    health_url = f"http://{health_host}:5000/api/health"

    try:
        validators.validate_systemd_candidate(unit)
        validators.validate_sudoers_candidate(candidate)
    except validators.CandidateValidationError as exc:
        raise ActivationError(f"Inactive configuration candidate validation failed: {exc}") from exc

    transaction = FileTransaction(
        backup_root,
        allowed_roots=(sudoers_live_dir, Path(environment_path).parent),
        metadata={"purpose": "service-activation", "service": SERVICE_NAME},
    )
    transaction.__enter__()
    daemon_reloaded = False
    service_may_be_active = False
    try:
        transaction.replace_file(
            environment_path, env_content,
            mode=stat.S_IMODE(env_info.st_mode),
            uid=env_info.st_uid if env_info.st_uid != os.geteuid() else None,
            gid=env_info.st_gid if env_info.st_gid != os.getegid() else None,
        )
        transaction.replace_file(live_policy, candidate.read_bytes(), mode=SUDOERS_MODE)
        _run(runner, [validators.VISUDO, "-cf", str(live_policy)], stage="Live sudoers validation")
        for command in _sudo_checks(username):
            _run(runner, command, stage="Restricted helper authorization check")
        _run(runner, [SYSTEMCTL, "daemon-reload"], stage="systemd daemon-reload")
        daemon_reloaded = True
        service_may_be_active = True
        _run(runner, [SYSTEMCTL, "enable", "--now", SERVICE_NAME], stage="service enable/start")
        _run(runner, [SYSTEMCTL, "is-active", "--quiet", SERVICE_NAME], stage="service active-state verification")
        _check_health(health_checker, health_url)
        backup = transaction.commit()
    except Exception as original:
        cleanup_errors = []
        if service_may_be_active:
            try:
                _run(runner, [SYSTEMCTL, "disable", "--now", SERVICE_NAME], stage="service rollback")
            except Exception as exc:
                cleanup_errors.append(str(exc))
        if daemon_reloaded:
            try:
                _run(runner, [SYSTEMCTL, "daemon-reload"], stage="systemd rollback reload")
            except Exception as exc:
                cleanup_errors.append(str(exc))
        if not cleanup_errors:
            try:
                transaction.rollback()
            except Exception as exc:
                cleanup_errors.append(f"transaction rollback: {exc}")
        if cleanup_errors:
            raise ActivationError(
                f"{original}; rollback is incomplete and the transaction journal was retained where possible: "
                + "; ".join(cleanup_errors)
            ) from original
        raise ActivationError(f"{original}; service activation was rolled back.") from original

    return {
        "state": "service-active-and-healthy",
        "service": SERVICE_NAME,
        "service_user": username,
        "listen_address": listen_address,
        "health_endpoint": health_url,
        "sudoers_policy": str(live_policy),
        "sudoers_permissions_checked": len(_sudo_checks(username)),
        "backup": backup,
        "systemd_reloaded": True,
        "service_enabled": True,
        "service_started": True,
        "health_verified": True,
        "warning": "Existing independent sudo rules for this account are not audited by this activation step.",
    }
