"""Durable, validated service-to-role dependency records.

Adapters own these records. The web client cannot declare or clear dependencies.
"""
import fcntl
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from datetime import datetime, timezone

SCHEMA_VERSION = 1
SERVICE_TYPES = {"samba", "syncthing", "pigallery2"}
IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class DependencyRegistryError(RuntimeError):
    """Dependency metadata is unavailable, unsafe, or invalid."""


def _validate(record):
    if not isinstance(record, dict):
        raise DependencyRegistryError("Dependency record must be an object.")
    dependency_id = record.get("dependency_id")
    role_id = record.get("role_id")
    service = record.get("service")
    target_id = record.get("target_id")
    if not isinstance(dependency_id, str) or not IDENTIFIER.fullmatch(dependency_id):
        raise DependencyRegistryError("Dependency ID is invalid.")
    if not isinstance(role_id, str) or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", role_id):
        raise DependencyRegistryError("Dependency role ID is invalid.")
    if service not in SERVICE_TYPES:
        raise DependencyRegistryError("Dependency service type is unsupported.")
    if not isinstance(target_id, str) or not IDENTIFIER.fullmatch(target_id):
        raise DependencyRegistryError("Dependency target identity is invalid.")
    if record.get("state") not in {"active", "inactive"}:
        raise DependencyRegistryError("Dependency state is invalid.")
    return record


class ServiceDependencyRegistry:
    """Atomic registry for adapter-owned service dependencies."""

    def __init__(self, path):
        self.path = Path(path)

    def list(self, role_id=None, active_only=False):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise DependencyRegistryError("Unable to inspect service dependencies.") from exc
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise DependencyRegistryError("Service dependency registry must be a regular file.")
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, UnicodeError, ValueError) as exc:
            raise DependencyRegistryError("Unable to read service dependencies.") from exc
        if (not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION
                or not isinstance(data.get("dependencies"), list)):
            raise DependencyRegistryError("Service dependency registry has an unsupported or invalid format.")
        records = [_validate(item) for item in data["dependencies"]]
        ids = [item["dependency_id"] for item in records]
        if len(ids) != len(set(ids)):
            raise DependencyRegistryError("Service dependency registry contains duplicate IDs.")
        if role_id is not None:
            records = [item for item in records if item["role_id"] == role_id]
        if active_only:
            records = [item for item in records if item["state"] == "active"]
        return records

    def put(self, *, dependency_id, role_id, service, target_id, state="active"):
        record = _validate({
            "dependency_id": dependency_id, "role_id": role_id, "service": service,
            "target_id": target_id, "state": state,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(self.path.name + ".lock")
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError as exc:
            raise DependencyRegistryError("Unable to lock service dependency registry.") from exc
        try:
            lock_info = os.fstat(lock_fd)
            if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid()
                    or stat.S_IMODE(lock_info.st_mode) != 0o600):
                raise DependencyRegistryError("Service dependency lock permissions or type are unsafe.")
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            records = self.list()
            records = [item for item in records if item["dependency_id"] != dependency_id]
            records.append(record)
            self._write(records)
            return record
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)

    def remove(self, dependency_id):
        if not isinstance(dependency_id, str) or not IDENTIFIER.fullmatch(dependency_id):
            raise DependencyRegistryError("Dependency ID is invalid.")
        lock_path = self.path.with_name(self.path.name + ".lock")
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError as exc:
            raise DependencyRegistryError("Unable to lock service dependency registry.") from exc
        try:
            lock_info = os.fstat(lock_fd)
            if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid()
                    or stat.S_IMODE(lock_info.st_mode) != 0o600):
                raise DependencyRegistryError("Service dependency lock permissions or type are unsafe.")
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            records = self.list()
            remaining = [item for item in records if item["dependency_id"] != dependency_id]
            if len(remaining) == len(records):
                return False
            self._write(remaining)
            return True
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)

    def _write(self, records):
        temporary = None
        try:
            fd, name = tempfile.mkstemp(prefix=".rbp-nas-dependencies-", suffix=".tmp", dir=self.path.parent)
            temporary = Path(name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"schema_version": SCHEMA_VERSION, "dependencies": records},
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
            raise DependencyRegistryError("Unable to save service dependencies.") from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
