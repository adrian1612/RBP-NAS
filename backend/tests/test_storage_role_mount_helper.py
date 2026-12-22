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
