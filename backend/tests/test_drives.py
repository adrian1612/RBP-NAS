import json
from unittest.mock import Mock, patch
import pytest
from app.services.drives import DriveDiscoveryError, discover_drives, parse_lsblk

SAMPLE = {"blockdevices": [{
    "name": "sdb", "tran": "usb", "rm": True, "model": "Ultra", "serial": "device-1",
    "children": [
        {"name": "sdb1", "path": "/dev/sdb1", "size": 123456, "type": "part", "fstype": "ntfs", "label": "TEST DRIVE", "uuid": "test-uuid", "mountpoints": [None], "ro": False},
        {"name": "sdb2", "path": "/dev/sdb2", "size": 100, "type": "part", "fstype": None, "label": None, "uuid": None, "mountpoints": ["/boot/firmware"], "ro": True},
        {"name": "sdb3", "type": "crypt", "children": []},
    ],
}]}


def test_parse_returns_partition_metadata():
    drives = parse_lsblk(json.dumps(SAMPLE))
    assert len(drives) == 2
    assert drives[0]["uuid"] == "test-uuid"
    assert drives[0]["status"] == "unmounted"
    assert drives[0]["removable"] is True
    assert drives[0]["model"] == "Ultra"


def test_boot_partition_is_protected():
    drive = parse_lsblk(json.dumps(SAMPLE))[1]
    assert drive["status"] == "protected"
    assert drive["mountpoints"] == ["/boot/firmware"]


def test_empty_inventory():
    assert parse_lsblk('{"blockdevices": []}') == []


def test_invalid_json_is_rejected():
    with pytest.raises(DriveDiscoveryError):
        parse_lsblk("not-json")


@patch("app.services.drives.subprocess.run")
def test_discovery_uses_read_only_lsblk(mock_run):
    mock_run.return_value = Mock(stdout=json.dumps(SAMPLE))
    assert len(discover_drives()) == 2
    args, kwargs = mock_run.call_args
    assert args[0][0] == "lsblk"
    assert "--json" in args[0]
    assert kwargs["timeout"] == 5
    assert "shell" not in kwargs


@patch("app.services.drives.subprocess.run", side_effect=OSError("missing lsblk"))
def test_discovery_wraps_os_errors(_mock_run):
    with pytest.raises(DriveDiscoveryError):
        discover_drives()
