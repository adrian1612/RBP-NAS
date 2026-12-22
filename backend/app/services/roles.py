"""Metadata-only logical storage roles.

A role is stable service intent; a filesystem UUID is the replaceable physical
identity. This module does not create mountpoints, mount filesystems, or change
any service configuration.
"""
import fcntl
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .registry import validate_friendly_name

SCHEMA_VERSION = 1
ROLE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
DATASET_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$")
FILESYSTEMS = {"ntfs", "exfat", "vfat", "ext4"}


class RoleRegistryError(RuntimeError):
    """The logical role registry is unavailable or invalid."""


class RoleValidationError(ValueError):
    """A requested logical role is invalid."""


class RoleConflict(ValueError):
    """A logical role conflicts with existing metadata."""


def validate_role_id(value):
    if not isinstance(value, str) or len(value) > 48 or not ROLE_ID_PATTERN.fullmatch(value):
        raise RoleValidationError("Use a lowercase role ID with letters, numbers, and single hyphens.")
    return value


def validate_dataset_path(value):
    """Return a normalized relative dataset path; an empty path means drive root."""
    if not isinstance(value, str) or len(value) > 512:
        raise RoleValidationError("Dataset path must be a relative path no longer than 512 characters.")
    if value in {"", "."}:
        return ""
    if value.startswith("/") or "\\" in value or "\x00" in value:
        raise RoleValidationError("Dataset path must be relative and cannot contain backslashes.")
    parts = value.split("/")
    if any(part in {"", ".", ".."} or not DATASET_SEGMENT_PATTERN.fullmatch(part)
           or part.endswith((".", " ")) for part in parts):
        raise RoleValidationError("Dataset path contains an unsafe or invalid directory name.")
    return "/".join(parts)


def validate_role_uuid(value):
    if not isinstance(value, str) or not value or len(value) > 128 or value.strip() != value:
        raise RoleValidationError("A valid filesystem UUID is required.")
    if any(ord(char) < 33 or ord(char) > 126 or char in "/\\:" for char in value):
        raise RoleValidationError("Filesystem UUID contains invalid characters.")
    return value


class StorageRoleRegistry:
    """Persist role-to-UUID metadata without touching disks or service configs."""

    def __init__(self, path):
        self.path = Path(path)

    def list(self):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise RoleRegistryError("Unable to inspect logical storage roles.") from exc
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise RoleRegistryError("Logical storage role registry must be a regular file.")
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, UnicodeError, ValueError) as exc:
            raise RoleRegistryError("Unable to read logical storage roles.") from exc
        if (not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION
                or not isinstance(data.get("roles"), list)
                or any(not isinstance(item, dict) for item in data["roles"])):
            raise RoleRegistryError("Logical storage role registry has an unsupported or invalid format.")
        # Validate persisted records too; never return unsafe paths or malformed IDs.
        for item in data["roles"]:
            try:
                validate_role_id(item.get("role_id"))
                validate_friendly_name(item.get("name"))
                validate_role_uuid(item.get("uuid"))
                validate_dataset_path(item.get("dataset", ""))
                if item.get("filesystem") not in FILESYSTEMS:
                    raise RoleValidationError("Unsupported filesystem.")
            except (RoleValidationError, ValueError, TypeError) as exc:
                raise RoleRegistryError("Logical storage role registry contains an invalid record.") from exc
        ids = [item["role_id"] for item in data["roles"]]
        names = [item["name"].casefold() for item in data["roles"]]
        if len(ids) != len(set(ids)) or len(names) != len(set(names)):
            raise RoleRegistryError("Logical storage role registry contains duplicate roles.")
        return data["roles"]

    def create(self, *, role_id, name, uuid, filesystem, dataset=""):
        role_id = validate_role_id(role_id)
        name = validate_friendly_name(name)
        uuid = validate_role_uuid(uuid)
        dataset = validate_dataset_path(dataset)
        if filesystem not in FILESYSTEMS:
            raise RoleValidationError("This filesystem is not supported for logical storage roles.")
        self._ensure_parent()
        lock_path = self.path.with_name(self.path.name + ".lock")
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        try:
            lock_fd = os.open(lock_path, flags, 0o600)
        except OSError as exc:
            raise RoleRegistryError("Unable to lock logical storage role registry.") from exc
        try:
            lock_info = os.fstat(lock_fd)
            if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid()
                    or stat.S_IMODE(lock_info.st_mode) != 0o600):
                raise RoleRegistryError("Logical storage role lock permissions or type are unsafe.")
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            roles = self.list()
            if any(item["role_id"] == role_id for item in roles):
                raise RoleConflict("That logical role ID is already in use.")
            if any(item["name"].casefold() == name.casefold() for item in roles):
                raise RoleConflict("That logical role name is already in use.")
            record = {
                "role_id": role_id,
                "name": name,
                "uuid": uuid,
                "filesystem": filesystem,
                "dataset": dataset,
                "service_path": f"/mnt/rbp-nas/roles/{role_id}",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self._write(roles + [record])
            return record
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)

    def _ensure_parent(self):
        directory = self.path.parent
        try:
            directory.mkdir(parents=True, exist_ok=True)
            for component in (directory, *directory.parents):
                info = component.lstat()
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                    raise RoleRegistryError("Logical storage role path contains a symlink or non-directory.")
            info = directory.lstat()
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022:
                raise RoleRegistryError("Logical storage role directory ownership or permissions are unsafe.")
        except RoleRegistryError:
            raise
        except OSError as exc:
            raise RoleRegistryError("Logical storage role directory is unavailable.") from exc

    def _write(self, roles):
        directory = self.path.parent
        temporary = None
        try:
            self._ensure_parent()
            if self.path.is_symlink():
                raise RoleRegistryError("Refusing to replace a symbolic-link role registry.")
            fd, name = tempfile.mkstemp(prefix=".rbp-nas-roles-", suffix=".tmp", dir=directory)
            temporary = Path(name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"schema_version": SCHEMA_VERSION, "roles": roles}, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
            dir_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except RoleRegistryError:
            raise
        except OSError as exc:
            raise RoleRegistryError("Unable to save logical storage roles.") from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
