"""Create the selected service user's isolated Python runtime.

The runtime is built in a private sibling staging directory and atomically
renamed into place only after dependency installation and pip consistency checks.
No OS packages or service state are changed.
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import uuid
from pathlib import Path

if __package__ in {None, ""}:
    import identity
    from transaction import FileTransaction, TransactionError
else:
    from . import identity
    from .transaction import FileTransaction, TransactionError


RUNUSER = "/usr/sbin/runuser"
SYSTEM_PYTHON = "/usr/bin/python3"
COMMAND_TIMEOUT = 900
PACKAGE_LINE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]+\])?"
    r"(?:\s*(?:===|==|!=|~=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+"
    r"(?:\s*,\s*(?:===|==|!=|~=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+)*)?$"
)


class RuntimeProvisionError(RuntimeError):
    """Raised when the unprivileged Python runtime cannot be provisioned safely."""


def _run(command, *, timeout=COMMAND_TIMEOUT):
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeProvisionError("Python runtime command timed out.") from exc
    except OSError as exc:
        raise RuntimeProvisionError("A required runtime executable is unavailable.") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "command failed").strip()
        detail = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", detail)[:1500]
        raise RuntimeProvisionError(f"Python runtime command failed: {detail}")
    return result


def _requirements(path):
    path = Path(path)
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_size > 65536:
            raise RuntimeProvisionError("Runtime requirements must be a regular file no larger than 64 KiB.")
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RuntimeProvisionError("Runtime requirements file is unavailable or invalid UTF-8.") from exc
    lines = []
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not PACKAGE_LINE.fullmatch(line):
            raise RuntimeProvisionError(
                "Runtime requirements may contain package specifiers only; options, includes, and direct URLs are forbidden."
            )
        lines.append(line)
    if not lines:
        raise RuntimeProvisionError("Runtime requirements file contains no installable packages.")
    return content.encode("utf-8"), lines


def provision_runtime(service_identity, *, app_dir="/opt/rbp-nas",
                      config_dir="/etc/rbp-nas",
                      state_dir="/var/lib/rbp-nas",
                      backup_root="/var/lib/rbp-nas-installer-backups"):
    """Build backend/.venv as the service account; refuse to replace an existing runtime."""
    identity.validate_identity(service_identity)
    app = Path(identity.validate_app_dir(str(app_dir)))
    backend = app / "backend"
    config = Path(config_dir)
    backup_root = Path(backup_root)
    state_dir = Path(state_dir)
    final = backend / ".venv"
    manifest_path = config / "runtime-manifest.json"

    for path in (backend, config):
        try:
            info = path.lstat()
        except OSError as exc:
            raise RuntimeProvisionError(f"Required runtime directory is unavailable: {path}") from exc
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise RuntimeProvisionError(f"Runtime path is not a real directory: {path}")
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022:
            raise RuntimeProvisionError(f"Runtime directory ownership or permissions are unsafe: {path}")
    environment_path = config / "rbp-nas.env"
    state_parent = state_dir.parent
    try:
        state_parent_info = state_parent.lstat()
    except OSError as exc:
        raise RuntimeProvisionError("Persistent application state parent is unavailable.") from exc
    if (not stat.S_ISDIR(state_parent_info.st_mode) or stat.S_ISLNK(state_parent_info.st_mode)
            or state_parent_info.st_uid != os.geteuid()
            or stat.S_IMODE(state_parent_info.st_mode) & 0o022):
        raise RuntimeProvisionError("Persistent application state parent ownership or permissions are unsafe.")
    if state_dir.exists() or state_dir.is_symlink():
        raise RuntimeProvisionError("Persistent application state directory already exists; refusing to adopt or modify it.")
    if (final.exists() or final.is_symlink() or manifest_path.exists() or manifest_path.is_symlink()
            or environment_path.exists() or environment_path.is_symlink()):
        raise RuntimeProvisionError("A runtime, environment file, or runtime manifest already exists; refusing to overwrite it.")

    requirements_path = backend / "requirements.txt"
    requirements_bytes, package_lines = _requirements(requirements_path)
    if not Path(RUNUSER).is_file() or not Path(SYSTEM_PYTHON).is_file():
        raise RuntimeProvisionError("runuser or the system Python 3 interpreter is unavailable.")

    staging = Path(tempfile.mkdtemp(prefix=f".venv.staging-{uuid.uuid4().hex}-", dir=backend))
    try:
        os.chmod(staging, 0o700)
        os.chown(staging, service_identity.uid, service_identity.gid)
        _run([
            RUNUSER, "--user", service_identity.username, "--",
            SYSTEM_PYTHON, "-m", "venv", str(staging),
        ])
        python = staging / "bin/python"
        try:
            python_info = python.lstat()
        except OSError as exc:
            raise RuntimeProvisionError("Virtual environment creation did not produce its Python interpreter.") from exc
        if not (stat.S_ISREG(python_info.st_mode) or stat.S_ISLNK(python_info.st_mode)):
            raise RuntimeProvisionError("Virtual environment Python path is unsafe.")
        _run([
            RUNUSER, "--user", service_identity.username, "--",
            str(python), "-m", "pip", "install", "--no-input",
            "--disable-pip-version-check", "--requirement", str(requirements_path),
        ])
        _run([
            RUNUSER, "--user", service_identity.username, "--",
            str(python), "-m", "pip", "check",
        ])
        version = _run([
            RUNUSER, "--user", service_identity.username, "--",
            str(python), "-c", "import sys; print('.'.join(map(str, sys.version_info[:3])))",
        ]).stdout.strip()
        if not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise RuntimeProvisionError("Virtual environment reported an invalid Python version.")
        os.rename(staging, final)
        runtime_manifest = {
            "product": "RBP-NAS",
            "manifest_version": 1,
            "service_user": service_identity.username,
            "service_uid": service_identity.uid,
            "service_gid": service_identity.gid,
            "python_version": version,
            "python": str(final / "bin/python"),
            "requirements_sha256": hashlib.sha256(requirements_bytes).hexdigest(),
            "requirements": package_lines,
        }
        encoded = (json.dumps(runtime_manifest, indent=2, sort_keys=True) + "\n").encode()
        environment_content = (\n            f"NAS_SECRET_KEY={secrets.token_hex(32)}\\n"\n            "NAS_COOKIE_SECURE=false\\n"\n        ).encode("ascii")\n        with FileTransaction(backup_root, allowed_roots=(config,)) as transaction:\n            transaction.replace_file(\n                environment_path, environment_content, mode=0o640,\n                uid=os.geteuid(), gid=service_identity.gid,\n            )\n            transaction.replace_file(manifest_path, encoded, mode=0o600)\n            backup = transaction.commit()
    except Exception as exc:
        # Remove only the private staging directory created by this invocation.
        if staging.exists() and staging.parent == backend and staging.name.startswith(".venv.staging-"):
            shutil.rmtree(staging)
        # If manifest creation failed after the atomic rename, remove this newly
        # created venv only when no manifest was committed and it remains ours.
        if final.exists() and not manifest_path.exists():
            shutil.rmtree(final)
        if isinstance(exc, RuntimeProvisionError):
            raise
        if isinstance(exc, (OSError, TransactionError)):
            raise RuntimeProvisionError(f"Runtime provisioning failed ({exc}); cleanup was attempted.") from exc
        raise

    return {
        "state": "runtime-provisioned",
        "python": str(final / "bin/python"),
        "python_version": version,
        "service_user": service_identity.username,
        "requirements": package_lines,
        "manifest": str(manifest_path),
        "environment_file": str(environment_path),
        "state_dir": str(state_dir),
        "backup": backup,
        "os_packages_installed": False,
        "service_activation": "not performed",
    }
