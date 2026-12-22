"""Operator-facing discovery and rollback for interrupted RBP-NAS transactions."""
import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

if __package__ in {None, ""}:
    import transaction
else:
    from . import transaction


DEFAULT_BACKUP_ROOT = Path("/var/lib/rbp-nas-installer-backups")
RECOVERY_ALLOWED_ROOTS = {
    "/opt/rbp-nas",
    "/etc/rbp-nas",
    "/etc/systemd/system",
    "/usr/local/libexec",
    "/etc/sudoers.d",
    "/var/lib/rbp-nas",
    "/var/lib/rbp-nas-installer-candidates",
}
TRANSACTION_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
SYSTEMCTL = "/usr/bin/systemctl"
DEFAULT_RUNTIME_PATH = Path("/opt/rbp-nas/backend/.venv")
RECOVERY_COMMAND_TIMEOUT = 30


class RecoveryError(RuntimeError):
    """Raised when an interrupted transaction cannot be safely recovered."""


def list_recovery_actions(*, backup_root=DEFAULT_BACKUP_ROOT, effective_uid=None):
    if (os.geteuid() if effective_uid is None else effective_uid) != 0:
        raise RecoveryError("Installer recovery inventory must be run as root.")
    backup_root = Path(backup_root)
    if backup_root.is_symlink():
        raise RecoveryError("Installer transaction backup root must not be a symbolic link.")
    if not backup_root.exists():
        parent = backup_root.parent
        try:
            parent_info = parent.lstat()
        except OSError as exc:
            raise RecoveryError("Installer transaction backup parent is unavailable.") from exc
        if (not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode)
                or parent_info.st_uid != os.geteuid() or stat.S_IMODE(parent_info.st_mode) & 0o022):
            raise RecoveryError("Installer transaction backup parent ownership or permissions are unsafe.")
        return {"state": "recovery-inventory", "backup_root": str(backup_root),
                "transactions": [], "automatic_recovery": "No installer transactions have been recorded."}
    try:
        records = transaction.discover_transactions(backup_root)
    except transaction.TransactionError as exc:
        raise RecoveryError(str(exc)) from exc
    for record in records:
        roots = None
        if record.get("schema") == transaction.SCHEMA_VERSION:
            try:
                roots = set(transaction._read_journal(Path(backup_root) / record["transaction_id"])["allowed_roots"])
            except (KeyError, transaction.TransactionError):
                roots = set()
        supported = bool(roots) and roots.issubset(RECOVERY_ALLOWED_ROOTS)
        record["recovery_supported"] = bool(record.get("recovery_supported") and supported)
        if record.get("schema") == transaction.SCHEMA_VERSION and not supported:
            record["reason"] = "Journal target allowlist contains paths outside the fixed RBP-NAS installer roots."
    return {
        "state": "recovery-inventory",
        "backup_root": str(backup_root),
        "transactions": records,
        "automatic_recovery": "Only schema-current, allowlisted, applying or rollback_failed transactions can be rolled back.",
    }


def _contains_nested_mount(root):
    def raise_walk_error(error):
        raise error
    for current, dirnames, _filenames in os.walk(root, topdown=True, followlinks=False, onerror=raise_walk_error):
        for name in list(dirnames):
            child = Path(current) / name
            if child.is_symlink():
                dirnames.remove(name)
                continue
            if os.path.ismount(child):
                return True
    return False


