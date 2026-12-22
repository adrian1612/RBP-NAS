import os
import stat

import pytest

from app.services.roles import (
    RoleRegistryError,
    parse_mountinfo,
    verify_role_backing,
)


def mountinfo(mountpoint, major_minor="8:17", filesystem="ntfs"):
    # Minimal valid /proc/self/mountinfo record. Paths use kernel octal escapes.
    escaped = mountpoint.replace(" ", r"\\040")
    return f"42 25 {major_minor} / {escaped} rw,relatime - {filesystem} /dev/sdb1 rw\n"


def role(mountpoint, dataset="Photos"):
    return {
        "role_id": "family-photos", "uuid": "disk-uuid",
        "filesystem": "ntfs", "dataset": dataset,
        "service_path": "/mnt/rbp-nas/roles/family-photos",
    }


def drive(mountpoint, major_minor="8:17"):
    return {
        "uuid": "disk-uuid", "filesystem": "ntfs", "removable": True,
        "read_only": False, "major_minor": major_minor,
        "mountpoints": [mountpoint],
    }


def test_mountinfo_decodes_escaped_mountpoint():
    records = parse_mountinfo(mountinfo("/mnt/family photos"))
    assert records[0]["mountpoint"] == "/mnt/family photos"
    assert records[0]["major_minor"] == "8:17"


@pytest.mark.parametrize("content", [None, "invalid", "42 25 bad / /mnt rw - ext4 /dev/sda1 rw"])
def test_malformed_mountinfo_fails_closed(content):
    with pytest.raises(RoleRegistryError):
        parse_mountinfo(content)


def test_backing_verification_requires_matching_kernel_device_and_dataset(tmp_path):
    root = tmp_path / "mounted"
    dataset = root / "Photos"
    dataset.mkdir(parents=True)
    result = verify_role_backing(
        role(str(root)), drive(str(root)), mountinfo(str(root)),
    )
    assert result["verified"] is True
    assert result["status"] == "backing-verified"
    assert result["dataset_path"] == str(dataset)
    assert result["service_path_ready"] is False


def test_mountpoint_directory_without_mountinfo_is_not_a_verified_drive(tmp_path):
    root = tmp_path / "empty-mountpoint"
    root.mkdir()
    result = verify_role_backing(role(str(root)), drive(str(root)), "")
    assert result["verified"] is False
    assert result["status"] == "unmounted"


def test_same_mountpoint_with_wrong_major_minor_is_not_verified(tmp_path):
    root = tmp_path / "mounted"
    (root / "Photos").mkdir(parents=True)
    result = verify_role_backing(
        role(str(root)), drive(str(root), "8:17"),
        mountinfo(str(root), major_minor="8:1"),
    )
    assert result["verified"] is False
    assert result["status"] == "unmounted"


def test_dataset_must_exist_as_directory(tmp_path):
    root = tmp_path / "mounted"
    root.mkdir()
    result = verify_role_backing(role(str(root), "Missing"), drive(str(root)), mountinfo(str(root)))
    assert result["verified"] is False
    assert result["status"] == "dataset-missing"


def test_dataset_symlink_cannot_escape_backing_mount(tmp_path):
    root = tmp_path / "mounted"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "Photos").symlink_to(outside, target_is_directory=True)
    result = verify_role_backing(role(str(root)), drive(str(root)), mountinfo(str(root)))
    assert result["verified"] is False
    assert result["status"] == "unsafe-dataset"


def test_wrong_uuid_filesystem_or_readonly_drive_is_refused(tmp_path):
    root = tmp_path / "mounted"
    (root / "Photos").mkdir(parents=True)
    info = mountinfo(str(root))
    assert verify_role_backing(role(str(root)), {**drive(str(root)), "uuid": "other"}, info)["status"] == "missing"
    assert verify_role_backing(role(str(root)), {**drive(str(root)), "filesystem": "ext4"}, info)["status"] == "identity-mismatch"
    assert verify_role_backing(role(str(root)), {**drive(str(root)), "read_only": True}, info)["status"] == "unsafe"


def test_multiple_mount_records_for_same_device_and_discovered_path_are_ambiguous(tmp_path):
    root = tmp_path / "mounted"
    (root / "Photos").mkdir(parents=True)
    content = mountinfo(str(root)) + mountinfo(str(root), major_minor="8:17")
    result = verify_role_backing(role(str(root)), drive(str(root)), content)
    assert result["verified"] is False
    assert result["status"] == "ambiguous"
