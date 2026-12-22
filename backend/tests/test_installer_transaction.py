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
