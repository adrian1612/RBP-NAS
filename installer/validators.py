"""Read-only validators for staged systemd and sudoers candidates."""
import os
import re
import stat
import subprocess
from pathlib import Path


SYSTEMD_UNIT_DIR = Path("/etc/systemd/system")
SUDOERS_CANDIDATE_DIR = Path("/var/lib/rbp-nas-installer-candidates/sudoers")
SYSTEMD_ANALYZE = "/usr/bin/systemd-analyze"
VISUDO = "/usr/sbin/visudo"
VALIDATION_TIMEOUT_SECONDS = 15
MAX_CANDIDATE_BYTES = 128 * 1024


class CandidateValidationError(ValueError):
    """Raised when a host configuration candidate is unsafe or invalid."""


def _candidate(path, parent, suffix):
    path = Path(os.path.abspath(os.fspath(path)))
    parent = Path(parent)
    if path.parent != parent or path.suffix != suffix:
        raise CandidateValidationError("Candidate must be in the designated configuration directory.")
    try:
        parent_info = parent.lstat()
        info = path.lstat()
    except OSError as exc:
        raise CandidateValidationError("Candidate configuration file is unavailable.") from exc
    if not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode):
        raise CandidateValidationError("Configuration directory must be a real directory.")
    if parent_info.st_uid != os.geteuid() or stat.S_IMODE(parent_info.st_mode) & 0o022:
        raise CandidateValidationError("Configuration directory ownership or permissions are unsafe.")
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise CandidateValidationError("Configuration candidate must be a regular file.")
    if info.st_size > MAX_CANDIDATE_BYTES:
        raise CandidateValidationError("Configuration candidate exceeds the size limit.")
    if info.st_uid != os.geteuid():
        raise CandidateValidationError("Configuration candidate must be owned by the effective installer user.")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise CandidateValidationError("Configuration candidate must not be group- or world-writable.")
    return path


def _run_validator(command, arguments):
    try:
        result = subprocess.run(
            [command, *arguments], capture_output=True, text=True,
            timeout=VALIDATION_TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CandidateValidationError("Configuration validator timed out.") from exc
    except OSError as exc:
        raise CandidateValidationError("Required configuration validator is unavailable.") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "validator rejected the candidate").strip()
        detail = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", detail)[:2048]
        raise CandidateValidationError(f"Configuration validation failed: {detail}")
    return {"valid": True, "diagnostic": (result.stdout or result.stderr or "").strip()[:2048]}


def validate_systemd_candidate(path):
    """Run systemd-analyze against a candidate unit without loading or activating it."""
    candidate_path = Path(path)
    if candidate_path.suffix not in {".service", ".timer"}:
        raise CandidateValidationError("Only reviewed systemd service and timer candidates are supported.")
    candidate = _candidate(path, SYSTEMD_UNIT_DIR, candidate_path.suffix)
    return _run_validator(SYSTEMD_ANALYZE, ["verify", str(candidate)])


def validate_sudoers_candidate(path):
    """Validate a private candidate outside /etc/sudoers.d; includes are forbidden."""
    candidate = _candidate(path, SUDOERS_CANDIDATE_DIR, "")
    try:
        content = candidate.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise CandidateValidationError("Sudoers candidate is not valid UTF-8 text.") from exc
    if not content.strip() or "\x00" in content:
        raise CandidateValidationError("Sudoers candidate must contain non-empty text.")
    if re.search(r"(?im)^\s*(?:#\s*include(?:dir)?\b|@include\b)", content):
        raise CandidateValidationError("Sudoers candidate must not include other policy files.")
    return _run_validator(VISUDO, ["-cf", str(candidate)])
