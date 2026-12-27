"""Append-only media archive worker for explicitly mapped logical storage roles.

The worker never modifies Syncthing or deletes/overwrites archive files. It requires
an exact mounted role target whose kernel major:minor matches the registered UUID.
"""
import fcntl
import json
import os
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from .roles import StorageRoleRegistry, parse_mountinfo

MAX_CONFIG_BYTES = 256 * 1024
RSYNC = "/usr/bin/rsync"
LSBLK = "/usr/bin/lsblk"


class ArchiveError(RuntimeError):
    """Archive configuration or host state is unsafe."""


def _read_config(path):
    target = Path(path)
    if not target.is_absolute():
        raise ArchiveError("Archive configuration path must be absolute.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        raise ArchiveError("Archive configuration is unavailable or unsafe.") from exc
    try:
        info = os.fstat(fd)
        mode = stat.S_IMODE(info.st_mode)
        service_owned = info.st_uid == os.geteuid() and not mode & 0o077
        service_groups = set(os.getgroups()) | {os.getegid()}
        root_managed = (
            info.st_uid == 0 and mode == 0o640 and info.st_gid in service_groups
        )
        if (not stat.S_ISREG(info.st_mode) or not (service_owned or root_managed)
                or info.st_size > MAX_CONFIG_BYTES):
            raise ArchiveError("Archive configuration type, ownership, permissions, or size are unsafe.")
        with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as handle:
            data = json.load(handle)
    except ArchiveError:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise ArchiveError("Archive configuration is unreadable or malformed.") from exc
    finally:
        os.close(fd)
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("mappings"), list):
        raise ArchiveError("Archive configuration has an unsupported schema.")
    if not data["mappings"] or len(data["mappings"]) > 64:
        raise ArchiveError("Archive configuration must contain between 1 and 64 mappings.")
    return data["mappings"]


def _paths_overlap(left, right):
    """Return true when two relative directory trees are equal or nested."""
    return left == right or left in right.parents or right in left.parents


def _role_relative_path(role, relative):
    """Resolve a role-relative path into its logical location on the backing volume."""
    dataset = role.get("dataset") or ""
    return (Path(dataset) / relative) if dataset else relative


def _safe_relative(value):
    if not isinstance(value, str) or not value or value.startswith("/") or "\\\\" in value or "\x00" in value:
        raise ArchiveError("Archive mapping paths must be non-empty relative paths.")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ArchiveError("Archive mapping contains an unsafe path.")
    return Path(*parts)


def _check_tree_path(root, relative, *, create=False):
    root = Path(root)
    try:
        root_info = root.lstat()
    except OSError as exc:
        raise ArchiveError("The verified storage role path is unavailable.") from exc
    if not stat.S_ISDIR(root_info.st_mode) or stat.S_ISLNK(root_info.st_mode):
        raise ArchiveError("The storage role path is not a real directory.")
    current = root
    for part in relative.parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if create:
                current.mkdir(mode=0o750)
                info = current.lstat()
            else:
                raise ArchiveError("The mapped source directory is unavailable.")
        except OSError as exc:
            raise ArchiveError("Unable to inspect a mapped archive path.") from exc
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
                or info.st_dev != root_info.st_dev):
            raise ArchiveError("Mapped archive paths must remain on the verified filesystem and contain no symlinks.")
    root_real = os.path.realpath(root)
    current_real = os.path.realpath(current)
    if os.path.commonpath([root_real, current_real]) != root_real:
        raise ArchiveError("Mapped path escapes the verified storage role.")
    return current


