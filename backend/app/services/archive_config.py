"""Private, service-account-owned archive mapping configuration.

The web API stores only role IDs and safe relative paths. The archive worker
revalidates the backing UUID and filesystem on every run.
"""
import fcntl
import json
import os
import stat
import tempfile
from pathlib import Path

from .archive import ArchiveError, _paths_overlap, _role_relative_path, _safe_relative


class ArchiveConfigStoreError(RuntimeError):
    """Archive mapping configuration could not be read or safely replaced."""


def validate_mappings(mappings, roles):
    if not isinstance(mappings, list) or not mappings or len(mappings) > 64:
        raise ArchiveConfigStoreError("Provide between 1 and 64 archive mappings.")
    role_by_id = {item.get("role_id"): item for item in roles if isinstance(item, dict)}
    seen_sources, seen_destinations = set(), set()
    mapped_paths = []
    normalized = []
    for mapping in mappings:
        if not isinstance(mapping, dict) or set(mapping) != {"role_id", "source", "destination"}:
            raise ArchiveConfigStoreError("Each mapping must contain only role_id, source, and destination.")
        role_id = mapping.get("role_id")
        if not isinstance(role_id, str) or role_id not in role_by_id:
            raise ArchiveConfigStoreError("Select an existing logical storage role for every mapping.")
        try:
            source = _safe_relative(mapping.get("source"))
            destination = _safe_relative(mapping.get("destination"))
        except ArchiveError as exc:
            raise ArchiveConfigStoreError(str(exc)) from exc
        if _paths_overlap(source, destination):
            raise ArchiveConfigStoreError("Archive source and destination must be separate, non-overlapping directories.")
        source_key, destination_key = (role_id, str(source)), (role_id, str(destination))
        if source_key in seen_sources or destination_key in seen_destinations:
            raise ArchiveConfigStoreError("Archive mappings cannot reuse a source or destination within the same storage role.")
        seen_sources.add(source_key)
        seen_destinations.add(destination_key)
        role = role_by_id[role_id]
        backing_uuid = role.get("uuid", role_id)
        for mapped_uuid, mapped_path in mapped_paths:
            if mapped_uuid == backing_uuid and (
                    _paths_overlap(_role_relative_path(role, source), mapped_path)
                    or _paths_overlap(_role_relative_path(role, destination), mapped_path)):
                raise ArchiveConfigStoreError("Archive mappings cannot contain overlapping source or destination trees.")
        mapped_paths.extend((
            (backing_uuid, _role_relative_path(role, source)),
            (backing_uuid, _role_relative_path(role, destination)),
        ))
        normalized.append({"role_id": role_id, "source": str(source), "destination": str(destination)})
    return normalized


class ArchiveConfigStore:
    """Read and atomically replace a private config owned by the NAS service account."""

    def __init__(self, path):
        self.path = Path(path)

    def _parent(self):
        if not self.path.is_absolute():
            raise ArchiveConfigStoreError("Archive configuration path must be absolute.")
        parent = self.path.parent
        try:
            info = parent.lstat()
        except OSError as exc:
            raise ArchiveConfigStoreError("Archive configuration directory is unavailable.") from exc
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022):
            raise ArchiveConfigStoreError("Archive configuration directory ownership or permissions are unsafe.")
        return parent

    def read(self):
        self._parent()
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(self.path, flags)
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise ArchiveConfigStoreError("Archive configuration is unavailable or unsafe.") from exc
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 256 * 1024):
                raise ArchiveConfigStoreError("Archive configuration ownership, permissions, type, or size are unsafe.")
            with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as stream:
                data = json.load(stream)
        except ArchiveConfigStoreError:
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            raise ArchiveConfigStoreError("Archive configuration is unreadable or malformed.") from exc
        finally:
            os.close(fd)
        if (not isinstance(data, dict) or set(data) != {"schema_version", "mappings"}
                or data.get("schema_version") != 1 or not isinstance(data.get("mappings"), list)):
            raise ArchiveConfigStoreError("Archive configuration has an unsupported schema.")
        return data["mappings"]

    def write(self, mappings):
        parent = self._parent()
        lock_path = self.path.with_name(self.path.name + ".lock")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            lock_fd = os.open(lock_path, flags, 0o600)
        except OSError as exc:
            raise ArchiveConfigStoreError("Archive configuration lock is unavailable or unsafe.") from exc
        temporary = None
        backup_temporary = None
        try:
            lock_info = os.fstat(lock_fd)
            if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid()
                    or stat.S_IMODE(lock_info.st_mode) != 0o600):
                raise ArchiveConfigStoreError("Archive configuration lock ownership or permissions are unsafe.")
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                current = self.path.lstat()
            except FileNotFoundError:
                current = None
            if current is not None and (
                    not stat.S_ISREG(current.st_mode) or stat.S_ISLNK(current.st_mode)
                    or current.st_uid != os.geteuid() or stat.S_IMODE(current.st_mode) != 0o600):
                raise ArchiveConfigStoreError("Existing archive configuration is not a private service-owned file.")
            payload = json.dumps(
                {"schema_version": 1, "mappings": mappings},
                indent=2, sort_keys=True,
            ).encode("utf-8") + b"\n"
            if len(payload) > 256 * 1024:
                raise ArchiveConfigStoreError("Archive configuration exceeds the size limit.")
            if current is not None:
                backup_path = self.path.with_name(self.path.name + ".previous")
                try:
                    backup_info = backup_path.lstat()
                except FileNotFoundError:
                    backup_info = None
                if backup_info is not None and (
                        not stat.S_ISREG(backup_info.st_mode) or stat.S_ISLNK(backup_info.st_mode)
                        or backup_info.st_uid != os.geteuid()
                        or stat.S_IMODE(backup_info.st_mode) != 0o600):
                    raise ArchiveConfigStoreError("Existing archive configuration backup is not a private service-owned file.")
                backup_fd, backup_name = tempfile.mkstemp(prefix=".archive-config-backup-", dir=parent)
                backup_temporary = Path(backup_name)
                with os.fdopen(backup_fd, "wb") as stream:
                    stream.write(self.path.read_bytes())
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(backup_temporary, 0o600)
                os.replace(backup_temporary, backup_path)
                backup_temporary = None
            fd, name = tempfile.mkstemp(prefix=".archive-config-", dir=parent)
            temporary = Path(name)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
            directory_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except ArchiveConfigStoreError:
            raise
        except OSError as exc:
            raise ArchiveConfigStoreError("Unable to persist archive configuration safely.") from exc
        finally:
            if backup_temporary is not None:
                try:
                    backup_temporary.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
            if temporary is not None:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
            os.close(lock_fd)
        return {"status": "saved", "mapping_count": len(mappings)}
