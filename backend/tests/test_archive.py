import json
import os
import subprocess
import stat
from types import SimpleNamespace

import pytest

from app.services import archive


ROLE = {
    "role_id": "family-photos",
    "uuid": "TEST-UUID",
    "filesystem": "ext4",
}


class FakeRoles:
    def __init__(self, path):
        pass

    def list(self):
        return [{**ROLE, "service_path": str(TEST_ROOT)}]


def _config(path, mappings):
    path.write_text(json.dumps({"schema_version": 1, "mappings": mappings}), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


@pytest.fixture
def setup_archive(tmp_path, monkeypatch):
    global TEST_ROOT
    TEST_ROOT = tmp_path / "role"
    (TEST_ROOT / "sync" / "familyphoto" / "phone-a").mkdir(parents=True)
    monkeypatch.setattr(archive, "StorageRoleRegistry", FakeRoles)
    config = _config(tmp_path / "archive.json", [{
        "role_id": "family-photos",
        "source": "sync/familyphoto",
        "destination": "archive/familyphoto",
    }])
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(f"42 1 8:1 / {TEST_ROOT} rw - ext4 /dev/test rw\n", encoding="utf-8")
    return config, mountinfo, tmp_path / "roles.json"


def _runner(calls, *, uuid="TEST-UUID", major_minor="8:1", rsync_error=None):
    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[0] == archive.LSBLK:
            return SimpleNamespace(stdout=json.dumps({"blockdevices": [{
                "type": "disk", "children": [{
                    "type": "part", "uuid": uuid, "maj:min": major_minor,
                }],
            }]}))
        if rsync_error:
            raise rsync_error
        return SimpleNamespace(stdout="", stderr="")
    return run


def test_archive_uses_first_copy_semantics_and_never_deletes_or_overwrites(setup_archive):
    config, mountinfo, roles = setup_archive
    calls = []
    result = archive.run_archive(config, roles, mountinfo_path=mountinfo,
                                 command_runner=_runner(calls))
    args = calls[1][0]
    assert result["status"] == "completed"
    assert result["mappings"][0]["role_id"] == "family-photos"
    assert "--ignore-existing" in args
    assert "--no-links" in args
    assert "--exclude=**/~syncthing~*.tmp" in args
    assert "--exclude=.stversions" in args
    assert "--exclude=.stignore" in args
    assert "--no-devices" in args
    assert "--no-specials" in args
    assert args[-2].endswith("/phone-a/")
    assert result["mappings"][0]["phone_folders"] == 1
    assert "--partial-dir=.rbp-nas-partial" in args
    assert not any(arg in {"--delete", "--delete-excluded", "--remove-source-files", "--inplace"} for arg in args)
    assert (setup_archive[0].parent / "role" / "archive" / "familyphoto").is_dir()


def test_archive_refuses_wrong_or_missing_backing_uuid_before_rsync(setup_archive):
    config, mountinfo, roles = setup_archive
    calls = []
    with pytest.raises(archive.ArchiveError, match="registered filesystem UUID"):
        archive.run_archive(config, roles, mountinfo_path=mountinfo,
                            command_runner=_runner(calls, uuid="OTHER-UUID"))
    assert len(calls) == 1


def test_archive_refuses_missing_role_mount(setup_archive):
    config, mountinfo, roles = setup_archive
    mountinfo.write_text("", encoding="utf-8")
    calls = []
    with pytest.raises(archive.ArchiveError, match="not mounted exactly once"):
        archive.run_archive(config, roles, mountinfo_path=mountinfo,
                            command_runner=_runner(calls))
    assert len(calls) == 1


def test_archive_refuses_overlapping_source_and_destination(setup_archive):
    config, mountinfo, roles = setup_archive
    _config(config, [{"role_id": "family-photos", "source": "sync",
                      "destination": "sync/archive"}])
    calls = []
    with pytest.raises(archive.ArchiveError, match="separate, non-overlapping"):
        archive.run_archive(config, roles, mountinfo_path=mountinfo,
                            command_runner=_runner(calls))
    assert len(calls) == 1


def test_archive_refuses_symlinked_destination(setup_archive):
    config, mountinfo, roles = setup_archive
    outside = config.parent / "outside"
    outside.mkdir()
    (TEST_ROOT / "archive").symlink_to(outside, target_is_directory=True)
    calls = []
    with pytest.raises(archive.ArchiveError, match="symlinks"):
        archive.run_archive(config, roles, mountinfo_path=mountinfo,
                            command_runner=_runner(calls))
    assert len(calls) == 1


def test_archive_configuration_must_be_private_and_owned(setup_archive, monkeypatch):
    config, mountinfo, roles = setup_archive
    os.chmod(config, 0o644)
    with pytest.raises(archive.ArchiveError, match="permissions"):
        archive.run_archive(config, roles, mountinfo_path=mountinfo,
                            command_runner=_runner([]))


def test_interrupted_rsync_is_a_safe_retryable_failure(setup_archive):
    config, mountinfo, roles = setup_archive
    calls = []
    with pytest.raises(archive.ArchiveError, match="safely retry"):
        archive.run_archive(config, roles, mountinfo_path=mountinfo,
                            command_runner=_runner(calls, rsync_error=subprocess.TimeoutExpired("rsync", 900)))
    assert len(calls) == 2
    assert (TEST_ROOT / "archive" / "familyphoto").is_dir()


def test_mapping_rejects_path_traversal(setup_archive):
    config, mountinfo, roles = setup_archive
    _config(config, [{"role_id": "family-photos", "source": "../outside",
                      "destination": "archive/familyphoto"}])
    with pytest.raises(archive.ArchiveError, match="unsafe path"):
        archive.run_archive(config, roles, mountinfo_path=mountinfo,
                            command_runner=_runner([]))


def test_archive_lock_prevents_overlapping_runs(tmp_path):
    lock = tmp_path / "archive.lock"
    with archive._archive_lock(lock):
        with pytest.raises(archive.ArchiveError, match="already in progress"):
            with archive._archive_lock(lock):
                pass


def test_archive_lock_refuses_symlink(tmp_path):
    lock_target = tmp_path / "real.lock"
    lock_target.write_text("", encoding="utf-8")
    lock = tmp_path / "archive.lock"
    lock.symlink_to(lock_target)
    with pytest.raises(archive.ArchiveError, match="unavailable or unsafe"):
        with archive._archive_lock(lock):
            pass



def test_archive_discovers_only_immediate_real_phone_directories(setup_archive):
    config, mountinfo, roles = setup_archive
    (TEST_ROOT / "sync" / "familyphoto" / "phone-b").mkdir()
    (TEST_ROOT / "sync" / "familyphoto" / "loose-root-file.jpg").write_text("ignored")
    outside = config.parent / "outside-phone"
    outside.mkdir()
    (TEST_ROOT / "sync" / "familyphoto" / "linked-phone").symlink_to(outside, target_is_directory=True)
    calls = []
    result = archive.run_archive(config, roles, mountinfo_path=mountinfo, command_runner=_runner(calls))
    rsync_calls = [call for call in calls if call[0][0] == archive.RSYNC]
    assert len(rsync_calls) == 2
    assert result["mappings"][0]["phone_folders"] == 2
    assert all("linked-phone" not in call[0][-2] for call in rsync_calls)


@pytest.mark.parametrize(("denied_path", "message"), [
    ("source", "cannot read or traverse the source"),
    ("destination", "cannot write to or traverse the archive"),
    ("source-child", "cannot read or traverse the source"),
    ("destination-child", "cannot write to or traverse the archive"),
])
def test_archive_refuses_to_run_when_service_account_lacks_directory_access(
        setup_archive, monkeypatch, denied_path, message):
    config, mountinfo, roles = setup_archive
    from pathlib import Path
    source = TEST_ROOT / "sync" / "familyphoto"
    destination = TEST_ROOT / "archive" / "familyphoto"
    denied = {
        "source": source,
        "destination": destination,
        "source-child": source / "phone-a",
        "destination-child": destination / "phone-a",
    }[denied_path]
    real_access = archive.os.access

    def access(path, mode, *, effective_ids=False):
        if Path(path) == denied:
            return False
        return real_access(path, mode, effective_ids=effective_ids)

    monkeypatch.setattr(archive.os, "access", access)
    calls = []
    with pytest.raises(archive.ArchiveError, match=message):
        archive.run_archive(config, roles, mountinfo_path=mountinfo, command_runner=_runner(calls))
    assert len(calls) == 1


def test_root_managed_archive_config_is_readable_by_service_group(setup_archive, monkeypatch):
    config, _, _ = setup_archive
    info = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o640, st_uid=0, st_gid=1001,
        st_size=config.stat().st_size,
    )
    monkeypatch.setattr(archive.os, "fstat", lambda _fd: info)
    monkeypatch.setattr(archive.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(archive.os, "getegid", lambda: 1001)
    monkeypatch.setattr(archive.os, "getgroups", lambda: [1001])
    mappings = archive._read_config(config)
    assert mappings[0]["role_id"] == "family-photos"


def test_root_managed_archive_config_rejects_unrelated_group(setup_archive, monkeypatch):
    config, _, _ = setup_archive
    info = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o640, st_uid=0, st_gid=2000,
        st_size=config.stat().st_size,
    )
    monkeypatch.setattr(archive.os, "fstat", lambda _fd: info)
    monkeypatch.setattr(archive.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(archive.os, "getegid", lambda: 1001)
    monkeypatch.setattr(archive.os, "getgroups", lambda: [1001])
    with pytest.raises(archive.ArchiveError, match="ownership, permissions"):
        archive._read_config(config)


def test_archive_preflight_is_read_only_and_checks_service_account_access(setup_archive):
    config, mountinfo, roles = setup_archive
    mappings = json.loads(config.read_text(encoding="utf-8"))["mappings"]
    result = archive.preflight_archive_mappings(
        mappings, roles, mountinfo_path=mountinfo,
        command_runner=_runner([]),
    )
    assert result["status"] == "ready"
    assert result["mappings"][0]["phone_folders"] == 1
    assert result["mappings"][0]["destination_parent_writable"] == "."
    assert not (TEST_ROOT / "archive").exists()


def test_archive_preflight_refuses_permission_denial_without_creating_destination(setup_archive, monkeypatch):
    config, mountinfo, roles = setup_archive
    mappings = json.loads(config.read_text(encoding="utf-8"))["mappings"]
    real_access = archive.os.access
    def access(path, mode, *, effective_ids=False):
        if str(path) == str(TEST_ROOT):
            return False
        return real_access(path, mode, effective_ids=effective_ids)
    monkeypatch.setattr(archive.os, "access", access)
    with pytest.raises(archive.ArchiveError, match="cannot create or write"):
        archive.preflight_archive_mappings(
            mappings, roles, mountinfo_path=mountinfo,
            command_runner=_runner([]),
        )
    assert not (TEST_ROOT / "archive").exists()


def test_archive_preflight_rejects_duplicate_source_or_destination(setup_archive):
    config, mountinfo, roles = setup_archive
    mappings = json.loads(config.read_text(encoding="utf-8"))["mappings"] * 2
    with pytest.raises(archive.ArchiveError, match="cannot reuse"):
        archive.preflight_archive_mappings(
            mappings, roles, mountinfo_path=mountinfo,
            command_runner=_runner([]),
        )


def test_archive_refuses_overlapping_trees_across_mappings(setup_archive):
    config, mountinfo, roles = setup_archive
    _config(config, [
        {"role_id": "family-photos", "source": "sync/familyphoto", "destination": "archive/familyphoto"},
        {"role_id": "family-photos", "source": "archive", "destination": "backup"},
    ])
    with pytest.raises(archive.ArchiveError, match="overlapping source or destination"):
        archive.run_archive(config, roles, mountinfo_path=mountinfo, command_runner=_runner([]))


def test_archive_preflight_fails_closed_when_effective_access_cannot_be_checked(setup_archive, monkeypatch):
    config, mountinfo, roles = setup_archive
    mappings = json.loads(config.read_text(encoding="utf-8"))["mappings"]
    def inaccessible(*_args, **_kwargs):
        raise OSError("access check unavailable")
    monkeypatch.setattr(archive.os, "access", inaccessible)
    with pytest.raises(archive.ArchiveError, match="Unable to verify archive service-account permissions"):
        archive.preflight_archive_mappings(
            mappings, roles, mountinfo_path=mountinfo,
            command_runner=_runner([]),
        )
    assert not (TEST_ROOT / "archive").exists()