def _block_inventory(runner=subprocess.run):
    try:
        result = runner([LSBLK, "--json", "--output", "PATH,UUID,MAJ:MIN,TYPE"], check=True,
                        capture_output=True, text=True, timeout=10)
        payload = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        raise ArchiveError("Unable to verify the backing filesystem identity.") from exc
    found = {}
    def visit(items):
        for item in items:
            if not isinstance(item, dict):
                raise ArchiveError("Block-device inventory is malformed.")
            if item.get("type") == "part":
                uuid, major_minor = item.get("uuid"), item.get("maj:min")
                if isinstance(uuid, str) and isinstance(major_minor, str):
                    found.setdefault(uuid, set()).add(major_minor)
            children = item.get("children") or []
            if not isinstance(children, list):
                raise ArchiveError("Block-device inventory is malformed.")
            visit(children)
    if not isinstance(payload, dict) or not isinstance(payload.get("blockdevices"), list):
        raise ArchiveError("Block-device inventory is malformed.")
    visit(payload["blockdevices"])
    return found


def _verify_role(role, mountinfo, inventory):
    matches = [item for item in parse_mountinfo(mountinfo)
               if item["mountpoint"] == role["service_path"]]
    expected_devices = inventory.get(role["uuid"], set())
    if len(expected_devices) != 1:
        raise ArchiveError("The registered filesystem UUID is missing or ambiguous in block inventory.")
    if len(matches) != 1:
        raise ArchiveError("The expected storage role is not mounted exactly once.")
    record = matches[0]
    if record["major_minor"] not in expected_devices or record["filesystem"] != role["filesystem"]:
        raise ArchiveError("The mounted storage role does not match its registered filesystem UUID and type.")
    return record["major_minor"]


