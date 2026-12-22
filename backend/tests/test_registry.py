import pytest
from app.services.registry import DriveRegistry, RegistrationConflict, RegistrationValidationError, validate_friendly_name

def test_register_persists_metadata_only(tmp_path):
    registry = DriveRegistry(tmp_path / "nested" / "registry.json")
    record = registry.register({"uuid": "u1", "filesystem": "ntfs", "label": "USB"}, "Family Backup")
    assert record["name"] == "Family Backup"
    assert registry.list() == [record]

def test_duplicate_uuid_rejected(tmp_path):
    registry = DriveRegistry(tmp_path / "registry.json")
    registry.register({"uuid": "u1"}, "First")
    with pytest.raises(RegistrationConflict):
        registry.register({"uuid": "u1"}, "Second")

def test_duplicate_name_case_insensitive(tmp_path):
    registry = DriveRegistry(tmp_path / "registry.json")
    registry.register({"uuid": "u1"}, "Family Photos")
    with pytest.raises(RegistrationConflict):
        registry.register({"uuid": "u2"}, "family photos")

@pytest.mark.parametrize("name", ["", "../escape", "a/b", "bad$name", "x" * 33, "trailing."])
def test_unsafe_names_rejected(name):
    with pytest.raises(RegistrationValidationError):
        validate_friendly_name(name)

def test_valid_name_trimmed():
    assert validate_friendly_name("  USB Backup  ") == "USB Backup"

def test_missing_registry_is_empty(tmp_path):
    assert DriveRegistry(tmp_path / "missing.json").list() == []
