import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from installer import recovery, transaction


def _transaction(tmp_path):
    managed = tmp_path / "managed"
    managed.mkdir()
    backup_root = tmp_path / "backups"
    tx = transaction.FileTransaction(backup_root, allowed_roots=(managed,))
    target = managed / "config"
    target.write_text("before")
    tx.__enter__()
    tx.replace_file(target, b"after")
    return tx, target, backup_root, managed


def test_recovery_inventory_is_empty_before_first_transaction(tmp_path):
    backup_root = tmp_path / "backups"
    result = recovery.list_recovery_actions(backup_root=backup_root, effective_uid=0)
    assert result["state"] == "recovery-inventory"
    assert result["transactions"] == []
    assert not backup_root.exists()


def test_recovery_inventory_is_read_only_and_lists_targets(tmp_path, monkeypatch):
    tx, target, backup_root, managed = _transaction(tmp_path)
    monkeypatch.setattr(recovery, "RECOVERY_ALLOWED_ROOTS", {str(managed)})
    before = target.read_bytes()
    result = recovery.list_recovery_actions(backup_root=backup_root, effective_uid=0)
    assert result["state"] == "recovery-inventory"
    assert len(result["transactions"]) == 1
    item = result["transactions"][0]
    assert item["transaction_id"] == tx.transaction_id
    assert item["state"] == "applying"
    assert item["recovery_supported"] is True
    assert item["targets"] == [str(target)]
    assert target.read_bytes() == before


def test_recovery_requires_exact_transaction_confirmation(tmp_path, monkeypatch):
    tx, target, backup_root, managed = _transaction(tmp_path)
    monkeypatch.setattr(recovery, "RECOVERY_ALLOWED_ROOTS", {str(managed)})
    with pytest.raises(recovery.RecoveryError, match="Explicit owner confirmation"):
        recovery.rollback_transaction(
            tx.transaction_id, confirmation="yes", backup_root=backup_root, effective_uid=0,
        )
    assert target.read_text() == "after"


def test_recovery_rolls_back_only_selected_transaction(tmp_path, monkeypatch):
    tx, target, backup_root, managed = _transaction(tmp_path)
    monkeypatch.setattr(recovery, "RECOVERY_ALLOWED_ROOTS", {str(managed)})
    result = recovery.rollback_transaction(
        tx.transaction_id,
        confirmation=f"ROLL BACK RBP-NAS TRANSACTION {tx.transaction_id}",
        backup_root=backup_root, effective_uid=0,
    )
    assert result["state"] == "rolled_back"
    assert result["host_modified"] is True
    assert target.read_text() == "before"


def test_recovery_refuses_targets_outside_fixed_installer_roots(tmp_path, monkeypatch):
    tx, target, backup_root, managed = _transaction(tmp_path)
    monkeypatch.setattr(recovery, "RECOVERY_ALLOWED_ROOTS", {str(tmp_path / "another-root")})
    with pytest.raises(recovery.RecoveryError, match="outside the fixed"):
        recovery.rollback_transaction(
            tx.transaction_id,
            confirmation=f"ROLL BACK RBP-NAS TRANSACTION {tx.transaction_id}",
            backup_root=backup_root, effective_uid=0,
        )
    assert target.read_text() == "after"


def test_recovery_refuses_committed_transaction(tmp_path, monkeypatch):
    tx, target, backup_root, managed = _transaction(tmp_path)
    tx.commit()
    monkeypatch.setattr(recovery, "RECOVERY_ALLOWED_ROOTS", {str(managed)})
    with pytest.raises(recovery.RecoveryError, match="only interrupted"):
        recovery.rollback_transaction(
            tx.transaction_id,
            confirmation=f"ROLL BACK RBP-NAS TRANSACTION {tx.transaction_id}",
            backup_root=backup_root, effective_uid=0,
        )
    assert target.read_text() == "after"


def test_legacy_journal_is_visible_but_not_automatically_recoverable(tmp_path):
    tx, target, backup_root, managed = _transaction(tmp_path)
    journal = tx.backup_dir / "transaction.json"
    record = json.loads(journal.read_text())
    record["schema"] = 2
    record.pop("allowed_roots")
    journal.write_text(json.dumps(record))
    journal.chmod(0o600)
    inventory = recovery.list_recovery_actions(backup_root=backup_root, effective_uid=0)
    assert inventory["transactions"][0]["recovery_supported"] is False
    with pytest.raises(recovery.RecoveryError, match="legacy journal"):
        recovery.rollback_transaction(
            tx.transaction_id,
            confirmation=f"ROLL BACK RBP-NAS TRANSACTION {tx.transaction_id}",
            backup_root=backup_root, effective_uid=0,
        )
    assert target.read_text() == "after"


