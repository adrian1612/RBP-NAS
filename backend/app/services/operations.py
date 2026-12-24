"""Durable, secret-redacted audit journal for privileged host operations.

The journal records only bounded metadata. It never stores request bodies, helper
stdout/stderr, credentials, or arbitrary diagnostics.
"""
import fcntl
import json
import os
import re
import stat
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
MAX_RECORDS = 1000
SAFE_TOKEN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
SAFE_TARGET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
STATUSES = {"running", "succeeded", "failed", "interrupted"}


class OperationJournalError(RuntimeError):
    """Audit journal is unavailable, unsafe, or invalid."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _validate_record(record):
    if not isinstance(record, dict):
        raise OperationJournalError("Operation record must be an object.")
    for key in ("operation_id", "actor", "capability", "operation", "target_type", "target_id", "started_at", "status"):
        if not isinstance(record.get(key), str) or not record[key]:
            raise OperationJournalError("Operation record is incomplete.")
    if not re.fullmatch(r"[0-9a-f]{32}", record["operation_id"]):
        raise OperationJournalError("Operation ID is invalid.")
    if not SAFE_TOKEN.fullmatch(record["capability"]) or not SAFE_TOKEN.fullmatch(record["operation"]):
        raise OperationJournalError("Operation identifier is invalid.")
    if record["status"] not in STATUSES:
        raise OperationJournalError("Operation status is invalid.")
    if not SAFE_TOKEN.fullmatch(record["target_type"]) or not SAFE_TARGET.fullmatch(record["target_id"]):
        raise OperationJournalError("Operation target is invalid.")
    if len(record["actor"]) > 128 or len(record["started_at"]) > 64:
        raise OperationJournalError("Operation metadata exceeds its limit.")
    if record.get("diagnostic") is not None and (not isinstance(record["diagnostic"], str) or len(record["diagnostic"]) > 240):
        raise OperationJournalError("Operation diagnostic is invalid.")
    return record


class OperationJournal:
    """Atomic, locked JSON journal with explicit interrupted-operation recovery."""

    def __init__(self, path):
        self.path = Path(path)

    def _lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(self.path.name + ".lock")
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError as exc:
            raise OperationJournalError("Unable to lock operation journal.") from exc
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            os.close(fd)
            raise OperationJournalError("Operation journal lock permissions or type are unsafe.")
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def _read(self):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise OperationJournalError("Unable to inspect operation journal.") from exc
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise OperationJournalError("Operation journal must be a regular file.")
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                opened = os.fstat(handle.fileno())
                if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.geteuid()
                        or stat.S_IMODE(opened.st_mode) != 0o600):
                    raise OperationJournalError("Operation journal ownership or permissions are unsafe.")
                data = json.load(handle)
        except OperationJournalError:
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            raise OperationJournalError("Unable to read operation journal.") from exc
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION or not isinstance(data.get("operations"), list):
            raise OperationJournalError("Operation journal format is unsupported or invalid.")
        records = [_validate_record(item) for item in data["operations"]]
        ids = [item["operation_id"] for item in records]
        if len(ids) != len(set(ids)):
            raise OperationJournalError("Operation journal contains duplicate IDs.")
        return records

    def _write(self, records):
        temporary = None
        try:
            fd, name = tempfile.mkstemp(prefix=".rbp-nas-operations-", suffix=".tmp", dir=self.path.parent)
            temporary = Path(name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"schema_version": SCHEMA_VERSION, "operations": records[-MAX_RECORDS:]},
                          handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
            dir_fd = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except (OSError, ValueError) as exc:
            raise OperationJournalError("Unable to save operation journal.") from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass

    def start(self, *, actor, capability, operation, target_type, target_id):
        if not isinstance(actor, str) or not actor or len(actor) > 128:
            raise OperationJournalError("Operation actor is invalid.")
        record = _validate_record({
            "operation_id": uuid.uuid4().hex,
            "actor": actor,
            "capability": capability,
            "operation": operation,
            "target_type": target_type,
            "target_id": target_id,
            "started_at": _now(),
            "finished_at": None,
            "status": "running",
            "outcome": None,
            "diagnostic": None,
        })
        lock_fd = self._lock()
        try:
            records = self._read()
            records.append(record)
            self._write(records)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        return dict(record)

    def finish(self, operation_id, *, status, outcome, diagnostic=None):
        if status not in {"succeeded", "failed"} or outcome not in {
            "verified", "helper-failed", "postcondition-mismatch", "discovery-failed"
        }:
            raise OperationJournalError("Operation final state is invalid.")
        if diagnostic is not None:
            diagnostic = str(diagnostic)[:240]
        lock_fd = self._lock()
        try:
            records = self._read()
            matches = [item for item in records if item["operation_id"] == operation_id]
            if len(matches) != 1 or matches[0]["status"] != "running":
                raise OperationJournalError("Running operation record was not found.")
            matches[0].update(status=status, outcome=outcome, diagnostic=diagnostic, finished_at=_now())
            self._write(records)
            return dict(matches[0])
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def recover_interrupted(self):
        """Mark records left running by a previous process as outcome-unknown."""
        lock_fd = self._lock()
        try:
            records = self._read()
            changed = False
            for record in records:
                if record["status"] == "running":
                    record.update(
                        status="interrupted",
                        outcome="unknown",
                        diagnostic="Process ended before the operation outcome was recorded.",
                        finished_at=_now(),
                    )
                    changed = True
            if changed:
                self._write(records)
            return sum(1 for item in records if item["status"] == "interrupted")
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def list(self, limit=100):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise OperationJournalError("Operation history limit is invalid.")
        lock_fd = self._lock()
        try:
            return [dict(item) for item in reversed(self._read()[-limit:])]
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
