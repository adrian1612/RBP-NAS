"""Durable rollback primitives for installer-owned file and directory changes.

This module does not install packages, create accounts, or change service state.
Callers must complete read-only preflight and obtain explicit owner confirmation.
"""
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from pathlib import Path


class TransactionError(RuntimeError):
    """Raised when a safe transactional file operation cannot be completed."""


DEFAULT_ALLOWED_ROOTS = (
    Path("/opt/rbp-nas"), Path("/etc/rbp-nas"),
    Path("/etc/systemd/system"), Path("/usr/local/libexec"),
    Path("/etc/sudoers.d"),
)
JOURNAL_NAME = "transaction.json"
SCHEMA_VERSION = 3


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


def _safe_directory(path, *, create=False):
    path = Path(path)
    if not path.is_absolute():
        raise TransactionError("Transaction directories must use absolute paths.")
    # Reject symlinked ancestors before creating or trusting a private directory.
    for component in (path, *path.parents):
        if component == Path("/"):
            break
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise TransactionError("Unable to inspect transaction directory path.") from exc
        if stat.S_ISLNK(info.st_mode):
            raise TransactionError("Transaction directory path contains a symbolic link.")
    parent = path.parent
    try:
        parent_info = parent.lstat()
    except OSError as exc:
        raise TransactionError("Transaction directory parent must already exist.") from exc
    if (not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode)
            or parent_info.st_uid != os.geteuid() or stat.S_IMODE(parent_info.st_mode) & 0o022):
        raise TransactionError("Transaction directory parent ownership or permissions are unsafe.")
    if create:
        try:
            path.mkdir(mode=0o700)
            _fsync_directory(parent)
        except FileExistsError:
            pass
        except OSError as exc:
            raise TransactionError("Unable to create private transaction directory.") from exc
    try:
        info = path.lstat()
    except OSError as exc:
        raise TransactionError("Transaction directory is unavailable.") from exc
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise TransactionError("Transaction directory must be a real directory.")
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise TransactionError("Transaction directory must be owned by the effective user and private (0700).")
    return path


def _validate_target(target, allowed_roots):
    target = Path(os.path.abspath(os.fspath(target)))
    if target.name in {"", ".", ".."}:
        raise TransactionError("Target path must be an absolute file path.")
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
        if component == target and not stat.S_ISREG(info.st_mode):
            raise TransactionError("Existing target is not a regular file.")
    if not target.parent.is_dir():
        raise TransactionError("Target parent directory must already exist.")
    return target


def _validate_directory_target(target, allowed_roots):
    target = Path(os.path.abspath(os.fspath(target)))
    if not any((_is_within(target, root) or target == root) for root in allowed_roots):
        raise TransactionError("Directory target is outside the installer-managed path allowlist.")
    for component in (target, *target.parents):
        if component == Path("/"):
            break
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise TransactionError("Unable to inspect directory path safely.") from exc
        if stat.S_ISLNK(info.st_mode):
            raise TransactionError("Directory path contains a symbolic link.")
        if component == target and not stat.S_ISDIR(info.st_mode):
            raise TransactionError("Existing directory target is not a directory.")
    if not target.parent.is_dir():
        raise TransactionError("Directory parent must already exist.")
    return target


def _digest(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _atomic_json(directory, record):
    directory = _safe_directory(directory)
    fd, name = tempfile.mkstemp(prefix=".journal-", dir=directory)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, directory / JOURNAL_NAME)
        _fsync_directory(directory)
    except Exception:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


