import json
import os
from pathlib import Path

import pytest

from app.services.archive_config import ArchiveConfigStore, ArchiveConfigStoreError, validate_mappings


ROLE = {"role_id": "family-photos"}
MAPPINGS = [{"role_id": "family-photos", "source": "Homelab/sync/family-photos",
             "destination": "Homelab/archive/family-photos"}]


def test_mapping_validation_accepts_only_known_roles_and_safe_relative_paths():
    assert validate_mappings(MAPPINGS, [ROLE]) == MAPPINGS
    with pytest.raises(ArchiveConfigStoreError, match="existing logical storage role"):
        validate_mappings([{**MAPPINGS[0], "role_id": "unknown"}], [ROLE])
    with pytest.raises(ArchiveConfigStoreError, match="non-overlapping"):
        validate_mappings([{"role_id": "family-photos", "source": "photos",
                            "destination": "photos/archive"}], [ROLE])
    with pytest.raises(ArchiveConfigStoreError, match="unsafe path"):
        validate_mappings([{**MAPPINGS[0], "source": "../outside"}], [ROLE])


def test_mapping_validation_rejects_duplicate_source_or_destination():
    with pytest.raises(ArchiveConfigStoreError, match="cannot reuse"):
        validate_mappings(MAPPINGS * 2, [ROLE])


def test_archive_config_store_writes_private_atomic_file_and_reads_it(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o750)
    state.chmod(0o750)
    store = ArchiveConfigStore(state / "archive.json")
    assert store.read() == []
    assert store.write(MAPPINGS) == {"status": "saved", "mapping_count": 1}
    config = state / "archive.json"
    assert json.loads(config.read_text(encoding="utf-8")) == {
        "schema_version": 1, "mappings": MAPPINGS,
    }
    assert config.stat().st_mode & 0o777 == 0o600
    assert store.read() == MAPPINGS


def test_archive_config_store_refuses_symlink_config(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o750)
    target = state / "outside"
    target.write_text("{}")
    link = state / "archive.json"
    link.symlink_to(target)
    store = ArchiveConfigStore(link)
    with pytest.raises(ArchiveConfigStoreError, match="unavailable or unsafe"):
        store.read()
    with pytest.raises(ArchiveConfigStoreError, match="private service-owned"):
        store.write(MAPPINGS)
    assert target.read_text() == "{}"


def test_archive_config_store_rejects_unsafe_parent_permissions(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o750)
    state.chmod(0o770)
    with pytest.raises(ArchiveConfigStoreError, match="directory ownership or permissions"):
        ArchiveConfigStore(state / "archive.json").write(MAPPINGS)


def test_archive_config_store_refuses_non_private_existing_file(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o750)
    config = state / "archive.json"
    config.write_text(json.dumps({"schema_version": 1, "mappings": MAPPINGS}))
    config.chmod(0o640)
    store = ArchiveConfigStore(config)
    with pytest.raises(ArchiveConfigStoreError, match="ownership, permissions"):
        store.read()
    with pytest.raises(ArchiveConfigStoreError, match="private service-owned"):
        store.write(MAPPINGS)


def test_mapping_validation_rejects_cross_mapping_tree_overlap():
    overlapping = [
        MAPPINGS[0],
        {"role_id": "family-photos", "source": "Homelab/archive",
         "destination": "Homelab/backup"},
    ]
    with pytest.raises(ArchiveConfigStoreError, match="overlapping source or destination"):
        validate_mappings(overlapping, [ROLE])


def test_mapping_validation_rejects_overlap_between_roles_on_same_backing_uuid():
    roles = [
        {"role_id": "photos-root", "uuid": "SAME-UUID", "dataset": "Homelab"},
        {"role_id": "photos-archive", "uuid": "SAME-UUID", "dataset": "Homelab/archive"},
    ]
    mappings = [
        {"role_id": "photos-root", "source": "sync", "destination": "archive"},
        {"role_id": "photos-archive", "source": "phone-copies", "destination": "backup"},
    ]
    with pytest.raises(ArchiveConfigStoreError, match="overlapping source or destination"):
        validate_mappings(mappings, roles)


def test_archive_config_store_preserves_previous_mapping_before_replacement(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o750)
    store = ArchiveConfigStore(state / "archive.json")
    store.write(MAPPINGS)
    updated = [{"role_id": "family-photos", "source": "Homelab/sync/other",
                "destination": "Homelab/archive/other"}]
    store.write(updated)
    previous = state / "archive.json.previous"
    assert json.loads(previous.read_text(encoding="utf-8")) == {
        "schema_version": 1, "mappings": MAPPINGS,
    }
    assert previous.stat().st_mode & 0o777 == 0o600
    assert store.read() == updated


def test_archive_config_store_refuses_unsafe_previous_backup(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o750)
    store = ArchiveConfigStore(state / "archive.json")
    store.write(MAPPINGS)
    target = state / "outside"
    target.write_text("keep")
    (state / "archive.json.previous").symlink_to(target)
    updated = [{"role_id": "family-photos", "source": "Homelab/sync/other",
                "destination": "Homelab/archive/other"}]
    with pytest.raises(ArchiveConfigStoreError, match="backup is not a private"):
        store.write(updated)
    assert store.read() == MAPPINGS
    assert target.read_text() == "keep"
