import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest


HELPER_PATH = Path(__file__).resolve().parents[1] / "helpers" / "rbp-nas-storage"
SPEC = importlib.util.spec_from_loader("rbp_nas_storage_helper_roles", SourceFileLoader("rbp_nas_storage_helper_roles", str(HELPER_PATH)))
helper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(helper)


@pytest.mark.parametrize("role_id", ["", "../photos", "Family", "a--b", "a/" + "b" * 50])
def test_role_mount_rejects_unsafe_role_ids(role_id):
    with pytest.raises(helper.Refusal):
        helper.role_args(role_id, "EA7E8D247E8CEB21", "ntfs", "")


@pytest.mark.parametrize("dataset", ["/etc", "../etc", "photos/../../etc", "photos//raw", "photos\\raw", "photos/unsafe."])
def test_role_mount_rejects_unsafe_dataset_paths(dataset):
    with pytest.raises(helper.Refusal):
        helper.role_args("family-photos", "EA7E8D247E8CEB21", "ntfs", dataset)


def test_role_mount_accepts_root_and_nested_relative_datasets():
    assert helper.role_args("family-photos", "EA7E8D247E8CEB21", "ntfs", "") == []
    assert helper.role_args("family-photos", "EA7E8D247E8CEB21", "ntfs", "Family Photos/Originals") == [
        "Family Photos", "Originals"
    ]


def test_role_mount_rejects_invalid_filesystem_and_uuid():
    with pytest.raises(helper.Refusal):
        helper.role_args("family-photos", "not-a-uuid", "ntfs", "")
    with pytest.raises(helper.Refusal):
        helper.role_args("family-photos", "EA7E8D247E8CEB21", "btrfs", "")


def test_role_mount_refuses_symlinked_role_parent(tmp_path, monkeypatch):
    mount_root = tmp_path / "rbp-nas"
    mount_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    role_root = mount_root / "roles"
    role_root.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(helper, "ROOT_UID", __import__("os").getuid())
    monkeypatch.setattr(helper, "MOUNT_ROOT", mount_root)
    monkeypatch.setattr(helper, "ROLE_ROOT", role_root)
    with pytest.raises(helper.Refusal, match="symlink"):
        helper.role_target("family-photos")


def test_role_mount_binds_only_after_backing_verification_and_is_idempotent(tmp_path, monkeypatch, capsys):
    target = tmp_path / "family-photos"
    target.mkdir()
    mounted = {"value": False}
    monkeypatch.setattr(helper, "role_target", lambda role_id: target)
    monkeypatch.setattr(helper, "role_backing", lambda uuid, filesystem, parts: (Path("/backing/Photos"), "8:17", "/dev/sdb1"))

    def host_run(command):
        if command[0] == "findmnt" and "MAJ:MIN,SOURCE" in command:
            return type("Result", (), {"stdout": "8:17 /dev/sdb1\n"})()
        if command[0] == "findmnt":
            return type("Result", (), {"stdout": str(target) + "\n" if mounted["value"] else ""})()
        if command[0] == "mount":
            assert command == ["mount", "--bind", "/backing/Photos", str(target)]
            mounted["value"] = True
            return type("Result", (), {"stdout": ""})()
        raise AssertionError(command)

    monkeypatch.setattr(helper, "host_run", host_run)
    helper.role_mount("family-photos", "EA7E8D247E8CEB21", "ntfs", "Photos")
    assert mounted["value"] is True
    assert capsys.readouterr().out.strip() == "mounted"

    helper.role_mount("family-photos", "EA7E8D247E8CEB21", "ntfs", "Photos")
    assert capsys.readouterr().out.strip() == "already-mounted"


def test_role_unmount_uses_normal_umount_and_preserves_mode_zero_target(tmp_path, monkeypatch, capsys):
    target = tmp_path / "family-photos"
    target.mkdir()
    target.chmod(0)
    mounted = {"value": True}
    monkeypatch.setattr(helper, "ROOT_UID", __import__("os").getuid())
    monkeypatch.setattr(helper, "role_target", lambda role_id: target)

    def host_run(command):
        if command[0] == "findmnt":
            if "--mountpoint" in command and "TARGET,MAJ:MIN" in command:
                return type("Result", (), {"stdout": f"{target} 8:17\n" if mounted["value"] else ""})()
            if "--mountpoint" in command:
                return type("Result", (), {"stdout": str(target) + "\n" if mounted["value"] else ""})()
        if command[0] == "umount":
            assert command == ["umount", "--", str(target)]
            mounted["value"] = False
            return type("Result", (), {"stdout": ""})()
        raise AssertionError(command)

    monkeypatch.setattr(helper, "host_run", host_run)
    helper.role_unmount("family-photos", "EA7E8D247E8CEB21", "ntfs", "Photos")
    assert mounted["value"] is False
    assert target.stat().st_mode & 0o777 == 0
    assert capsys.readouterr().out.strip() == "unmounted"


def test_role_unmount_refuses_non_exact_mountpoint(tmp_path, monkeypatch):
    target = tmp_path / "family-photos"
    target.mkdir()
    target.chmod(0)
    monkeypatch.setattr(helper, "role_target", lambda role_id: target)
    calls = []

    def host_run(command):
        calls.append(command)
        return type("Result", (), {"stdout": "/mnt/rbp-nas 8:17\n"})()

    monkeypatch.setattr(helper, "host_run", host_run)
    with pytest.raises(helper.Refusal, match="exact block-backed mountpoint"):
        helper.role_unmount("family-photos", "EA7E8D247E8CEB21", "ntfs", "Photos")
    assert not any(command[0] == "umount" for command in calls)


def test_role_unmount_does_not_require_backing_device_to_be_present(tmp_path, monkeypatch):
    target = tmp_path / "family-photos"
    target.mkdir()
    target.chmod(0)
    mounted = {"value": True}
    monkeypatch.setattr(helper, "ROOT_UID", __import__("os").getuid())
    monkeypatch.setattr(helper, "role_target", lambda role_id: target)

    def host_run(command):
        if command[0] == "findmnt" and "TARGET,MAJ:MIN" in command:
            return type("Result", (), {"stdout": f"{target} 8:17\n" if mounted["value"] else ""})()
        if command[0] == "findmnt":
            return type("Result", (), {"stdout": str(target) + "\n" if mounted["value"] else ""})()
        if command[0] == "umount":
            mounted["value"] = False
            return type("Result", (), {"stdout": ""})()
        raise AssertionError(command)

    monkeypatch.setattr(helper, "host_run", host_run)
    helper.role_unmount("family-photos", "EA7E8D247E8CEB21", "ntfs", "Photos")
    assert mounted["value"] is False
