"""Verify and safely stage a RBP-NAS deployment archive.

No host configuration is changed here. Extraction is confined to a new staging
directory and never delegates path handling to tarfile.extract().
"""
import hashlib
import json
import os
import re
import shutil
import tarfile
from pathlib import Path, PurePosixPath


MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_UNPACKED_BYTES = 512 * 1024 * 1024
MAX_MEMBERS = 20_000
MAX_MANIFEST_BYTES = 64 * 1024
PACKAGE_ROOT = "rbp-nas"
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")


class ArchiveError(ValueError):
    """Raised when a deployment archive is invalid or unsafe."""


def _read_checksum(checksum_path, archive_path):
    try:
        lines = Path(checksum_path).read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError) as exc:
        raise ArchiveError("SHA-256 checksum file is missing or unreadable.") from exc
    if len(lines) != 1:
        raise ArchiveError("SHA-256 checksum file must contain exactly one entry.")
    match = re.fullmatch(r"([0-9a-f]{64})  ([^/\\]+)", lines[0])
    if not match or match.group(2) != Path(archive_path).name:
        raise ArchiveError("SHA-256 checksum entry does not match the selected archive.")
    return match.group(1)


def _safe_member_name(name):
    if not isinstance(name, str) or not name or "\\" in name or name.startswith("/"):
        raise ArchiveError("Archive contains an unsafe member path.")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ArchiveError("Archive contains a path traversal or non-normalized member.")
    if not path.parts or path.parts[0] != PACKAGE_ROOT:
        raise ArchiveError("Archive members must be contained under rbp-nas/.")
    if str(path) != name.rstrip("/"):
        raise ArchiveError("Archive contains a non-normalized member path.")
    return path


def verify_archive(archive_path, checksum_path=None, *, expected_commit=None,
                   max_archive_bytes=MAX_ARCHIVE_BYTES,
                   max_unpacked_bytes=MAX_UNPACKED_BYTES,
                   max_members=MAX_MEMBERS):
    """Verify checksum, archive structure, manifest, and bounded contents."""
    archive_path = Path(archive_path)
    checksum_path = Path(checksum_path) if checksum_path else Path(str(archive_path) + ".sha256")
    try:
        size = archive_path.stat().st_size
    except OSError as exc:
        raise ArchiveError("Deployment archive is missing or unreadable.") from exc
    if size <= 0 or size > max_archive_bytes:
        raise ArchiveError("Deployment archive is empty or exceeds the compressed-size limit.")

    expected_digest = _read_checksum(checksum_path, archive_path)
    digest = hashlib.sha256()
    with archive_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected_digest:
        raise ArchiveError("Deployment archive SHA-256 verification failed.")

    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            members = archive.getmembers()
            if not members or len(members) > max_members:
                raise ArchiveError("Deployment archive has no members or exceeds the member limit.")
            seen = set()
            unpacked = 0
            manifest_member = None
            for member in members:
                path = _safe_member_name(member.name)
                normalized = str(path)
                if normalized in seen:
                    raise ArchiveError("Deployment archive contains duplicate paths.")
                seen.add(normalized)
                if not (member.isfile() or member.isdir()):
                    raise ArchiveError("Deployment archive contains a link or special file.")
                if member.size < 0:
                    raise ArchiveError("Deployment archive contains an invalid file size.")
                if member.isfile():
                    unpacked += member.size
                    if unpacked > max_unpacked_bytes:
                        raise ArchiveError("Deployment archive exceeds the unpacked-size limit.")
                if normalized == f"{PACKAGE_ROOT}/manifest.json":
                    if not member.isfile() or member.size > MAX_MANIFEST_BYTES:
                        raise ArchiveError("Deployment manifest is invalid or too large.")
                    manifest_member = member
            if manifest_member is None:
                raise ArchiveError("Deployment manifest is missing.")
            source = archive.extractfile(manifest_member)
            if source is None:
                raise ArchiveError("Deployment manifest cannot be read.")
            try:
                manifest = json.loads(source.read(MAX_MANIFEST_BYTES + 1).decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise ArchiveError("Deployment manifest is not valid UTF-8 JSON.") from exc
            if not isinstance(manifest, dict):
                raise ArchiveError("Deployment manifest must be a JSON object.")
            if (manifest.get("product") != "RBP-NAS"
                    or manifest.get("manifest_version") != 1
                    or not isinstance(manifest.get("package_version"), str)
                    or not manifest["package_version"]
                    or not isinstance(manifest.get("commit"), str)
                    or not COMMIT_PATTERN.fullmatch(manifest["commit"])):
                raise ArchiveError("Deployment manifest fields are invalid.")
            if expected_commit is not None and manifest["commit"] != expected_commit:
                raise ArchiveError("Deployment archive commit does not match the requested release.")
            return {
                "sha256": digest.hexdigest(),
                "manifest": manifest,
                "member_count": len(members),
                "unpacked_bytes": unpacked,
            }
    except ArchiveError:
        raise
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise ArchiveError("Deployment archive is corrupt or cannot be read.") from exc


def extract_verified_archive(archive_path, destination, checksum_path=None, *,
                             expected_commit=None):
    """Verify and extract into a new directory using exclusive file creation."""
    report = verify_archive(archive_path, checksum_path, expected_commit=expected_commit)
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ArchiveError("Staging destination must not already exist.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(mode=0o700)
    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive.getmembers():
                relative = _safe_member_name(member.name)
                target = destination.joinpath(*relative.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                if member.isdir():
                    target.mkdir(mode=0o755, exist_ok=True)
                    continue
                source = archive.extractfile(member)
                if source is None:
                    raise ArchiveError("Archive member cannot be read.")
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                fd = os.open(target, flags, 0o600)
                try:
                    with os.fdopen(fd, "wb") as output:
                        remaining = member.size
                        while remaining:
                            chunk = source.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise ArchiveError("Archive member ended before its declared size.")
                            output.write(chunk)
                            remaining -= len(chunk)
                        output.flush()
                        os.fsync(output.fileno())
                    os.chmod(target, member.mode & 0o755 & ~0o6000)
                except Exception:
                    try:
                        target.unlink()
                    except OSError:
                        pass
                    raise
        return {**report, "staging_directory": str(destination)}
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
