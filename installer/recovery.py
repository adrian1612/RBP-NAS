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
                f"Transaction state is '{record['state']}'; only interrupted or rollback_failed transactions may be rolled back."
            )
        result = transaction.recover_transaction(directory, backup_root=backup_root)
    except RecoveryError:
        raise
    except (transaction.TransactionError, OSError) as exc:
        raise RecoveryError(str(exc)) from exc
    return {
        **result,
        "host_modified": result["restored"] > 0,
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