def test_activation_recovery_stops_service_before_restoring_files(tmp_path, monkeypatch):
    managed = tmp_path / "managed"
    managed.mkdir()
    backup_root = tmp_path / "backups"
    tx = transaction.FileTransaction(
        backup_root, allowed_roots=(managed,),
        metadata={"purpose": "service-activation", "service": "rbp-nas.service"},
    )
    target = managed / "sudoers"
    target.write_text("old")
    tx.__enter__()
    tx.replace_file(target, b"new")
    monkeypatch.setattr(recovery, "RECOVERY_ALLOWED_ROOTS", {str(managed)})
    commands = []

    def runner(command, **kwargs):
        commands.append(command)
        from types import SimpleNamespace
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = recovery.rollback_transaction(
        tx.transaction_id,
        confirmation=f"ROLL BACK RBP-NAS TRANSACTION {tx.transaction_id}",
        backup_root=backup_root, effective_uid=0, runner=runner,
    )
    assert commands == [
        [recovery.SYSTEMCTL, "disable", "--now", "rbp-nas.service"],
        [recovery.SYSTEMCTL, "daemon-reload"],
    ]
    assert target.read_text() == "old"
    assert result["state"] == "rolled_back"


def test_activation_recovery_refuses_file_rollback_if_service_cleanup_fails(tmp_path, monkeypatch):
    managed = tmp_path / "managed"
    managed.mkdir()
    backup_root = tmp_path / "backups"
    tx = transaction.FileTransaction(
        backup_root, allowed_roots=(managed,),
        metadata={"purpose": "service-activation", "service": "rbp-nas.service"},
    )
    target = managed / "sudoers"
    target.write_text("old")
    tx.__enter__()
    tx.replace_file(target, b"new")
    monkeypatch.setattr(recovery, "RECOVERY_ALLOWED_ROOTS", {str(managed)})

    def runner(command, **kwargs):
        from types import SimpleNamespace
        return SimpleNamespace(returncode=1, stdout="", stderr="service still active")

    with pytest.raises(recovery.RecoveryError, match="no transaction files were rolled back"):
        recovery.rollback_transaction(
            tx.transaction_id,
            confirmation=f"ROLL BACK RBP-NAS TRANSACTION {tx.transaction_id}",
            backup_root=backup_root, effective_uid=0, runner=runner,
        )
    assert target.read_text() == "new"


def test_runtime_recovery_removes_only_recorded_virtualenv_before_file_rollback(tmp_path, monkeypatch):
    managed = tmp_path / "managed"
    managed.mkdir()
    backup_root = tmp_path / "backups"
    venv = tmp_path / "opt/rbp-nas/backend/.venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").write_text("installer-created")
    tx = transaction.FileTransaction(
        backup_root, allowed_roots=(managed,),
        metadata={
            "purpose": "runtime-provision", "venv_path": str(venv),
            "service_uid": __import__("os").getuid(),
            "service_gid": __import__("os").getgid(),
        },
    )
    target = managed / "runtime-env"
    target.write_text("old")
    tx.__enter__()
    tx.replace_file(target, b"new")
    monkeypatch.setattr(recovery, "RECOVERY_ALLOWED_ROOTS", {str(managed)})
    monkeypatch.setattr(recovery, "DEFAULT_RUNTIME_PATH", venv)
    result = recovery.rollback_transaction(
        tx.transaction_id,
        confirmation=f"ROLL BACK RBP-NAS TRANSACTION {tx.transaction_id}",
        backup_root=backup_root, effective_uid=0,
    )
    assert not venv.exists()
    assert target.read_text() == "old"
    assert result["state"] == "rolled_back"


def test_runtime_recovery_refuses_nested_mount_before_recursive_cleanup(tmp_path, monkeypatch):
    managed = tmp_path / "managed"
    managed.mkdir()
    backup_root = tmp_path / "backups"
    venv = tmp_path / "opt/rbp-nas/backend/.venv"
    nested = venv / "mounted"
    nested.mkdir(parents=True)
    (nested / "user-data").write_text("preserve")
    tx = transaction.FileTransaction(
        backup_root, allowed_roots=(managed,),
        metadata={
            "purpose": "runtime-provision", "venv_path": str(venv),
            "service_uid": __import__("os").getuid(),
            "service_gid": __import__("os").getgid(),
        },
    )
    target = managed / "runtime-env"
    target.write_text("old")
    tx.__enter__()
    tx.replace_file(target, b"new")
    monkeypatch.setattr(recovery, "RECOVERY_ALLOWED_ROOTS", {str(managed)})
    monkeypatch.setattr(recovery, "DEFAULT_RUNTIME_PATH", venv)
    original_ismount = recovery.os.path.ismount
    monkeypatch.setattr(recovery.os.path, "ismount", lambda path: Path(path) == nested or original_ismount(path))
    with pytest.raises(recovery.RecoveryError, match="nested mount"):
        recovery.rollback_transaction(
            tx.transaction_id,
            confirmation=f"ROLL BACK RBP-NAS TRANSACTION {tx.transaction_id}",
            backup_root=backup_root, effective_uid=0,
        )
    assert (nested / "user-data").read_text() == "preserve"
    assert target.read_text() == "new"


def test_recovery_requires_root(tmp_path):
    with pytest.raises(recovery.RecoveryError, match="must be run as root"):
        recovery.list_recovery_actions(backup_root=tmp_path / "missing", effective_uid=1000)
