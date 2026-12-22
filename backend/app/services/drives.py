import json
import subprocess


class DriveDiscoveryError(RuntimeError):
    """Raised when the operating system cannot provide drive inventory."""


LSBLK_COLUMNS = "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,UUID,MAJ:MIN,MOUNTPOINTS,TRAN,RM,RO,MODEL,SERIAL"

# These locations contain the operating system or data already managed by the NAS.
# They must never be offered as candidates for future mount/unmount actions.
PROTECTED_MOUNTPOINTS = ("/", "/boot", "/efi", "/mnt/homelab-drive")


def _is_protected_mountpoint(mountpoint):
    """Match a protected path and any directory mounted beneath it."""
    for protected in PROTECTED_MOUNTPOINTS:
        if protected == "/":
            if mountpoint == "/":
                return True
            continue
        if mountpoint == protected or mountpoint.startswith(protected + "/"):
            return True
    return False


def parse_lsblk(payload):
    """Convert lsblk JSON into a UI-safe list of partitions; never changes disk state."""
    try:
        data = json.loads(payload)
    except (TypeError, ValueError) as exc:
        raise DriveDiscoveryError("Invalid lsblk response") from exc

    if not isinstance(data, dict) or not isinstance(data.get("blockdevices", []), list):
        raise DriveDiscoveryError("Invalid lsblk response")

    partitions = []
    for disk in data.get("blockdevices", []):
        if not isinstance(disk, dict):
            raise DriveDiscoveryError("Invalid lsblk response")
        children = disk.get("children") or []
        if not isinstance(children, list):
            raise DriveDiscoveryError("Invalid lsblk response")

        for part in children:
            if not isinstance(part, dict):
                raise DriveDiscoveryError("Invalid lsblk response")
            if part.get("type") != "part":
                continue
            raw_mountpoints = part.get("mountpoints") or []
            if not isinstance(raw_mountpoints, list):
                raise DriveDiscoveryError("Invalid lsblk response")
            mountpoints = [point for point in raw_mountpoints if isinstance(point, str) and point]
            protected = any(_is_protected_mountpoint(point) for point in mountpoints)
            partitions.append({
                "name": part.get("name"), "path": part.get("path"),
                "size_bytes": part.get("size"), "filesystem": part.get("fstype"),
                "label": part.get("label"), "uuid": part.get("uuid"), "major_minor": part.get("maj:min"),
                "mountpoints": mountpoints, "transport": disk.get("tran"),
                "removable": bool(disk.get("rm")), "read_only": bool(part.get("ro")),
                "model": disk.get("model"), "serial": disk.get("serial"),
                "status": "protected" if protected else ("mounted" if mountpoints else "unmounted"),
            })
    return partitions


def discover_drives():
    """Read partition inventory with lsblk. No mount or configuration writes."""
    command = ["sudo", "-n", "/usr/local/libexec/rbp-nas-storage", "inventory"]
    try:
        result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)
    except (subprocess.SubprocessError, OSError) as exc:
        raise DriveDiscoveryError("Unable to read block-device inventory") from exc
    return parse_lsblk(result.stdout)
