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
                                      sudoers_dir=validators.SUDOERS_CANDIDATE_DIR,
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
    sudoers_dir = Path(os.path.abspath(sudoers_dir))
    candidate_root = sudoers_dir.parent.parent
    candidate_parent = sudoers_dir.parent
    _safe_directory(candidate_root)
    if candidate_parent.exists():
        _safe_directory(candidate_parent)
    if sudoers_dir.exists():
        _safe_directory(sudoers_dir)
        if stat.S_IMODE(sudoers_dir.stat().st_mode) & 0o077:
            raise ConfigurationInstallError("Private sudoers candidate directory must not be accessible by group or other users.")
    unit = systemd_dir / "rbp-nas.service"
    policy = sudoers_dir / "rbp-nas"
    present = [path.exists() or path.is_symlink() for path in (unit, policy)]
    if any(present):
        if not all(present):
            raise ConfigurationInstallError(
                "Only part of the inactive configuration exists; refusing to repair or overwrite it."
            )
        for path in (unit, policy):
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                    raise ConfigurationInstallError(f"Existing configuration candidate is not a regular file: {path}")
            except OSError as exc:
                raise ConfigurationInstallError(f"Existing configuration candidate is unavailable: {path}") from exc
        if (unit.read_bytes() != systemd_content.encode("utf-8")
                or policy.read_bytes() != sudoers_content.encode("utf-8")
                or stat.S_IMODE(unit.stat().st_mode) != 0o644
                or stat.S_IMODE(policy.stat().st_mode) != 0o440):
            raise ConfigurationInstallError(
                "Existing configuration candidates differ from the requested installation; refusing to overwrite."
            )
        try:
            systemd_result = validators.validate_systemd_candidate(unit)
            sudoers_result = validators.validate_sudoers_candidate(policy)
        except validators.CandidateValidationError as exc:
            raise ConfigurationInstallError(f"Existing configuration candidate validation failed: {exc}") from exc
        return {
            "state": "configuration-already-current",
            "systemd_unit": str(unit), "sudoers_candidate": str(policy),
            "systemd_validation": systemd_result, "sudoers_validation": sudoers_result,
            "host_modified": False, "systemd_reloaded": False,
            "sudoers_activated": False, "service_enabled": False, "service_started": False,
        }

    try:
        with FileTransaction(
            backup_root, allowed_roots=(systemd_dir, candidate_parent),
            metadata={"purpose": "configuration-candidates"},
        ) as transaction:
            if not candidate_parent.exists():
                transaction.create_directory(candidate_parent, mode=0o700)
            if not sudoers_dir.exists():
                transaction.create_directory(sudoers_dir, mode=0o700)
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
        "sudoers_candidate": str(policy),
        "systemd_validation": systemd_result,
        "sudoers_validation": sudoers_result,
        "backup": backup,
        "systemd_reloaded": False,
        "sudoers_activated": False,
        "service_enabled": False,
        "service_started": False,
    }


def install_archive_unit_candidates(service_content, timer_content, *, confirmation,
                                    systemd_dir=validators.SYSTEMD_UNIT_DIR,
                                    backup_root="/var/lib/rbp-nas-installer-backups"):
    """Install both archive units transactionally, validated but deliberately disabled."""
    if confirmation != "INSTALL RBP-NAS ARCHIVE UNITS":
        raise ConfigurationInstallError(
            "Explicit owner confirmation required: INSTALL RBP-NAS ARCHIVE UNITS."
        )
    contents = {
        "rbp-nas-archive.service": service_content,
        "rbp-nas-archive.timer": timer_content,
    }
    for name, content in contents.items():
        if not isinstance(content, str) or not content.strip():
            raise ConfigurationInstallError(f"{name} candidate must be non-empty text.")
        if len(content.encode("utf-8")) > validators.MAX_CANDIDATE_BYTES:
            raise ConfigurationInstallError(f"{name} candidate exceeds the size limit.")
    systemd_dir = _safe_directory(systemd_dir)
    targets = {name: systemd_dir / name for name in contents}
    present = {name: path.exists() or path.is_symlink() for name, path in targets.items()}
    if any(present.values()):
        if not all(present.values()):
            raise ConfigurationInstallError(
                "Only part of the archive unit pair exists; refusing to repair or overwrite it."
            )
        for name, path in targets.items():
            try:
                info = path.lstat()
                if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                        or stat.S_IMODE(info.st_mode) != 0o644
                        or path.read_bytes() != contents[name].encode("utf-8")):
                    raise ConfigurationInstallError(
                        f"Existing {name} differs from the verified candidate; refusing to overwrite."
                    )
                validators.validate_systemd_candidate(path)
            except validators.CandidateValidationError as exc:
                raise ConfigurationInstallError(f"Existing {name} validation failed: {exc}") from exc
        return {
            "state": "archive-units-already-current",
            "units": [str(path) for path in targets.values()],
            "host_modified": False, "systemd_reloaded": False,
            "timer_enabled": False, "timer_started": False,
        }

    try:
        with FileTransaction(
            backup_root, allowed_roots=(systemd_dir,),
            metadata={"purpose": "configuration-candidates"},
        ) as transaction:
            for name, content in contents.items():
                path = targets[name]
                transaction.replace_file(path, content.encode("utf-8"), mode=0o644)
                validators.validate_systemd_candidate(path)
            backup = transaction.commit()
    except (OSError, TransactionError, validators.CandidateValidationError) as exc:
        raise ConfigurationInstallError(
            f"Archive unit installation/validation failed ({exc}); rollback was attempted."
        ) from exc
    return {
        "state": "archive-units-installed-inactive",
        "units": [str(path) for path in targets.values()],
        "backup": backup,
        "systemd_reloaded": False, "timer_enabled": False, "timer_started": False,
    }