@contextmanager
def _archive_lock(path):
    """Hold a process-wide non-blocking lock for the full archive run."""
    target = Path(path)
    if not target.is_absolute():
        raise ArchiveError("Archive lock path must be absolute.")
    parent = target.parent
    try:
        parent_info = parent.lstat()
        if not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode):
            raise ArchiveError("Archive lock directory is unsafe.")
        fd = os.open(target, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0), 0o600)
    except ArchiveError:
        raise
    except OSError as exc:
        raise ArchiveError("Archive lock is unavailable or unsafe.") from exc
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077):
            raise ArchiveError("Archive lock type, ownership, or permissions are unsafe.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ArchiveError("An archive run is already in progress; this run was skipped.") from exc
        yield
    finally:
        os.close(fd)


def _phone_directories(source):
    """Return immediate real child directories, matching the live archive script."""
    try:
        with os.scandir(source) as entries:
            names = sorted(
                entry.name for entry in entries
                if entry.is_dir(follow_symlinks=False)
            )
    except OSError as exc:
        raise ArchiveError("Unable to discover phone directories in the archive source.") from exc
    return names


def _check_archive_permissions(source, destination):
    """Check access as the effective service identity before starting rsync."""
    try:
        source_access = os.access(source, os.R_OK | os.X_OK, effective_ids=True)
        destination_access = os.access(destination, os.W_OK | os.X_OK, effective_ids=True)
    except (OSError, TypeError, NotImplementedError) as exc:
        raise ArchiveError("Unable to verify archive source and destination permissions.") from exc
    if not source_access:
        raise ArchiveError("The archive service account cannot read or traverse the source directory.")
    if not destination_access:
        raise ArchiveError("The archive service account cannot write to or traverse the archive directory.")


def run_archive(config_path, role_registry_path, *, mountinfo_path="/proc/1/mountinfo",
                command_runner=subprocess.run, monotonic=time.monotonic, lock_path=None):
    """Run all mappings once, refusing concurrent workers; archive paths remain immutable."""
    default_lock = Path(role_registry_path).parent / "archive.lock"
    with _archive_lock(lock_path or default_lock):
        return _run_archive_locked(config_path, role_registry_path, mountinfo_path=mountinfo_path,
                                   command_runner=command_runner, monotonic=monotonic)


def _run_archive_locked(config_path, role_registry_path, *, mountinfo_path,
                        command_runner, monotonic):
    mappings = _read_config(config_path)
    roles = StorageRoleRegistry(role_registry_path).list()
    role_by_id = {item["role_id"]: item for item in roles}
    try:
        mountinfo = Path(mountinfo_path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ArchiveError("Kernel mount information is unavailable.") from exc
    inventory = _block_inventory(command_runner)
    results = []
    mapped_paths = []
    for mapping in mappings:
        if not isinstance(mapping, dict) or set(mapping) != {"role_id", "source", "destination"}:
            raise ArchiveError("Each archive mapping must contain only role_id, source, and destination.")
        role_id = mapping["role_id"]
        role = role_by_id.get(role_id)
        if role is None:
            raise ArchiveError("Archive mapping refers to an unknown logical storage role.")
        _verify_role(role, mountinfo, inventory)
        source_rel = _safe_relative(mapping["source"])
        destination_rel = _safe_relative(mapping["destination"])
        if _paths_overlap(source_rel, destination_rel):
            raise ArchiveError("Archive source and destination must be separate, non-overlapping directories.")
        for mapped_uuid, mapped_path in mapped_paths:
            if mapped_uuid == role["uuid"] and (
                    _paths_overlap(_role_relative_path(role, source_rel), mapped_path)
                    or _paths_overlap(_role_relative_path(role, destination_rel), mapped_path)):
                raise ArchiveError("Archive mappings cannot contain overlapping source or destination trees.")
        mapped_paths.extend((
            (role["uuid"], _role_relative_path(role, source_rel)),
            (role["uuid"], _role_relative_path(role, destination_rel)),
        ))
        root = Path(role["service_path"])
        source = _check_tree_path(root, source_rel)
        destination = _check_tree_path(root, destination_rel, create=True)
        _check_archive_permissions(source, destination)
        started = monotonic()
        phone_folders = _phone_directories(source)
        for phone_name in phone_folders:
            phone_rel = _safe_relative(phone_name)
            phone_source = _check_tree_path(root, source_rel / phone_rel)
            phone_destination = _check_tree_path(root, destination_rel / phone_rel, create=True)
            _check_archive_permissions(phone_source, phone_destination)
            args = [
                RSYNC, "--recursive", "--no-links", "--no-devices", "--no-specials",
                "--times", "--ignore-existing", "--partial-dir=.rbp-nas-partial",
                "--exclude=.stfolder", "--exclude=.stversions", "--exclude=.stignore",
                "--exclude=**/.syncthing.*.tmp", "--exclude=**/~syncthing~*.tmp",
                "--human-readable", "--", str(phone_source) + "/", str(phone_destination) + "/",
            ]
            # Never add --delete, --remove-source-files, --inplace, or a shell.
            try:
                command_runner(args, check=True, capture_output=True, text=True, timeout=900)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ArchiveError("An archive copy failed; the next scheduled run can safely retry.") from exc
        results.append({"role_id": role_id, "status": "completed",
                        "phone_folders": len(phone_folders),
                        "duration_seconds": max(0.0, monotonic() - started)})
    return {"status": "completed", "mappings": results}


def main():
    config = os.environ.get("NAS_ARCHIVE_CONFIG", "/var/lib/rbp-nas/archive.json")
    roles = os.environ.get("NAS_ROLE_REGISTRY_PATH", "/var/lib/rbp-nas/storage-roles.json")
    try:
        result = run_archive(config, roles)
    except ArchiveError as exc:
        print(f"Archive run refused: {exc}")
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def _require_effective_access(path, mode, message):
    try:
        allowed = os.access(path, mode, effective_ids=True)
    except (OSError, TypeError, NotImplementedError) as exc:
        raise ArchiveError("Unable to verify archive service-account permissions.") from exc
    if not allowed:
        raise ArchiveError(message)


def _preflight_destination_parent(root, relative):
    """Find the nearest existing safe destination directory without creating anything."""
    root = Path(root)
    try:
        root_info = root.lstat()
    except OSError as exc:
        raise ArchiveError("The verified storage role path is unavailable.") from exc
    if not stat.S_ISDIR(root_info.st_mode) or stat.S_ISLNK(root_info.st_mode):
        raise ArchiveError("The storage role path is not a real directory.")
    current = root
    for part in relative.parts:
        candidate = current / part
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            break
        except OSError as exc:
            raise ArchiveError("Unable to inspect the archive destination path.") from exc
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
                or info.st_dev != root_info.st_dev):
            raise ArchiveError("Archive destination must remain on the verified filesystem and contain no symlinks.")
        current = candidate
    return current


def preflight_archive_mappings(mappings, role_registry_path, *, mountinfo_path="/proc/1/mountinfo",
                               command_runner=subprocess.run):
    """Read-only mapping and effective-account permission preflight.

    This function never creates destination directories or writes the archive config.
    """
    if not isinstance(mappings, list) or not mappings or len(mappings) > 64:
        raise ArchiveError("Archive preflight requires between 1 and 64 mappings.")
    roles = StorageRoleRegistry(role_registry_path).list()
    role_by_id = {item["role_id"]: item for item in roles}
    try:
        mountinfo = Path(mountinfo_path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ArchiveError("Kernel mount information is unavailable.") from exc
    inventory = _block_inventory(command_runner)
    results = []
    seen_sources, seen_destinations = set(), set()
    mapped_paths = []
    for mapping in mappings:
        if not isinstance(mapping, dict) or set(mapping) != {"role_id", "source", "destination"}:
            raise ArchiveError("Each archive mapping must contain only role_id, source, and destination.")
        role_id = mapping["role_id"]
        role = role_by_id.get(role_id)
        if role is None:
            raise ArchiveError("Archive mapping refers to an unknown logical storage role.")
        source_rel = _safe_relative(mapping["source"])
        destination_rel = _safe_relative(mapping["destination"])
        if _paths_overlap(source_rel, destination_rel):
            raise ArchiveError("Archive source and destination must be separate, non-overlapping directories.")
        source_key, destination_key = (role_id, str(source_rel)), (role_id, str(destination_rel))
        if source_key in seen_sources or destination_key in seen_destinations:
            raise ArchiveError("Archive mappings cannot reuse a source or destination within the same storage role.")
        seen_sources.add(source_key)
        seen_destinations.add(destination_key)
        for mapped_uuid, mapped_path in mapped_paths:
            if mapped_uuid == role["uuid"] and (
                    _paths_overlap(_role_relative_path(role, source_rel), mapped_path)
                    or _paths_overlap(_role_relative_path(role, destination_rel), mapped_path)):
                raise ArchiveError("Archive mappings cannot contain overlapping source or destination trees.")
        mapped_paths.extend((
            (role["uuid"], _role_relative_path(role, source_rel)),
            (role["uuid"], _role_relative_path(role, destination_rel)),
        ))
        _verify_role(role, mountinfo, inventory)
        root = Path(role["service_path"])
        source = _check_tree_path(root, source_rel)
        _require_effective_access(
            source, os.R_OK | os.X_OK,
            "The archive service account cannot read or traverse the source directory.",
        )
        phone_folders = _phone_directories(source)
        for phone_name in phone_folders:
            phone_source = _check_tree_path(root, source_rel / _safe_relative(phone_name))
            _require_effective_access(
                phone_source, os.R_OK | os.X_OK,
                "The archive service account cannot read or traverse a phone source directory.",
            )
        writable_target = _preflight_destination_parent(root, destination_rel)
        _require_effective_access(
            writable_target, os.W_OK | os.X_OK,
            "The archive service account cannot create or write the archive destination.",
        )
        results.append({
            "role_id": role_id,
            "status": "ready",
            "phone_folders": len(phone_folders),
            "source": str(source_rel),
            "destination": str(destination_rel),
            "destination_parent_writable": str(writable_target.relative_to(root)),
        })
    return {"status": "ready", "mappings": results}
