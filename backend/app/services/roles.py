"""Logical storage role metadata and read-only backing-mount verification.

A role is stable service intent; a filesystem UUID is the replaceable physical
identity. Verification never creates mountpoints, mounts filesystems, or changes
service configuration. Stable role-path activation remains a separate milestone.
"""
import fcntl
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from datetime import datetime, timezone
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
                role_id = validate_role_id(item.get("role_id"))
                if item.get("service_path") != f"/mnt/rbp-nas/roles/{role_id}":
                    raise RoleValidationError("Persisted logical role service path does not match its role ID.")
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



def _unescape_mountinfo(value):
    """Decode the octal escapes defined by /proc/*/mountinfo."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), value)


def parse_mountinfo(content):
    """Return mount records keyed by kernel major:minor device identity."""
    if not isinstance(content, str):
        raise RoleRegistryError("Mount information is unavailable.")
    records = []
    for line in content.splitlines():
        try:
            before, after = line.split(" - ", 1)
            left = before.split()
            right = after.split()
            if len(left) < 6 or len(right) < 2 or not re.fullmatch(r"\d+:\d+", left[2]):
                raise ValueError("invalid mountinfo record")
            records.append({
                "major_minor": left[2],
                "mountpoint": _unescape_mountinfo(left[4]),
                "filesystem": right[0],
                "source": _unescape_mountinfo(right[1]),
            })
        except (ValueError, IndexError) as exc:
            raise RoleRegistryError("Kernel mount information is malformed.") from exc
    return records


def verify_role_backing(role, drive, mountinfo, stat_func=None, realpath_func=None):
    """Verify the currently mounted backing dataset, without creating paths.

    This does not activate the future stable role mount path. It proves only
    that the registered filesystem is mounted at one of its discovered current
    mountpoints and that the selected dataset is an existing directory beneath it.
    """
    stat_func = stat_func or os.stat
    realpath_func = realpath_func or os.path.realpath
    if not isinstance(drive, dict) or drive.get("uuid") != role.get("uuid"):
        return {"status": "missing", "verified": False, "reason": "Expected drive is not connected."}
    if drive.get("filesystem") != role.get("filesystem"):
        return {"status": "identity-mismatch", "verified": False, "reason": "Connected filesystem type does not match the role."}
    if not drive.get("removable") or drive.get("read_only"):
        return {"status": "unsafe", "verified": False, "reason": "Backing drive is not a writable removable volume."}
    major_minor = drive.get("major_minor")
    if not isinstance(major_minor, str) or not re.fullmatch(r"\d+:\d+", major_minor):
        return {"status": "unverified", "verified": False, "reason": "Kernel device identity is unavailable."}
    records = [item for item in parse_mountinfo(mountinfo)
               if item["major_minor"] == major_minor]
    # A bind-mounted role path may also appear in lsblk inventory; it is not
    # the original backing mount and must not make backing verification ambiguous.
    role_target = role.get("service_path")
    drive_mountpoints = [
        point for point in (drive.get("mountpoints") or [])
        if point != role_target and not (isinstance(point, str) and role_target
                                         and point.startswith(role_target.rstrip("/") + "/"))
    ]
    matches = [item for item in records
               if item["mountpoint"] in drive_mountpoints]
    if len(matches) != 1:
        return {"status": "unmounted" if not matches else "ambiguous", "verified": False,
                "reason": "The expected filesystem is not mounted at exactly one discovered mountpoint."}
    mountpoint = matches[0]["mountpoint"]
    if not mountpoint.startswith("/") or mountpoint == "/":
        return {"status": "unsafe", "verified": False, "reason": "Root and non-absolute mount targets cannot back a storage role."}
    dataset = role.get("dataset") or ""
    candidate = os.path.join(mountpoint, *dataset.split("/")) if dataset else mountpoint
    try:
        root_real = realpath_func(mountpoint)
        candidate_real = realpath_func(candidate)
        if os.path.commonpath([root_real, candidate_real]) != root_real:
            return {"status": "unsafe-dataset", "verified": False, "reason": "Dataset resolves outside its mounted filesystem."}
        metadata = stat_func(candidate)
        if not stat.S_ISDIR(metadata.st_mode):
            return {"status": "dataset-missing", "verified": False, "reason": "The selected dataset directory does not exist."}
    except (OSError, ValueError):
        return {"status": "dataset-missing", "verified": False, "reason": "The selected dataset directory is unavailable."}
    return {
        "status": "backing-verified",
        "verified": True,
        "mountpoint": mountpoint,
        "dataset_path": candidate,
        "filesystem": matches[0]["filesystem"],
        "major_minor": major_minor,
        "service_path_ready": False,
        "reason": "Backing filesystem and dataset verified; stable role mount is not activated.",
    }
