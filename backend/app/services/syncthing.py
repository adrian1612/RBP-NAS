"""Read-only Syncthing configuration discovery.

This module never changes Syncthing configuration or controls its process. It
only inventories folder identity/path metadata and proposes exact logical-role
matches for a later, owner-approved adapter workflow.
"""
import os
import stat
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath


class SyncthingConfigError(RuntimeError):
    """Syncthing configuration is unavailable, unsafe, or malformed."""


MAX_CONFIG_BYTES = 4 * 1024 * 1024


def _normalized_absolute_path(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        return None
    if not value.startswith("/") or value.startswith("//") or "//" in value:
        return None
    path = PurePosixPath(value)
    if any(part in {".", ".."} for part in value.split("/")):
        return None
    normalized = str(path)
    return normalized.rstrip("/") or "/"


def _role_match(folder_path, roles):
    candidate = _normalized_absolute_path(folder_path)
    if candidate is None:
        return None
    matches = []
    for role in roles:
        role_path = _normalized_absolute_path(role.get("service_path"))
        if role_path is None or role_path == "/":
            continue
        if candidate == role_path:
            matches.append((role, ""))
        elif candidate.startswith(role_path.rstrip("/") + "/"):
            relative = candidate[len(role_path.rstrip("/")) + 1:]
            matches.append((role, relative))
    if len(matches) != 1:
        return None
    role, relative = matches[0]
    return {"role_id": role["role_id"], "dataset_subpath": relative}


def inspect_syncthing_config(path, roles):
    """Read a configured XML file without exposing secrets or changing it."""
    config_path = Path(path)
    if not config_path.is_absolute():
        raise SyncthingConfigError("Syncthing configuration path must be absolute.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(config_path, flags)
    except OSError as exc:
        raise SyncthingConfigError("Syncthing configuration file is unavailable or unsafe.") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise SyncthingConfigError("Syncthing configuration must be a regular file.")
        if info.st_uid != os.geteuid():
            raise SyncthingConfigError("Syncthing configuration must be owned by the RBP-NAS service account.")
        if info.st_size > MAX_CONFIG_BYTES:
            raise SyncthingConfigError("Syncthing configuration exceeds the safe inspection size.")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(MAX_CONFIG_BYTES + 1)
        if len(raw) > MAX_CONFIG_BYTES:
            raise SyncthingConfigError("Syncthing configuration exceeds the safe inspection size.")
        if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
            raise SyncthingConfigError("Syncthing configuration must not contain document type or entity declarations.")
        root = ET.fromstring(raw)
    except SyncthingConfigError:
        raise
    except (OSError, ET.ParseError, ValueError) as exc:
        raise SyncthingConfigError("Syncthing configuration is unreadable or malformed.") from exc
    finally:
        os.close(fd)

    if root.tag != "configuration":
        raise SyncthingConfigError("Syncthing configuration has an unexpected root element.")

    folders = []
    seen_ids = set()
    for node in root.findall("folder"):
        folder_id = node.get("id")
        folder_path = node.get("path")
        if not isinstance(folder_id, str) or not folder_id or len(folder_id) > 128 or any(
            ord(char) < 33 or ord(char) > 126 or char in "/\\"
            for char in folder_id
        ):
            raise SyncthingConfigError("Syncthing configuration contains an invalid folder ID.")
        if folder_id in seen_ids:
            raise SyncthingConfigError("Syncthing configuration contains duplicate folder IDs.")
        seen_ids.add(folder_id)
        if not isinstance(folder_path, str) or not folder_path:
            raise SyncthingConfigError("Syncthing configuration contains a folder without a path.")
        paused_text = (node.findtext("paused") or "false").strip().lower()
        if paused_text not in {"true", "false"}:
            raise SyncthingConfigError("Syncthing folder pause state is invalid.")
        mapping = _role_match(folder_path, roles)
        folders.append({
            "folder_id": folder_id,
            "label": node.get("label") or folder_id,
            "path": folder_path,
            "folder_type": node.get("type") or "sendreceive",
            "paused": paused_text == "true",
            "role_mapping_candidate": mapping,
            "dependency_registered": False,
            "lifecycle_control": "not-implemented",
        })
    return {
        "status": "read-only-discovery",
        "folders": folders,
        "service_control_enabled": False,
        "configuration_mutated": False,
    }
