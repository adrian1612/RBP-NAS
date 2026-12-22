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


def test_recovery_requires_root(tmp_path):
    with pytest.raises(recovery.RecoveryError, match="must be run as root"):
        recovery.list_recovery_actions(backup_root=tmp_path / "missing", effective_uid=1000)