def _read_journal(directory):
    journal = Path(directory) / JOURNAL_NAME
    try:
        info = journal.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise TransactionError("Transaction journal permissions or type are unsafe.")
        raw = journal.read_text(encoding="utf-8")
        record = json.loads(raw)
    except TransactionError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TransactionError("Transaction journal is missing or invalid.") from exc
    if not isinstance(record, dict) or record.get("product") != "RBP-NAS" or record.get("schema") not in {2, SCHEMA_VERSION}:
        raise TransactionError("Unsupported transaction journal.")
    if record["schema"] == SCHEMA_VERSION:
        roots = record.get("allowed_roots")
        if (not isinstance(roots, list) or not roots or len(roots) > 16
                or any(not isinstance(root, str) or not Path(root).is_absolute()
                       or str(Path(root)) != root for root in roots)
                or len(set(roots)) != len(roots)):
            raise TransactionError("Transaction journal allowed-root metadata is invalid.")
        metadata = record.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("purpose") not in {
                "generic", "core-payload", "runtime-provision",
                "configuration-candidates", "service-activation"}:
            raise TransactionError("Transaction journal purpose metadata is invalid.")
        purpose = metadata["purpose"]
        if purpose in {"generic", "core-payload", "configuration-candidates"} and set(metadata) != {"purpose"}:
            raise TransactionError("Transaction journal purpose metadata contains unexpected fields.")
        if purpose == "service-activation" and metadata != {"purpose": purpose, "service": "rbp-nas.service"}:
            raise TransactionError("Service activation journal metadata is invalid.")
        if purpose == "runtime-provision":
            if (set(metadata) != {"purpose", "venv_path", "service_uid", "service_gid"}
                    or not isinstance(metadata["venv_path"], str)
                    or not Path(metadata["venv_path"]).is_absolute()
                    or not isinstance(metadata["service_uid"], int) or isinstance(metadata["service_uid"], bool)
                    or metadata["service_uid"] < 0
                    or not isinstance(metadata["service_gid"], int) or isinstance(metadata["service_gid"], bool)
                    or metadata["service_gid"] < 0):
                raise TransactionError("Runtime recovery metadata is invalid.")
    if (not isinstance(record.get("transaction_id"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", record["transaction_id"])
            or record.get("transaction_id") != Path(directory).name
            or not isinstance(record.get("actions"), list)):
        raise TransactionError("Transaction journal identity or actions are invalid.")
    if record.get("state") not in {"applying", "rollback_failed", "committed", "rolled_back"}:
        raise TransactionError("Transaction journal state is invalid.")
    return record


def _validate_recovery(directory, backup_root, allowed_roots, record):
    directory = Path(directory)
    if directory.parent != Path(backup_root) or directory.name != record["transaction_id"]:
        raise TransactionError("Transaction directory is outside the configured backup root.")
    _safe_directory(directory)
    allowed_roots = tuple(Path(os.path.abspath(root)) for root in allowed_roots)
    validated = []
    for index, action in enumerate(record["actions"]):
        if not isinstance(action, dict):
            raise TransactionError("Transaction action schema is invalid.")
        kind = action.get("kind")
        if kind == "file":
            expected_keys = {"kind", "target", "backup", "created", "uid", "gid", "mode", "sha256"}
            if record["schema"] == SCHEMA_VERSION:
                expected_keys.add("new_sha256")
            if set(action) != expected_keys:
                raise TransactionError("File transaction action schema is invalid.")
            if not isinstance(action["target"], str):
                raise TransactionError("Transaction target must be a string.")
            target = _validate_target(action["target"], allowed_roots)
            if not isinstance(action["created"], bool):
                raise TransactionError("File transaction action type is invalid.")
            if record["schema"] == SCHEMA_VERSION:
                if not isinstance(action["new_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", action["new_sha256"]):
                    raise TransactionError("New file checksum metadata is invalid.")
                try:
                    current_info = target.lstat()
                except FileNotFoundError:
                    current_info = None
                if current_info is None:
                    if not action["created"]:
                        raise TransactionError("An existing transaction target disappeared; refusing to recreate it.")
                else:
                    if not stat.S_ISREG(current_info.st_mode) or stat.S_ISLNK(current_info.st_mode):
                        raise TransactionError("Transaction target was replaced by a non-regular file.")
                    current_digest = _digest(target)
                    allowed_digests = {action["new_sha256"]}
                    if not action["created"]:
                        allowed_digests.add(action["sha256"])
                    if current_digest not in allowed_digests:
                        raise TransactionError("Transaction target changed after interruption; refusing to overwrite user changes.")
            if action["created"]:
                if any(action[key] is not None for key in ("backup", "uid", "gid", "mode", "sha256")):
                    raise TransactionError("Created-file action contains unexpected backup metadata.")
                backup = None
            else:
                expected_name = f"{index:04d}.backup"
                if action["backup"] != expected_name:
                    raise TransactionError("Backup reference is invalid.")
                if (not isinstance(action["uid"], int) or isinstance(action["uid"], bool) or action["uid"] < 0
                        or not isinstance(action["gid"], int) or isinstance(action["gid"], bool) or action["gid"] < 0
                        or not isinstance(action["mode"], int) or isinstance(action["mode"], bool) or not 0 <= action["mode"] <= 0o777
                        or not isinstance(action["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", action["sha256"])):
                    raise TransactionError("Backup metadata is invalid.")
                backup = directory / expected_name
                try:
                    info = backup.lstat()
                except OSError as exc:
                    raise TransactionError("A required transaction backup is missing.") from exc
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                    raise TransactionError("Transaction backup permissions or type are unsafe.")
                if _digest(backup) != action["sha256"]:
                    raise TransactionError("Transaction backup checksum does not match.")
        elif kind == "directory":
            if set(action) != {"kind", "target", "created", "uid", "gid", "mode"}:
                raise TransactionError("Directory transaction action schema is invalid.")
            if not isinstance(action["target"], str):
                raise TransactionError("Directory transaction target must be a string.")
            target = _validate_directory_target(action["target"], allowed_roots)
            if action["created"] is not True:
                raise TransactionError("Only newly created directories may be rolled back.")
            if (not isinstance(action["mode"], int) or isinstance(action["mode"], bool)
                    or not 0 <= action["mode"] <= 0o777
                    or action["uid"] is not None and (not isinstance(action["uid"], int) or action["uid"] < 0)
                    or action["gid"] is not None and (not isinstance(action["gid"], int) or action["gid"] < 0)):
                raise TransactionError("Directory ownership or mode metadata is invalid.")
            backup = None
        else:
            raise TransactionError("Unknown transaction action kind.")
        validated.append((target, backup, action))
    return validated


def recover_transaction(backup_dir, *, backup_root, allowed_roots=None):
    """Idempotently roll back an interrupted transaction after full validation."""
    directory = Path(backup_dir)
    _safe_directory(Path(backup_root))
    _safe_directory(directory)
    record = _read_journal(directory)
    if record["state"] == "committed":
        return {"transaction_id": record["transaction_id"], "state": "committed", "restored": 0}
    if record["state"] == "rolled_back":
        return {"transaction_id": record["transaction_id"], "state": "rolled_back", "restored": 0}
    if record["schema"] == SCHEMA_VERSION:
        recorded_roots = tuple(Path(root) for root in record["allowed_roots"])
        if allowed_roots is not None and tuple(Path(root) for root in allowed_roots) != recorded_roots:
            raise TransactionError("Supplied recovery allowlist differs from the durable transaction allowlist.")
        allowed_roots = recorded_roots
    elif allowed_roots is None:
        raise TransactionError("Legacy transaction has no durable target allowlist; provide an independently verified allowlist.")
    actions = _validate_recovery(directory, backup_root, allowed_roots, record)
    errors = []
    restored = 0
    for target, backup, action in reversed(actions):
        try:
            if action["kind"] == "directory":
                try:
                    info = target.lstat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
                    raise TransactionError("Created directory was replaced by a non-directory.")
                target.rmdir()
                _fsync_directory(target.parent)
            elif action["created"]:
                try:
                    info = target.lstat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise TransactionError("Created target was replaced by a non-regular file.")
                target.unlink()
                _fsync_directory(target.parent)
            else:
                FileTransaction._restore(target, backup, action["uid"], action["gid"], action["mode"])
            restored += 1
        except Exception as exc:
            errors.append(f"{target}: {type(exc).__name__}")
    if errors:
        record["state"] = "rollback_failed"
        record["rollback_errors"] = errors
        _atomic_json(directory, record)
        raise TransactionError("Rollback incomplete; recovery journal retained: " + "; ".join(errors))
    record["state"] = "rolled_back"
    record.pop("rollback_errors", None)
    _atomic_json(directory, record)
    return {"transaction_id": record["transaction_id"], "state": "rolled_back", "restored": restored}


def discover_transactions(backup_root):
    """Read-only inventory of durable journals; invalid entries are reported, never repaired."""
    root = Path(backup_root)
    _safe_directory(root)
    results = []
    try:
        entries = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise TransactionError("Unable to list installer transaction history.") from exc
    for entry in entries:
        try:
            info = entry.lstat()
            if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
                results.append({"transaction_id": entry.name, "state": "invalid",
                                "recovery_supported": False, "error": "Entry is not a real directory."})
                continue
            _safe_directory(entry)
            record = _read_journal(entry)
            targets = [action.get("target") for action in record["actions"]
                       if isinstance(action, dict) and isinstance(action.get("target"), str)]
            supported = record["schema"] == SCHEMA_VERSION
            metadata = record.get("metadata")
            purpose = metadata.get("purpose", "legacy") if isinstance(metadata, dict) else "legacy"
            results.append({
                "transaction_id": record["transaction_id"],
                "state": record["state"],
                "schema": record["schema"],
                "purpose": purpose,
                "targets": targets,
                "recovery_supported": supported,
                "reason": None if supported else "Legacy journal has no durable target allowlist; automatic recovery is disabled.",
            })
        except (TransactionError, OSError) as exc:
            results.append({"transaction_id": entry.name, "state": "invalid",
                            "recovery_supported": False, "error": str(exc)})
    return results


class FileTransaction:
    """Track atomic file replacement and empty-directory creation durably."""

    def __init__(self, backup_root, *, allowed_roots=DEFAULT_ALLOWED_ROOTS, metadata=None):
        self.backup_root = Path(backup_root)
        self.allowed_roots = tuple(Path(os.path.abspath(root)) for root in allowed_roots)
        self.metadata = dict(metadata or {"purpose": "generic"})
        self.transaction_id = uuid.uuid4().hex
        self.backup_dir = self.backup_root / self.transaction_id
        self._actions = []
        self._closed = False
        self._entered = False

    def _record(self, state="applying"):
        return {"product": "RBP-NAS", "schema": SCHEMA_VERSION,
                "transaction_id": self.transaction_id, "state": state,
                "allowed_roots": [str(root) for root in self.allowed_roots],
                "metadata": self.metadata,
                "actions": self._actions}

    def __enter__(self):
        _safe_directory(self.backup_root, create=True)
        _safe_directory(self.backup_dir, create=True)
        self._entered = True
        _atomic_json(self.backup_dir, self._record())
        return self

    def replace_file(self, target, content, *, mode=0o644, uid=None, gid=None):
        if self._closed or not self._entered:
            raise TransactionError("Transaction is not active.")
        if not isinstance(content, bytes):
            raise TransactionError("File content must be bytes.")
        if not isinstance(mode, int) or isinstance(mode, bool) or not 0 <= mode <= 0o777:
            raise TransactionError("File mode must be a permission mode from 0000 to 0777.")
        target = _validate_target(target, self.allowed_roots)
        try:
            info = target.lstat()
            existing = True
            if not stat.S_ISREG(info.st_mode):
                raise TransactionError("Existing target must be a regular file.")
        except FileNotFoundError:
            info = None
            existing = False

        backup_name = f"{len(self._actions):04d}.backup" if existing else None
        backup = self.backup_dir / backup_name if existing else None
        if existing:
            # Backup is durable before the intent record and before target mutation.
            with target.open("rb") as source, backup.open("xb") as destination:
                shutil.copyfileobj(source, destination)
                destination.flush()
                os.fsync(destination.fileno())
            os.chmod(backup, 0o600)
            _fsync_directory(self.backup_dir)
        action = {
            "kind": "file", "target": str(target), "backup": backup_name,
            "created": not existing,
            "uid": info.st_uid if existing else None,
            "gid": info.st_gid if existing else None,
            "mode": stat.S_IMODE(info.st_mode) if existing else None,
            "sha256": _digest(backup) if existing else None,
            "new_sha256": hashlib.sha256(content).hexdigest(),
        }
        self._actions.append(action)
        # Write-ahead intent: recovery can safely restore even if power fails next.
        _atomic_json(self.backup_dir, self._record())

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
            # Recheck immediately before replacement; the host installer must serialize transactions.
            _validate_target(target, self.allowed_roots)
            os.replace(temporary, target)
            _fsync_directory(target.parent)
        except Exception as exc:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise TransactionError("File replacement failed; durable rollback is available.") from exc
        return {"target": str(target), "created": not existing,
                "backup": str(backup) if backup else None}

    def create_directory(self, target, *, mode=0o755, uid=None, gid=None):
        """Create one directory; rollback removes it only if it remains empty."""
        if self._closed or not self._entered:
            raise TransactionError("Transaction is not active.")
        if not isinstance(mode, int) or isinstance(mode, bool) or not 0 <= mode <= 0o777:
            raise TransactionError("Directory mode must be a permission mode from 0000 to 0777.")
        if uid is not None and (not isinstance(uid, int) or uid < 0):
            raise TransactionError("Directory UID is invalid.")
        if gid is not None and (not isinstance(gid, int) or gid < 0):
            raise TransactionError("Directory GID is invalid.")
        target = _validate_directory_target(target, self.allowed_roots)
        try:
            info = target.lstat()
        except FileNotFoundError:
            info = None
        if info is not None:
            if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
                raise TransactionError("Existing directory path is not a real directory.")
            return {"target": str(target), "created": False}
        action = {"kind": "directory", "target": str(target), "created": True,
                  "uid": uid, "gid": gid, "mode": mode}
        self._actions.append(action)
        _atomic_json(self.backup_dir, self._record())
        try:
            target.mkdir(mode=mode)
            if uid is not None or gid is not None:
                os.chown(target, -1 if uid is None else uid, -1 if gid is None else gid)
            os.chmod(target, mode)
            _fsync_directory(target.parent)
        except Exception as exc:
            raise TransactionError("Directory creation failed; durable rollback is available.") from exc
        return {"target": str(target), "created": True}

    @staticmethod
    def _restore(target, backup, uid=None, gid=None, mode=None):
        target = Path(target)
        backup = Path(backup)
        _validate_target(target, (target.parent,))
        fd, temporary_name = tempfile.mkstemp(prefix=".rbp-nas-restore-", dir=target.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as output, backup.open("rb") as source:
                shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
            if mode is not None:
                os.chmod(temporary, mode)
            if uid is not None and gid is not None:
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
        # Never mark closed before durable rollback succeeds.
        result = recover_transaction(self.backup_dir, backup_root=self.backup_root,
                                     allowed_roots=self.allowed_roots)
        self._closed = result["state"] == "rolled_back"

    def commit(self):
        if self._closed or not self._entered:
            raise TransactionError("Transaction is not active.")
        record = self._record("committed")
        _atomic_json(self.backup_dir, record)
        self._closed = True
        return {"transaction_id": self.transaction_id, "backup_dir": str(self.backup_dir)}

    def __exit__(self, exc_type, exc, traceback):
        if not self._closed:
            self.rollback()
        return False
