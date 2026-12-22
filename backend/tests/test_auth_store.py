import os
import stat

import pytest

from app import auth_store


def test_password_record_uses_salt_and_pbkdf2_hash(tmp_path):
    target = tmp_path / "auth.json"
    auth_store.create_password(target, "a long administrator password")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert auth_store.is_configured(target)
    assert auth_store.verify_password(target, "a long administrator password")
    assert not auth_store.verify_password(target, "incorrect")
    assert not auth_store.verify_password(target, "short")
    record = __import__("json").loads(target.read_text())
    assert record["algorithm"] == "pbkdf2_sha256"
    assert record["iterations"] == auth_store.ITERATIONS
    assert len(bytes.fromhex(record["salt"])) == 16
    assert len(bytes.fromhex(record["password_hash"])) == 32


def test_password_store_rejects_overwrite(tmp_path):
    target = tmp_path / "auth.json"
    auth_store.create_password(target, "a long administrator password")
    original = target.read_bytes()
    with pytest.raises(FileExistsError):
        auth_store.create_password(target, "another long password")
    assert target.read_bytes() == original


def test_password_store_rejects_symlink_and_unsafe_mode(tmp_path):
    target = tmp_path / "auth.json"
    real = tmp_path / "real.json"
    real.write_text("{}")
    target.symlink_to(real)
    with pytest.raises(auth_store.AuthStoreError, match="symlink"):
        auth_store.is_configured(target)
    target.unlink()
    auth_store.create_password(target, "a long administrator password")
    target.chmod(0o640)
    with pytest.raises(auth_store.AuthStoreError, match="permissions"):
        auth_store.verify_password(target, "a long administrator password")


@pytest.mark.parametrize("password", ["short", "x" * 257])
def test_password_policy_rejects_weak_or_excessive_values(tmp_path, password):
    with pytest.raises(ValueError):
        auth_store.create_password(tmp_path / "auth.json", password)
    assert not (tmp_path / "auth.json").exists()


def test_credential_directory_must_be_owned_by_current_user_and_private(tmp_path):
    directory = tmp_path / "state"
    directory.mkdir(mode=0o777)
    directory.chmod(0o777)
    with pytest.raises(auth_store.AuthStoreError, match="permissions"):
        auth_store.create_password(directory / "auth.json", "a long administrator password")
