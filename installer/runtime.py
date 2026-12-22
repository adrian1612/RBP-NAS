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
                      config_dir="/etc/rbp-nas", state_dir="/var/lib/rbp-nas",
                      backup_root="/var/lib/rbp-nas-installer-backups"):
    """Build backend/.venv as the service account; refuse to replace existing state."""
    identity.validate_identity(service_identity)
    app = Path(identity.validate_app_dir(str(app_dir)))
    backend = app / "backend"
    config = Path(config_dir)
    state_dir = Path(state_dir)
    backup_root = Path(backup_root)
    final = backend / ".venv"
    manifest_path = config / "runtime-manifest.json"
    environment_path = config / "rbp-nas.env"

    for path in (backend, config):
        try:
            info = path.lstat()
        except OSError as exc:
            raise RuntimeProvisionError(f"Required runtime directory is unavailable: {path}") from exc
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise RuntimeProvisionError(f"Runtime path is not a real directory: {path}")
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022:
            raise RuntimeProvisionError(f"Runtime directory ownership or permissions are unsafe: {path}")

    state_parent = state_dir.parent
    try:
        parent_info = state_parent.lstat()
    except OSError as exc:
        raise RuntimeProvisionError("Persistent application state parent is unavailable.") from exc
    if (not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode)
            or parent_info.st_uid != os.geteuid() or stat.S_IMODE(parent_info.st_mode) & 0o022):
        raise RuntimeProvisionError("Persistent application state parent ownership or permissions are unsafe.")
    requirements_path = backend / "requirements.txt"
    requirements_bytes, package_lines = _requirements(requirements_path)
    if not Path(RUNUSER).is_file() or not Path(SYSTEM_PYTHON).is_file():
        raise RuntimeProvisionError("runuser or the system Python 3 interpreter is unavailable.")

    existing = [final, manifest_path, environment_path, state_dir]
    if any(path.exists() or path.is_symlink() for path in existing):
        if not all(path.exists() and not path.is_symlink() for path in existing):
            raise RuntimeProvisionError(
                "Existing runtime state is partial or contains symlinks; refusing to repair, replace, or adopt it."
            )
        try:
            final_info = final.lstat()
            state_info = state_dir.lstat()
            manifest_info = manifest_path.lstat()
            env_info = environment_path.lstat()
            if (not stat.S_ISDIR(final_info.st_mode) or final_info.st_uid != service_identity.uid
                    or final_info.st_gid != service_identity.gid
                    or stat.S_IMODE(final_info.st_mode) & 0o022):
                raise RuntimeProvisionError("Existing virtual environment ownership or permissions are unsafe.")
            if (not stat.S_ISDIR(state_info.st_mode) or state_info.st_uid != service_identity.uid
                    or state_info.st_gid != service_identity.gid or stat.S_IMODE(state_info.st_mode) != 0o750):
                raise RuntimeProvisionError("Existing application state ownership or permissions are unsafe.")
            if (not stat.S_ISREG(manifest_info.st_mode) or manifest_info.st_uid != os.geteuid()
                    or stat.S_IMODE(manifest_info.st_mode) != 0o600):
                raise RuntimeProvisionError("Existing runtime manifest ownership or permissions are unsafe.")
            if (not stat.S_ISREG(env_info.st_mode) or env_info.st_uid != os.geteuid()
                    or env_info.st_gid != service_identity.gid or stat.S_IMODE(env_info.st_mode) != 0o640):
                raise RuntimeProvisionError("Existing runtime environment ownership or permissions are unsafe.")
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            expected = {
                "product": "RBP-NAS", "manifest_version": 1,
                "service_user": service_identity.username,
                "service_uid": service_identity.uid, "service_gid": service_identity.gid,
                "python": str(final / "bin/python"),
                "requirements_sha256": hashlib.sha256(requirements_bytes).hexdigest(),
                "requirements": package_lines,
            }
            if not isinstance(existing_manifest, dict) or any(
                    existing_manifest.get(key) != value for key, value in expected.items()):
                raise RuntimeProvisionError(
                    "Existing runtime belongs to a different account or dependency set; automatic runtime upgrades are not supported."
                )
            version = existing_manifest.get("python_version")
            if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
                raise RuntimeProvisionError("Existing runtime manifest has an invalid Python version.")
            python = final / "bin/python"
            if not (python.is_file() and (python.resolve() == Path(SYSTEM_PYTHON).resolve()
                    or python.resolve().is_relative_to(final.resolve()))):
                raise RuntimeProvisionError("Existing virtual environment interpreter path is unsafe.")
            env_lines = environment_path.read_text(encoding="utf-8").splitlines()
            env_values = {}
            for line in env_lines:
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key in env_values:
                    raise RuntimeProvisionError("Existing runtime environment contains duplicate settings.")
                env_values[key] = value
            required_env = {
                "NAS_COOKIE_SECURE": "false",
                "NAS_REGISTRY_PATH": str(state_dir / "registrations.json"),
                "NAS_AUTH_FILE": str(state_dir / "auth.json"),
            }
            if any(env_values.get(key) != value for key, value in required_env.items()):
                raise RuntimeProvisionError("Existing runtime environment paths or settings differ from the installer contract.")
            secret = env_values.get("NAS_SECRET_KEY", "")
            if not re.fullmatch(r"[0-9a-f]{64}", secret):
                raise RuntimeProvisionError("Existing persistent application secret is missing or invalid.")
        except RuntimeProvisionError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeProvisionError("Existing runtime metadata is unreadable or invalid.") from exc
        _run([RUNUSER, "--user", service_identity.username, "--", str(python), "-m", "pip", "check"])
        installed = _run([RUNUSER, "--user", service_identity.username, "--", str(python), "-m", "pip", "freeze", "--all"]).stdout
        installed_packages = sorted(line.strip() for line in installed.splitlines() if line.strip())
        if not installed_packages or len(installed.encode("utf-8")) > 65536 or any(
                not re.fullmatch(r"[A-Za-z0-9_.-]+==[A-Za-z0-9][A-Za-z0-9.!+_-]*", line)
                for line in installed_packages):
            raise RuntimeProvisionError("Existing virtual environment package inventory is invalid or differs from the manifest.")
        if existing_manifest.get("installed_packages") != installed_packages:
            raise RuntimeProvisionError("Existing virtual environment package inventory differs from its manifest; refusing automatic repair.")
        verified_version = _run([
            RUNUSER, "--user", service_identity.username, "--", str(python),
            "-c", "import sys; print('.'.join(map(str, sys.version_info[:3])))",
        ]).stdout.strip()
        if verified_version != version:
            raise RuntimeProvisionError("Existing runtime Python version differs from its manifest.")
        return {
            "state": "runtime-already-current", "python": str(python),
            "python_version": version, "service_user": service_identity.username,
            "requirements": package_lines, "manifest": str(manifest_path),
            "environment_file": str(environment_path), "state_dir": str(state_dir),
            "host_modified": False, "service_activation": "not performed",
        }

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
        installed = _run([
            RUNUSER, "--user", service_identity.username, "--",
            str(python), "-m", "pip", "freeze", "--all",
        ]).stdout
        installed_packages = sorted(line.strip() for line in installed.splitlines() if line.strip())
        if not installed_packages or len(installed.encode("utf-8")) > 65536 or any(
                not re.fullmatch(r"[A-Za-z0-9_.-]+==[A-Za-z0-9][A-Za-z0-9.!+_-]*", line)
                for line in installed_packages):
            raise RuntimeProvisionError("Virtual environment package inventory is invalid or too large.")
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
            "installed_packages": installed_packages,
        }
        encoded = (json.dumps(runtime_manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
        environment_content = (
            f"NAS_SECRET_KEY={secrets.token_hex(32)}\n"
            "NAS_COOKIE_SECURE=false\n"
            f"NAS_REGISTRY_PATH={state_dir / 'registrations.json'}\n"
            f"NAS_AUTH_FILE={state_dir / 'auth.json'}\n"
        ).encode("ascii")
        with FileTransaction(backup_root, allowed_roots=(config, state_dir),
                             metadata={"purpose": "runtime-provision",
                                       "venv_path": str(final),
                                       "service_uid": service_identity.uid,
                                       "service_gid": service_identity.gid}) as transaction:
            transaction.create_directory(
                state_dir, mode=0o750, uid=service_identity.uid, gid=service_identity.gid,
            )
            transaction.replace_file(
                environment_path, environment_content, mode=0o640,
                uid=os.geteuid(), gid=service_identity.gid,
            )
            transaction.replace_file(manifest_path, encoded, mode=0o600)
            backup = transaction.commit()
    except Exception as exc:
        if staging.exists() and staging.parent == backend and staging.name.startswith(".venv.staging-"):
            shutil.rmtree(staging)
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
