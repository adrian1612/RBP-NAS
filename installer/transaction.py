"""Rollback-capable primitives for installer-owned regular-file changes.

This module intentionally does not install packages, create accounts, change
service state, or grant privileges. Callers must obtain owner confirmation and
complete read-only preflight before constructing a transaction.
"""
import json
import os
import shutil
import stat
import tempfile
import uuid
from pathlib import Path


class TransactionError(RuntimeError):
    """Raised when a safe transactional file operation cannot be completed."""


DEFAULT_ALLOWED_ROOTS = (
    Path("/opt/rbp-nas"),
    Path("/etc/rbp-nas"),
    Path("/etc/systemd/system"),
    Path("/usr/local/libexec"),
    Path("/etc/sudoers.d"),
)


def _fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _is_within(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _validate_target(target, allowed_roots):
    target = Path(os.path.abspath(os.fspath(target)))
    if not target.is_absolute() or target.name in {"", ".", ".."}:
        raise TransactionError("Target path must be a normalized absolute file path.")
    if not any(_is_within(target, root) and target != root for root in allowed_roots):
        raise TransactionError("Target is outside the installer-managed path allowlist.")
    for component in (target, *target.parents):
        if component == Path("/"):
            break
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise TransactionError("Unable to inspect target path safely.") from exc
        if stat.S_ISLNK(info.st_mode):
            raise TransactionError("Target path contains a symbolic link.")
        if component == target and not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise TransactionError("Existing target is not a regular file.")
    if not target.parent.is_dir():
        raise TransactionError("Target parent directory must already exist.")
    return target


class FileTransaction:
    """Atomically replace installer-owned files and restore them on rollback."""

    def __init__(self, backup_root, *, allowed_roots=DEFAULT_ALLOWED_ROOTS):
        self.backup_root = Path(backup_root)
        self.allowed_roots = tuple(Path(os.path.abspath(root)) for root in allowed_roots)
        self.transaction_id = uuid.uuid4().hex
        self.backup_dir = self.backup_root / self.transaction_id
        self._actions = []
        self._closed = False

    def __enter__(self):
        if self.backup_root.exists() and self.backup_root.is_symlink():
            raise TransactionError("Backup root must not be a symbolic link.")
        self.backup_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.backup_root, 0o700)
        self.backup_dir.mkdir(mode=0o700)
        return self

    def replace_file(self, target, content, *, mode=0o644, uid=None, gid=None):
        if self._closed or not self.backup_dir.is_dir():
            raise TransactionError("Transaction is not active.")
        if not isinstance(content, bytes):
            raise TransactionError("File content must be bytes.")
        if not isinstance(mode, int) or mode < 0 or mode > 0o777:
            raise TransactionError("File mode must be a permission mode from 0000 to 0777.")
        target = _validate_target(target, self.allowed_roots)
        existing = target.exists()
        backup = None
        if existing:
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise TransactionError("Existing target must be a regular file.")
            backup = self.backup_dir / f"{len(self._actions):04d}.backup"
            shutil.copyfile(target, backup, follow_symlinks=False)
            shutil.copystat(target, backup, follow_symlinks=False)
            os.chmod(backup, 0o600)
            with backup.open("rb") as stream:
                os.fsync(stream.fileno())

        fd, temporary_name = tempfile.mkstemp(prefix=".rbp-nas-", dir=target.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, mode)
            if uid is not None or gid is not None:
                os.chown(temporary, -1 if uid is None else uid, -1 if gid is None else gid)
            os.replace(temporary, target)
            _fsync_directory(target.parent)
        except Exception as exc:
            try:
                temporary.unlink()
            except OSError:
                pass
            if backup is not None:
                self._restore(target, backup, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
            elif target.exists():
                target.unlink()
            raise TransactionError("Atomic file replacement failed; prior state was restored.") from exc

        self._actions.append({
            "target": str(target),
            "backup": str(backup) if backup else None,
            "created": not existing,
            "uid": info.st_uid if existing else None,
            "gid": info.st_gid if existing else None,
            "mode": stat.S_IMODE(info.st_mode) if existing else None,
        })
        return {"target": str(target), "created": not existing, "backup": str(backup) if backup else None}

    @staticmethod
    def _restore(target, backup, uid=None, gid=None, mode=None):
        fd, temporary_name = tempfile.mkstemp(prefix=".rbp-nas-restore-", dir=target.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as output, backup.open("rb") as source:
                shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
            shutil.copystat(backup, temporary, follow_symlinks=False)
            if mode is not None:
                os.chmod(temporary, mode)
            if uid is not None and gid is not None:
                current = temporary.stat()
                if (current.st_uid, current.st_gid) != (uid, gid):
                    os.chown(temporary, uid, gid)
            os.replace(temporary, target)
            _fsync_directory(target.parent)
        except Exception:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise

    def rollback(self):
        if self._closed:
            return
        errors = []
        for action in reversed(self._actions):
            target = Path(action["target"])
            try:
                if action["created"]:
                    if target.exists():
                        target.unlink()
                        _fsync_directory(target.parent)
                else:
                    self._restore(target, Path(action["backup"]), action.get("uid"), action.get("gid"), action.get("mode"))
            except OSError as exc:
                errors.append(f"{target}: {exc.__class__.__name__}")
        self._closed = True
        if errors:
            raise TransactionError("Rollback incomplete: " + "; ".join(errors))

    def commit(self):
        if self._closed:
            raise TransactionError("Transaction is already closed.")
        record = {
            "product": "RBP-NAS",
            "transaction_id": self.transaction_id,
            "state": "committed",
            "actions": self._actions,
        }
        journal = self.backup_dir / "transaction.json"
        temporary = self.backup_dir / ".transaction.json.tmp"
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, journal)
        _fsync_directory(self.backup_dir)
        self._closed = True
        return {"transaction_id": self.transaction_id, "backup_dir": str(self.backup_dir)}

    def __exit__(self, exc_type, exc, traceback):
        if not self._closed:
            self.rollback()
        return False
