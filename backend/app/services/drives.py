import json
import subprocess


class DriveDiscoveryError(RuntimeError):
    """Raised when the operating system cannot provide drive inventory."""


LSBLK_COLUMNS = "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,UUID,MOUNTPOINTS,TRAN,RM,RO,MODEL,SERIAL"


def parse_lsblk(payload):
    """Convert lsblk JSON into a UI-safe list of partitions; never changes disk state."""
    try:
        devices = json.loads(payload).get("blockdevices", [])
    except (TypeError, ValueError, AttributeError) as exc:
        raise DriveDiscoveryError("Invalid lsblk response") from exc

    partitions = []
    for disk in devices:
        for part in disk.get("children") or []:
            if part.get("type") != "part":
                continue
            mountpoints = [point for point in (part.get("mountpoints") or []) if point]
            protected = any(point == "/" or point.startswith(("/boot", "/efi")) for point in mountpoints)
            partitions.append({
                "name": part.get("name"), "path": part.get("path"),
                "size_bytes": part.get("size"), "filesystem": part.get("fstype"),
                "label": part.get("label"), "uuid": part.get("uuid"),
                "mountpoints": mountpoints, "transport": disk.get("tran"),
                "removable": bool(disk.get("rm")), "read_only": bool(part.get("ro")),
                "model": disk.get("model"), "serial": disk.get("serial"),
                "status": "protected" if protected else ("mounted" if mountpoints else "unmounted"),
            })
    return partitions


def discover_drives():
    """Read partition inventory with lsblk. No mount or configuration writes."""
    command = ["lsblk", "--json", "--bytes", "--output", LSBLK_COLUMNS]
    try:
        result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=5)
    except (subprocess.SubprocessError, OSError) as exc:
        raise DriveDiscoveryError("Unable to read block-device inventory") from exc
    return parse_lsblk(result.stdout)
