import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.roles import (
    RoleConflict,
    RoleRegistryError,
    RoleValidationError,
    StorageRoleRegistry,
    validate_dataset_path,
    validate_role_id,
)


def test_create_role_persists_uuid_and_stable_service_path(tmp_path):
    registry = StorageRoleRegistry(tmp_path / "nested" / "roles.json")
    role = registry.create(
        role_id="family-photos", name="Family Photos", uuid="disk-uuid",
        filesystem="ntfs", dataset="Homelab/sync/family-photos",
    )
    assert role["uuid"] == "disk-uuid"
    assert role["dataset"] == "Homelab/sync/family-photos"
    assert role["service_path"] == "/mnt/rbp-nas/roles/family-photos"
    assert registry.list() == [role]
    assert stat.S_IMODE((tmp_path / "nested" / "roles.json").stat().st_mode) == 0o600


def test_empty_dataset_means_volume_root(tmp_path):
    registry = StorageRoleRegistry(tmp_path / "roles.json")
    role = registry.create(role_id="backup", name="Backup", uuid="u1", filesystem="ext4")
    assert role["dataset"] == ""


@pytest.mark.parametrize("value", ["", "Family-Photos", "-bad", "bad-", "two--hyphens", "../escape", "x" * 49])
def test_invalid_role_ids_rejected(value):
    with pytest.raises(RoleValidationError):
        validate_role_id(value)


@pytest.mark.parametrize("value", ["/etc", "../escape", "a/../b", "a//b", r"a\\b", "a/.", "a/..", "a/ bad"])
def test_unsafe_dataset_paths_rejected(value):
    with pytest.raises(RoleValidationError):
        validate_dataset_path(value)


def test_dataset_path_is_normalized_without_traversal():
    assert validate_dataset_path("Photos/Family Albums") == "Photos/Family Albums"
    assert validate_dataset_path(".") == ""


def test_duplicate_role_id_and_name_are_rejected(tmp_path):
    registry = StorageRoleRegistry(tmp_path / "roles.json")
    registry.create(role_id="family-photos", name="Family Photos", uuid="u1", filesystem="ntfs")
    with pytest.raises(RoleConflict):
        registry.create(role_id="family-photos", name="Other", uuid="u2", filesystem="ntfs")
    with pytest.raises(RoleConflict):
        registry.create(role_id="other", name="family photos", uuid="u2", filesystem="ntfs")


def test_multiple_roles_can_reference_same_physical_drive(tmp_path):
    registry = StorageRoleRegistry(tmp_path / "roles.json")
    registry.create(role_id="family-photos", name="Family Photos", uuid="u1", filesystem="ntfs")
    registry.create(role_id="family-backups", name="Family Backups", uuid="u1", filesystem="ntfs")
    assert len(registry.list()) == 2


def test_corrupt_or_unsupported_registry_fails_closed(tmp_path):
    path = tmp_path / "roles.json"
    path.write_text(json.dumps({"schema_version": 99, "roles": []}), encoding="utf-8")
    with pytest.raises(RoleRegistryError):
        StorageRoleRegistry(path).list()


def test_registry_symlink_is_rejected(tmp_path):
    target = tmp_path / "target.json"
    target.write_text('{"schema_version":1,"roles":[]}', encoding="utf-8")
    path = tmp_path / "roles.json"
    path.symlink_to(target)
    with pytest.raises(RoleRegistryError):
        StorageRoleRegistry(path).list()


def test_persisted_path_traversal_fails_closed(tmp_path):
    path = tmp_path / "roles.json"
    path.write_text(json.dumps({"schema_version": 1, "roles": [{
        "role_id": "photos", "name": "Photos", "uuid": "u1",
        "filesystem": "ntfs", "dataset": "../etc", "service_path": "/mnt/rbp-nas/roles/photos",
    }]}), encoding="utf-8")
    with pytest.raises(RoleRegistryError):
        StorageRoleRegistry(path).list()


def test_concurrent_role_creation_cannot_overwrite_another_role(tmp_path):
    registry = StorageRoleRegistry(tmp_path / "roles.json")

    def create(name):
        try:
            registry.create(role_id="shared-role", name=name, uuid="u1", filesystem="ntfs")
            return "created"
        except RoleConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, ["First Role", "Second Role"]))
    assert sorted(results) == ["conflict", "created"]
    assert len(registry.list()) == 1


def test_persisted_role_service_path_must_match_validated_role_id(tmp_path):
    path = tmp_path / "roles.json"
    path.write_text(json.dumps({"schema_version": 1, "roles": [{
        "role_id": "photos", "name": "Photos", "uuid": "u1",
        "filesystem": "ntfs", "dataset": "", "service_path": "/mnt/rbp-nas/roles/../../etc",
    }]}), encoding="utf-8")
    with pytest.raises(RoleRegistryError, match="invalid record"):
        StorageRoleRegistry(path).list()
