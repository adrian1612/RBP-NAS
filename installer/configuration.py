"""Install and validate final systemd/sudoers candidates without activation."""
import os
import stat
from pathlib import Path

if __package__ in {None, ""}:
    import validators
    from transaction import FileTransaction, TransactionError
else:
    from . import validators
    from .transaction import FileTransaction, TransactionError


class ConfigurationInstallError(RuntimeError):
    """Raised when final configuration candidates cannot be installed safely."""


def _safe_directory(path):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as exc:
        raise ConfigurationInstallError(f"Configuration directory is unavailable: {path}") from exc
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise ConfigurationInstallError(f"Configuration path is not a real directory: {path}")
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022:
        raise ConfigurationInstallError(f"Configuration directory ownership or permissions are unsafe: {path}")
    return path


def install_configuration_candidates(systemd_content, sudoers_content, *, confirmation,
                                      systemd_dir=validators.SYSTEMD_UNIT_DIR,
                                      sudoers_dir=validators.SUDOERS_DIR,
                                      backup_root="/var/lib/rbp-nas-installer-backups"):
    """Transactionally install both candidates and validate before committing."""
    if confirmation != "INSTALL RBP-NAS CONFIGURATION":
        raise ConfigurationInstallError(
            "Explicit owner confirmation required: INSTALL RBP-NAS CONFIGURATION."
        )
    if not isinstance(systemd_content, str) or not systemd_content.strip():
        raise ConfigurationInstallError("Systemd candidate content must be non-empty text.")
    if not isinstance(sudoers_content, str) or not sudoers_content.strip():
        raise ConfigurationInstallError("Sudoers candidate content must be non-empty text.")
    if len(systemd_content.encode("utf-8")) > validators.MAX_CANDIDATE_BYTES:
        raise ConfigurationInstallError("Systemd candidate exceeds the size limit.")
    if len(sudoers_content.encode("utf-8")) > validators.MAX_CANDIDATE_BYTES:
        raise ConfigurationInstallError("Sudoers candidate exceeds the size limit.")

    systemd_dir = _safe_directory(systemd_dir)
    sudoers_dir = _safe_directory(sudoers_dir)
    unit = systemd_dir / "rbp-nas.service"
    policy = sudoers_dir / "rbp-nas"
    if any(path.exists() or path.is_symlink() for path in (unit, policy)):
        raise ConfigurationInstallError(
            "An RBP-NAS systemd or sudoers destination already exists; refusing to overwrite it."
        )

    try:
        with FileTransaction(
            backup_root, allowed_roots=(systemd_dir, sudoers_dir),
        ) as transaction:
            transaction.replace_file(unit, systemd_content.encode("utf-8"), mode=0o644)
            systemd_result = validators.validate_systemd_candidate(unit)
            transaction.replace_file(policy, sudoers_content.encode("utf-8"), mode=0o440)
            sudoers_result = validators.validate_sudoers_candidate(policy)
            backup = transaction.commit()
    except (OSError, TransactionError, validators.CandidateValidationError) as exc:
        raise ConfigurationInstallError(
            f"Configuration candidate installation/validation failed ({exc}); rollback was attempted."
        ) from exc

    return {
        "state": "configuration-installed-and-validated-inactive",
        "systemd_unit": str(unit),
        "sudoers_policy": str(policy),
        "systemd_validation": systemd_result,
        "sudoers_validation": sudoers_result,
        "backup": backup,
        "systemd_reloaded": False,
        "sudoers_activated": False,
        "service_enabled": False,
        "service_started": False,
    }
