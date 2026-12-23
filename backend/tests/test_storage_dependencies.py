import json
import stat

import pytest

from app.services.dependencies import DependencyRegistryError, ServiceDependencyRegistry


def test_dependency_registry_persists_and_filters_active_records(tmp_path):
    registry = ServiceDependencyRegistry(tmp_path / "state" / "dependencies.json")
    active = registry.put(
        dependency_id="syncthing:family-photos", role_id="family-photos",
        service="syncthing", target_id="folder-family-photos",
    )
    registry.put(
        dependency_id="samba:family-photos", role_id="family-photos",
        service="samba", target_id="FamilyPhotos", state="inactive",
    )
    assert registry.list() == [active, registry.list()[1]]
    assert registry.list(role_id="family-photos", active_only=True) == [active]
    assert stat.S_IMODE((tmp_path / "state" / "dependencies.json").stat().st_mode) == 0o600


@pytest.mark.parametrize("record", [
    {"dependency_id": "../x", "role_id": "photos", "service": "samba", "target_id": "share", "state": "active"},
    {"dependency_id": "s1", "role_id": "../etc", "service": "samba", "target_id": "share", "state": "active"},
    {"dependency_id": "s1", "role_id": "photos", "service": "shell", "target_id": "share", "state": "active"},
    {"dependency_id": "s1", "role_id": "photos", "service": "samba", "target_id": "../share", "state": "active"},
    {"dependency_id": "s1", "role_id": "photos", "service": "samba", "target_id": "share", "state": "unknown"},
])
def test_invalid_persisted_dependency_fails_closed(tmp_path, record):
    path = tmp_path / "dependencies.json"
    path.write_text(json.dumps({"schema_version": 1, "dependencies": [record]}), encoding="utf-8")
    with pytest.raises(DependencyRegistryError):
        ServiceDependencyRegistry(path).list()


def test_corrupt_dependency_registry_fails_closed(tmp_path):
    path = tmp_path / "dependencies.json"
    path.write_text('{"schema_version":99,"dependencies":[]}', encoding="utf-8")
    with pytest.raises(DependencyRegistryError):
        ServiceDependencyRegistry(path).list()


def test_dependency_registry_rejects_symlink(tmp_path):
    target = tmp_path / "target.json"
    target.write_text('{"schema_version":1,"dependencies":[]}', encoding="utf-8")
    path = tmp_path / "dependencies.json"
    path.symlink_to(target)
    with pytest.raises(DependencyRegistryError):
        ServiceDependencyRegistry(path).list()


def test_dependency_update_and_remove_are_idempotent(tmp_path):
    registry = ServiceDependencyRegistry(tmp_path / "dependencies.json")
    registry.put(dependency_id="samba:photos", role_id="photos", service="samba", target_id="Photos")
    updated = registry.put(
        dependency_id="samba:photos", role_id="photos", service="samba",
        target_id="Photos", state="inactive",
    )
    assert registry.list() == [updated]
    assert registry.remove("samba:photos") is True
    assert registry.remove("samba:photos") is False
    assert registry.list() == []
