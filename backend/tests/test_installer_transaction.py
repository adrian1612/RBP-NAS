import importlib.util
import os
import sys
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).resolve().parents[2] / "installer" / "transaction.py"
SPEC = importlib.util.spec_from_file_location("rbp_nas_transaction", MODULE_PATH)
transaction_module = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = transaction_module
SPEC.loader.exec_module(transaction_module)


def transaction(tmp_path, allowed_root):
    backup_root = tmp_path / "backups"
    return transaction_module.FileTransaction(
        backup_root, allowed_roots=(allowed_root,)
    )


def test_rollback_restores_existing_file_and_mode(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "config.ini"
    target.write_text("original")
    target.chmod(0o640)
    original_stat = target.stat()

    with pytest.raises(RuntimeError):
        with transaction(tmp_path, root) as tx:
            tx.replace_file(target, b"replacement", mode=0o600)
            raise RuntimeError("simulated later install failure")

    assert target.read_text() == "original"
    restored = target.stat()
    assert restored.st_mode & 0o777 == 0o640
    assert (restored.st_uid, restored.st_gid) == (original_stat.st_uid, original_stat.st_gid)


def test_rollback_removes_newly_created_file(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "new.conf"
    with pytest.raises(RuntimeError):
        with transaction(tmp_path, root) as tx:
            tx.replace_file(target, b"new", mode=0o600)
            raise RuntimeError("failure")
    assert not target.exists()


def test_commit_keeps_new_file_and_backup_journal(tmp_path):
    root = tmp_path / "etc" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "identity.json"
    target.write_text("old")
    with transaction(tmp_path, root) as tx:
        tx.replace_file(target, b'{"username":"admin"}', mode=0o600)
        result = tx.commit()
    assert target.read_text() == '{"username":"admin"}'
    assert (Path(result["backup_dir"]) / "0000.backup").read_text() == "old"
    import json
    journal = json.loads((Path(result["backup_dir"]) / "transaction.json").read_text())
    assert journal["state"] == "committed"


def test_rejects_target_outside_allowlist(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    outside = tmp_path / "etc" / "passwd"
    outside.parent.mkdir()
    with transaction(tmp_path, root) as tx:
        with pytest.raises(transaction_module.TransactionError, match="allowlist"):
            tx.replace_file(outside, b"bad")


def test_rejects_symlink_target_and_symlink_parent(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    real = root / "real"
    real.mkdir()
    link = root / "link"
    link.symlink_to(real, target_is_directory=True)
    with transaction(tmp_path, root) as tx:
        with pytest.raises(transaction_module.TransactionError, match="symbolic link"):
            tx.replace_file(link / "config", b"bad")
        existing_link = root / "file-link"
        (root / "real.conf").write_text("safe")
        existing_link.symlink_to(root / "real.conf")
        with pytest.raises(transaction_module.TransactionError, match="symbolic link"):
            tx.replace_file(existing_link, b"bad")


def test_rejects_invalid_content_and_permissions(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    with transaction(tmp_path, root) as tx:
        with pytest.raises(transaction_module.TransactionError, match="bytes"):
            tx.replace_file(root / "config", "not bytes")
        with pytest.raises(transaction_module.TransactionError, match="permission"):
            tx.replace_file(root / "config", b"x", mode=0o1000)


def test_context_manager_rolls_back_multiple_actions_in_reverse_order(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    first = root / "first"
    second = root / "second"
    first.write_text("first-old")
    second.write_text("second-old")
    with pytest.raises(RuntimeError):
        with transaction(tmp_path, root) as tx:
            tx.replace_file(first, b"first-new")
            tx.replace_file(second, b"second-new")
            raise RuntimeError("simulated")
    assert first.read_text() == "first-old"
    assert second.read_text() == "second-old"



def test_write_ahead_journal_allows_recovery_after_simulated_process_crash(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "config"
    target.write_text("before")
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(target, b"after")
    journal = Path(tx.backup_dir) / "transaction.json"
    import json
    record = json.loads(journal.read_text())
    assert record["state"] == "applying"
    assert record["actions"][0]["sha256"]
    # Simulate a process disappearing: do not invoke context-manager cleanup.
    recovered = transaction_module.recover_transaction(
        tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
    )
    assert recovered["state"] == "rolled_back"
    assert target.read_text() == "before"
    assert transaction_module.recover_transaction(
        tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
    )["restored"] == 0


def test_recovery_removes_new_file_after_interrupted_transaction(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "new.conf"
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(target, b"new")
    assert target.read_bytes() == b"new"
    transaction_module.recover_transaction(
        tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
    )
    assert not target.exists()


def test_recovery_validates_all_backups_before_mutating_any_target(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    first, second = root / "first", root / "second"
    first.write_text("first-old")
    second.write_text("second-old")
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(first, b"first-new")
    tx.replace_file(second, b"second-new")
    (tx.backup_dir / "0001.backup").write_text("tampered")
    with pytest.raises(transaction_module.TransactionError, match="checksum"):
        transaction_module.recover_transaction(
            tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
        )
    assert first.read_text() == "first-new"
    assert second.read_text() == "second-new"


def test_recovery_rejects_tampered_journal_target_before_touching_files(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "config"
    target.write_text("before")
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(target, b"after")
    import json
    journal = tx.backup_dir / "transaction.json"
    record = json.loads(journal.read_text())
    record["actions"][0]["target"] = str(tmp_path / "outside")
    journal.write_text(json.dumps(record))
    journal.chmod(0o600)
    with pytest.raises(transaction_module.TransactionError, match="allowlist"):
        transaction_module.recover_transaction(
            tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
        )
    assert target.read_text() == "after"


def test_recovery_refuses_to_overwrite_user_changes_after_interruption(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    first, second = root / "first", root / "second"
    first.write_text("first-old")
    second.write_text("second-old")
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(first, b"first-new")
    tx.replace_file(second, b"second-new")
    second.write_text("user change after interruption")
    with pytest.raises(transaction_module.TransactionError, match="changed after interruption"):
        transaction_module.recover_transaction(
            tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
        )
    assert first.read_text() == "first-new"
    assert second.read_text() == "user change after interruption"


def test_recovery_refuses_to_delete_modified_created_file(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "created"
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(target, b"installer content")
    target.write_text("user content added after interruption")
    with pytest.raises(transaction_module.TransactionError, match="changed after interruption"):
        transaction_module.recover_transaction(
            tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
        )
    assert target.read_text() == "user content added after interruption"


def test_recovery_accepts_existing_file_that_was_not_replaced_before_crash(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "existing"
    target.write_text("original")
    tx = transaction(tmp_path, root)
    tx.__enter__()
    # Simulate a crash after the durable intent but before atomic replacement.
    original = target.read_bytes()
    backup = tx.backup_dir / "0000.backup"
    backup.write_bytes(original)
    backup.chmod(0o600)
    import hashlib
    action = {
        "kind": "file", "target": str(target), "backup": "0000.backup",
        "created": False, "uid": target.stat().st_uid, "gid": target.stat().st_gid,
        "mode": 0o644, "sha256": hashlib.sha256(original).hexdigest(),
        "new_sha256": hashlib.sha256(b"replacement").hexdigest(),
    }
    tx._actions.append(action)
    transaction_module._atomic_json(tx.backup_dir, tx._record())
    result = transaction_module.recover_transaction(
        tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
    )
    assert result["state"] == "rolled_back"
    assert target.read_text() == "original"


def test_recovery_keeps_journal_retryable_when_restore_fails(tmp_path, monkeypatch):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "config"
    target.write_text("before")
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(target, b"after")
    original_restore = transaction_module.FileTransaction._restore

    def fail_restore(*args, **kwargs):
        raise OSError("simulated restore failure")

    monkeypatch.setattr(transaction_module.FileTransaction, "_restore", fail_restore)
    with pytest.raises(transaction_module.TransactionError, match="journal retained"):
        tx.rollback()
    import json
    record = json.loads((tx.backup_dir / "transaction.json").read_text())
    assert record["state"] == "rollback_failed"
    monkeypatch.setattr(transaction_module.FileTransaction, "_restore", original_restore)
    transaction_module.recover_transaction(
        tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
    )
    assert target.read_text() == "before"


def test_backup_root_rejects_symlink_and_unsafe_permissions(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    real = tmp_path / "real-backups"
    real.mkdir(mode=0o700)
    link = tmp_path / "linked-backups"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(transaction_module.TransactionError, match="symbolic link"):
        transaction_module.FileTransaction(link, allowed_roots=(root,)).__enter__()


def test_recovery_refuses_missing_backup_without_touching_target(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "config"
    target.write_text("before")
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(target, b"after")
    (tx.backup_dir / "0000.backup").unlink()
    with pytest.raises(transaction_module.TransactionError, match="missing"):
        transaction_module.recover_transaction(
            tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
        )
    assert target.read_text() == "after"


def test_backup_root_rejects_group_or_world_access(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    backup_root = tmp_path / "backups"
    backup_root.mkdir(mode=0o700)
    backup_root.chmod(0o755)
    with pytest.raises(transaction_module.TransactionError, match="private"):
        transaction_module.FileTransaction(
            backup_root, allowed_roots=(root,)
        ).__enter__()


def test_created_directory_is_removed_on_rollback(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "state"
    with pytest.raises(RuntimeError):
        with transaction(tmp_path, root) as tx:
            assert tx.create_directory(target, mode=0o750)["created"] is True
            raise RuntimeError("later install step failed")
    assert not target.exists()


def test_existing_directory_is_preserved_and_not_added_to_rollback_journal(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    existing = root / "existing"
    existing.mkdir()
    with transaction(tmp_path, root) as tx:
        result = tx.create_directory(existing)
        assert result["created"] is False
        assert tx._actions == []
        tx.commit()
    assert existing.is_dir()


def test_directory_creation_is_recovered_after_simulated_process_crash(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "state"
    tx = transaction(tmp_path, root)
    tx.__enter__()
    # Simulate the durable intent followed by mkdir and process death.
    tx._actions.append({"kind": "directory", "target": str(target), "created": True,
                        "uid": None, "gid": None, "mode": 0o750})
    transaction_module._atomic_json(tx.backup_dir, tx._record())
    target.mkdir(mode=0o750)
    transaction_module._fsync_directory(root)
    result = transaction_module.recover_transaction(
        tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
    )
    assert result["state"] == "rolled_back"
    assert not target.exists()


def test_directory_rollback_never_recursively_deletes_user_content(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "state"
    with pytest.raises(transaction_module.TransactionError, match="Rollback incomplete"):
        with transaction(tmp_path, root) as tx:
            tx.create_directory(target)
            (target / "user-data").write_text("preserve")
            tx.rollback()
    assert (target / "user-data").read_text() == "preserve"
    assert target.is_dir()


def test_directory_creation_rejects_symlink_and_file_targets(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    (root / "file").write_text("content")
    with transaction(tmp_path, root) as tx:
        with pytest.raises(transaction_module.TransactionError, match="symbolic link"):
            tx.create_directory(root / "link" / "child")
        with pytest.raises(transaction_module.TransactionError, match="not a directory"):
            tx.create_directory(root / "file")


def test_backup_root_rejects_symlinked_parent_before_creation(tmp_path):
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir(mode=0o700)
    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(real_parent, target_is_directory=True)
    backup_root = linked_parent / "backups"
    with pytest.raises(transaction_module.TransactionError, match="symbolic link"):
        transaction_module.FileTransaction(backup_root, allowed_roots=(tmp_path,)).__enter__()
    assert not (real_parent / "backups").exists()


def test_recovery_rejects_boolean_or_invalid_original_owner_metadata(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "config"
    target.write_text("before")
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(target, b"after")
    import json
    journal = tx.backup_dir / "transaction.json"
    record = json.loads(journal.read_text())
    record["actions"][0]["uid"] = True
    journal.write_text(json.dumps(record))
    journal.chmod(0o600)
    with pytest.raises(transaction_module.TransactionError, match="metadata"):
        transaction_module.recover_transaction(
            tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
        )
    assert target.read_text() == "after"


def test_recovery_rejects_unsafe_backup_root_parent(tmp_path):
    root = tmp_path / "opt" / "rbp-nas"
    root.mkdir(parents=True)
    target = root / "config"
    target.write_text("before")
    tx = transaction(tmp_path, root)
    tx.__enter__()
    tx.replace_file(target, b"after")
    tx.backup_root.parent.chmod(0o777)
    try:
        with pytest.raises(transaction_module.TransactionError, match="parent ownership or permissions"):
            transaction_module.recover_transaction(
                tx.backup_dir, backup_root=tx.backup_root, allowed_roots=(root,)
            )
    finally:
        tx.backup_root.parent.chmod(0o700)
    assert target.read_text() == "after"
