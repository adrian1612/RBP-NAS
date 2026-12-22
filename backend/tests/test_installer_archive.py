import hashlib
import importlib.util
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).resolve().parents[2] / "installer" / "archive.py"
SPEC = importlib.util.spec_from_file_location("rbp_nas_archive", MODULE_PATH)
archive_module = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = archive_module
SPEC.loader.exec_module(archive_module)


def make_archive(tmp_path, members=None, *, special=None):
    archive_path = tmp_path / "rbp-nas.tar.gz"
    manifest = {
        "product": "RBP-NAS", "package_version": "0.1.0",
        "commit": "a" * 40, "manifest_version": 1,
    }
    members = members if members is not None else {
        "rbp-nas/manifest.json": json.dumps(manifest).encode(),
        "rbp-nas/backend/run.py": b"print('hello')",
    }
    with tarfile.open(archive_path, "w:gz") as archive:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o755 if name.endswith(".py") else 0o644
            archive.addfile(info, io.BytesIO(content))
        if special:
            info = tarfile.TarInfo(special[0])
            info.type = special[1]
            info.linkname = "/etc/passwd"
            archive.addfile(info)
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksum_path = tmp_path / "rbp-nas.tar.gz.sha256"
    checksum_path.write_text(f"{digest}  {archive_path.name}" + chr(10), encoding="ascii")
    return archive_path, checksum_path


def test_verifies_checksum_manifest_and_expected_commit(tmp_path):
    path, checksum = make_archive(tmp_path)
    result = archive_module.verify_archive(path, checksum, expected_commit="a" * 40)
    assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["manifest"]["commit"] == "a" * 40
    assert result["member_count"] == 2


def test_rejects_modified_archive(tmp_path):
    path, checksum = make_archive(tmp_path)
    path.write_bytes(path.read_bytes() + b"tampered")
    with pytest.raises(archive_module.ArchiveError, match="SHA-256"):
        archive_module.verify_archive(path, checksum)


@pytest.mark.parametrize("name", [
    "../escape", "/absolute", "rbp-nas/../../escape",
    "rbp-nas\\escape", "other/file",
])
def test_rejects_unsafe_member_paths(tmp_path, name):
    manifest = json.dumps({
        "product": "RBP-NAS", "package_version": "0.1.0",
        "commit": "a" * 40, "manifest_version": 1,
    }).encode()
    path, checksum = make_archive(tmp_path, {
        name: b"x", "rbp-nas/manifest.json": manifest,
    })
    with pytest.raises(archive_module.ArchiveError):
        archive_module.verify_archive(path, checksum)


def test_rejects_symlink_member(tmp_path):
    path, checksum = make_archive(tmp_path, special=("rbp-nas/link", tarfile.SYMTYPE))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    checksum.write_text(f"{digest}  {path.name}" + chr(10), encoding="ascii")
    with pytest.raises(archive_module.ArchiveError, match="link or special"):
        archive_module.verify_archive(path, checksum)


def test_rejects_wrong_commit_manifest(tmp_path):
    path, checksum = make_archive(tmp_path)
    with pytest.raises(archive_module.ArchiveError, match="commit"):
        archive_module.verify_archive(path, checksum, expected_commit="b" * 40)


def test_rejects_duplicate_archive_paths(tmp_path):
    path, checksum = make_archive(tmp_path)
    with tarfile.open(path, "w:gz") as archive:
        for name, content in [
            ("rbp-nas/manifest.json", json.dumps({
                "product": "RBP-NAS", "package_version": "0.1.0",
                "commit": "a" * 40, "manifest_version": 1,
            }).encode()),
            ("rbp-nas/backend/run.py", b"first"),
            ("rbp-nas/backend/run.py", b"second"),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    checksum.write_text(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}" + chr(10),
        encoding="ascii",
    )
    with pytest.raises(archive_module.ArchiveError, match="duplicate"):
        archive_module.verify_archive(path, checksum)


def test_extracts_only_after_verification_into_new_staging_directory(tmp_path):
    path, checksum = make_archive(tmp_path)
    destination = tmp_path / "stage"
    result = archive_module.extract_verified_archive(path, destination, checksum)
    assert result["manifest"]["product"] == "RBP-NAS"
    assert (destination / "rbp-nas/backend/run.py").read_bytes() == b"print('hello')"
    assert not (destination / "escape").exists()


def test_refuses_existing_staging_destination(tmp_path):
    path, checksum = make_archive(tmp_path)
    destination = tmp_path / "stage"
    destination.mkdir()
    with pytest.raises(archive_module.ArchiveError, match="must not already exist"):
        archive_module.extract_verified_archive(path, destination, checksum)
