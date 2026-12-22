import json
import subprocess
from unittest.mock import Mock, patch

import pytest

from app.services.drives import DriveDiscoveryError, discover_drives, parse_lsblk


SAMPLE = {"blockdevices": [{
    "name": "sdb", "tran": "usb", "rm": True, "model": "Ultra", "serial": "device-1",
    "children": [
        {"name": "sdb1", "path": "/dev/sdb1", "maj:min": "8:17", "size": 123456, "type": "part", "fstype": "ntfs", "label": "TEST DRIVE", "uuid": "test-uuid", "mountpoints": [None], "ro": False},
        {"name": "sdb2", "path": "/dev/sdb2", "size": 100, "type": "part", "fstype": None, "label": None, "uuid": None, "mountpoints": ["/boot/firmware"], "ro": True},
        {"name": "sdb3", "type": "crypt", "children": []},
    ],
}]}


def test_parse_returns_partition_metadata():
    drives = parse_lsblk(json.dumps(SAMPLE))
    assert len(drives) == 2
    assert drives[0]["uuid"] == "test-uuid"
    assert drives[0]["major_minor"] == "8:17"
    assert drives[0]["status"] == "unmounted"
    assert drives[0]["removable"] is True
    assert drives[0]["model"] == "Ultra"


def test_boot_partition_is_protected():
    drive = parse_lsblk(json.dumps(SAMPLE))[1]
    assert drive["status"] == "protected"
    assert drive["mountpoints"] == ["/boot/firmware"]


def test_root_mount_is_protected():
    payload = {"blockdevices": [{"name": "mmcblk0", "children": [{
        "name": "mmcblk0p2", "path": "/dev/mmcblk0p2", "type": "part",
        "mountpoints": ["/"],
    }]}]}
    drive = parse_lsblk(json.dumps(payload))[0]
    assert drive["status"] == "protected"


def test_managed_usb_mount_is_mounted_not_protected():
    payload = {"blockdevices": [{"name": "sdb", "rm": True, "children": [{
        "name": "sdb1", "path": "/dev/sdb1", "type": "part",
        "mountpoints": ["/mnt/rbp-nas/Ultra"],
    }]}]}
    drive = parse_lsblk(json.dumps(payload))[0]
    assert drive["status"] == "mounted"


def test_existing_homelab_data_drive_is_protected():
    payload = {"blockdevices": [{
        "name": "sda", "children": [{
            "name": "sda1", "path": "/dev/sda1", "type": "part",
            "mountpoints": ["/mnt/homelab-drive"],
        }],
    }]}
    drive = parse_lsblk(json.dumps(payload))[0]
    assert drive["status"] == "protected"
    assert drive["mountpoints"] == ["/mnt/homelab-drive"]


def test_missing_optional_fields_are_safe():
    assert parse_lsblk('{"blockdevices":[{"name":"sdb"}]}') == []


def test_empty_inventory():
    assert parse_lsblk('{"blockdevices": []}') == []


@pytest.mark.parametrize("payload", [
    "not-json",
    "[]",
    '{"blockdevices": null}',
    '{"blockdevices": "invalid"}',
    '{"blockdevices": [{"children": "invalid"}]}',
])
def test_invalid_lsblk_payload_is_rejected(payload):
    with pytest.raises(DriveDiscoveryError):
        parse_lsblk(payload)


@patch("app.services.drives.subprocess.run")
def test_discovery_uses_restricted_host_inventory_helper(mock_run):
    mock_run.return_value = Mock(stdout=json.dumps(SAMPLE))
    assert len(discover_drives()) == 2
    args, kwargs = mock_run.call_args
    assert args[0] == ["sudo", "-n", "/usr/local/libexec/rbp-nas-storage", "inventory"]
    assert kwargs["timeout"] == 10
    assert "MAJ:MIN" in args[0][-1]
    assert "shell" not in kwargs


@pytest.mark.parametrize("failure", [
    OSError("missing storage helper"),
    subprocess.CalledProcessError(1, ["sudo", "-n", "/usr/local/libexec/rbp-nas-storage", "inventory"]),
    subprocess.TimeoutExpired(["sudo", "-n", "/usr/local/libexec/rbp-nas-storage", "inventory"], 10),
])
def test_discovery_wraps_command_errors(failure):
    with patch("app.services.drives.subprocess.run", side_effect=failure):
        with pytest.raises(DriveDiscoveryError):
            discover_drives()
