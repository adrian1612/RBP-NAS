"""Persistent first-run administrator credential storage."""
import hashlib
import hmac
import json
import os
import secrets
import stat
from pathlib import Path


ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_BYTES = 256


class AuthStoreError(RuntimeError):
    """Raised when the credential store is unsafe or unreadable."""


def _path_state(path):
    target = Path(path)
    try:
        info = target.lstat()
    except FileNotFoundError:
        return target, None
    except OSError as exc:
        raise AuthStoreError("Administrator credential file cannot be inspected.") from exc
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise AuthStoreError("Administrator credential path must be a regular file, not a symlink.")
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise AuthStoreError("Administrator credential file ownership or permissions are unsafe.")
    if info.st_size > 4096:
        raise AuthStoreError("Administrator credential file exceeds the size limit.")
    return target, info


def is_configured(path):
    _, info = _path_state(path)
    return info is not None


def validate_password(password):
    if not isinstance(password, str):
        raise ValueError("Enter an administrator password.")
    try:
        encoded = password.encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("Password contains invalid characters.") from exc
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError("Use at least 12 characters for the administrator password.")
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise ValueError("Password must be no longer than 256 UTF-8 bytes.")
    return encoded


def create_password(path, password):
    encoded_password = validate_password(password)
    target = Path(path)
    parent = target.parent
    try:
        parent_info = parent.lstat()
    except OSError as exc:
        raise AuthStoreError("Administrator credential directory is unavailable.") from exc
    if (not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode)
            or parent_info.st_uid != os.geteuid()
            or stat.S_IMODE(parent_info.st_mode) & 0o022):
        raise AuthStoreError("Administrator credential directory ownership or permissions are unsafe.")

    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", encoded_password, salt, ITERATIONS)
    record = {
        "version": 1,
        "algorithm": ALGORITHM,
        "iterations": ITERATIONS,
        "salt": salt.hex(),
        "password_hash": digest.hex(),
    }
    payload = (json.dumps(record, sort_keys=True) + "\n").encode("ascii")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(target, flags, 0o600)
    except FileExistsError:
        raise
    except OSError as exc:
        raise AuthStoreError("Unable to create administrator credential file safely.") from exc
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        directory_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError as exc:
        try:
            target.unlink()
        except OSError:
            pass
        raise AuthStoreError("Unable to persist administrator credentials safely.") from exc


def verify_password(path, password):
    if not isinstance(password, str):
        return False
    try:
        encoded_password = password.encode("utf-8")
    except UnicodeError:
        return False
    target, info = _path_state(path)
    if info is None:
        return False
    try:
        record = json.loads(target.read_text(encoding="ascii"))
        if (not isinstance(record, dict) or set(record) != {
                "version", "algorithm", "iterations", "salt", "password_hash"
        } or record["version"] != 1 or record["algorithm"] != ALGORITHM
                or record["iterations"] != ITERATIONS):
            raise ValueError("invalid credential record")
        salt = bytes.fromhex(record["salt"])
        expected = bytes.fromhex(record["password_hash"])
        if len(salt) != 16 or len(expected) != 32:
            raise ValueError("invalid credential material")
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as exc:
        raise AuthStoreError("Administrator credential file is invalid; recovery is required.") from exc
    actual = hashlib.pbkdf2_hmac("sha256", encoded_password, salt, ITERATIONS)
    return hmac.compare_digest(actual, expected)