def rollback_transaction(transaction_id, *, confirmation, backup_root=DEFAULT_BACKUP_ROOT,
                         effective_uid=None, runner=subprocess.run):
    if (os.geteuid() if effective_uid is None else effective_uid) != 0:
        raise RecoveryError("Transaction recovery must be run as root.")
    if not isinstance(transaction_id, str) or not TRANSACTION_ID_PATTERN.fullmatch(transaction_id):
        raise RecoveryError("A valid 32-character transaction ID is required.")
    expected = f"ROLL BACK RBP-NAS TRANSACTION {transaction_id}"
    if confirmation != expected:
        raise RecoveryError(f"Explicit owner confirmation required: {expected}.")
    directory = Path(backup_root) / transaction_id
    try:
        record = transaction._read_journal(directory)
        if record["schema"] != transaction.SCHEMA_VERSION:
            raise RecoveryError(
                "This legacy journal has no durable target allowlist; automatic recovery is disabled."
            )
        roots = set(record["allowed_roots"])
        if not roots or not roots.issubset(RECOVERY_ALLOWED_ROOTS):
            raise RecoveryError("Journal target allowlist is outside the fixed RBP-NAS installer roots.")
        if record["state"] not in {"applying", "rollback_failed"}:
            raise RecoveryError(
                "Transaction state is " + repr(record["state"]) +
                "; only interrupted or rollback_failed transactions may be rolled back."
            )
        metadata = record.get("metadata", {})
        purpose = metadata.get("purpose")
        if purpose == "service-activation":
            service = metadata["service"]
            for command in (
                [SYSTEMCTL, "disable", "--now", service],
                [SYSTEMCTL, "daemon-reload"],
            ):
                try:
                    command_result = runner(
                        command, capture_output=True, text=True,
                        timeout=RECOVERY_COMMAND_TIMEOUT, check=False,
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    raise RecoveryError("Unable to stop/disable the RBP-NAS service before file rollback.") from exc
                if command_result.returncode != 0:
                    detail = (command_result.stderr or command_result.stdout or "command failed").strip()[:1000]
                    raise RecoveryError(
                        "Service cleanup failed; no transaction files were rolled back: " + detail
                    )
        elif purpose == "runtime-provision":
            venv_path = Path(metadata["venv_path"])
            if venv_path != DEFAULT_RUNTIME_PATH:
                raise RecoveryError("Runtime transaction path is not the supported default; refusing automatic cleanup.")
            for parent in (venv_path.parent, venv_path.parent.parent, venv_path.parent.parent.parent):
                try:
                    parent_info = parent.lstat()
                except OSError as exc:
                    raise RecoveryError("Runtime path parent is unavailable; refusing recursive cleanup.") from exc
                if not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode):
                    raise RecoveryError("Runtime path contains a symlink or non-directory parent.")
            try:
                venv_info = venv_path.lstat()
            except FileNotFoundError:
                venv_info = None
            except OSError as exc:
                raise RecoveryError("Unable to inspect interrupted virtual environment.") from exc
            venv_removed = False
            if venv_info is not None:
                if (not stat.S_ISDIR(venv_info.st_mode) or stat.S_ISLNK(venv_info.st_mode)
                        or venv_info.st_uid != metadata["service_uid"]
                        or venv_info.st_gid != metadata["service_gid"]
                        or os.path.ismount(venv_path)):
                    raise RecoveryError("Interrupted virtual environment ownership or mount state is unsafe; refusing cleanup.")
                try:
                    if _contains_nested_mount(venv_path):
                        raise RecoveryError("A nested mount exists inside the virtual environment; refusing recursive cleanup.")
                except OSError as exc:
                    raise RecoveryError("Unable to inspect virtual environment mount points; refusing cleanup.") from exc
                try:
                    shutil.rmtree(venv_path)
                    venv_removed = True
                    fd = os.open(venv_path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                except OSError as exc:
                    raise RecoveryError("Unable to remove the installer-created virtual environment; journal retained.") from exc
        result = transaction.recover_transaction(directory, backup_root=backup_root)
    except RecoveryError:
        raise
    except (transaction.TransactionError, OSError) as exc:
        raise RecoveryError(str(exc)) from exc
    return {
        **result,
        "host_modified": result["restored"] > 0 or bool(locals().get("venv_removed", False)),
        "runtime_directory_removed": bool(locals().get("venv_removed", False)),
        "note": "Rollback restores installer-owned files and removes only empty installer-created directories. User content is never recursively deleted.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inspect or explicitly roll back interrupted RBP-NAS installer transactions.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="List transaction journals without changing host state.")
    group.add_argument("--rollback", metavar="TRANSACTION_ID", help="Roll back one interrupted transaction.")
    parser.add_argument("--confirm", help="Exact phrase: ROLL BACK RBP-NAS TRANSACTION <TRANSACTION_ID>")
    args = parser.parse_args(argv)
    try:
        if os.geteuid() != 0:
            raise RecoveryError("Run installer recovery with sudo.")
        if args.list:
            result = list_recovery_actions()
        else:
            result = rollback_transaction(
                args.rollback, confirmation=args.confirm,
            )
        print(json.dumps(result, indent=2))
    except RecoveryError as exc:
        print(f"RBP-NAS recovery stopped safely: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
