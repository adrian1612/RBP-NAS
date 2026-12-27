import hashlib
import hmac
import os
import re
import secrets
import subprocess
import threading
import time
from datetime import timedelta
from functools import wraps

from flask import Flask, abort, jsonify, request, send_from_directory, session
from pathlib import Path
from werkzeug.utils import safe_join
from .services.drives import DriveDiscoveryError, discover_drives
from .services.system import collect_system_metrics
from .auth_store import AuthStoreError, create_password, is_configured, verify_password
from .authorization import permission_required, permissions_for_role, role_for_session
from .services.dependencies import DependencyRegistryError, ServiceDependencyRegistry
from .services.operations import OperationJournal, OperationJournalError
from .services.syncthing import SyncthingConfigError, inspect_syncthing_config
from .services.archive import ArchiveError
from .services import archive as archive_worker
from .services.archive_config import ArchiveConfigStore, ArchiveConfigStoreError, validate_mappings as validate_archive_mappings
from .services.roles import (
    RoleConflict, RoleRegistryError, RoleValidationError, StorageRoleRegistry, parse_mountinfo, verify_role_backing,
)
from .services.registry import (
    DriveRegistry,
    RegistrationConflict,
    RegistrationValidationError,
    RegistryError,
)


def create_app(drive_provider=None, registry_path=None, config=None, storage_runner=None, samba_runner=None, role_registry_path=None, role_runner=None):
    app = Flask(__name__, static_folder=None)
    repository_root = Path(__file__).resolve().parents[2]
    app.config.update(
        SECRET_KEY=os.environ.get("NAS_SECRET_KEY") or secrets.token_hex(32),
        NAS_FRONTEND_DIST=os.environ.get("NAS_FRONTEND_DIST", str(repository_root / "frontend" / "dist")),
        NAS_STORAGE_HELPER=os.environ.get("NAS_STORAGE_HELPER", "/usr/local/libexec/rbp-nas-storage"),
        NAS_SAMBA_HELPER=os.environ.get("NAS_SAMBA_HELPER", "/usr/local/libexec/rbp-nas-samba"),
        NAS_SAMBA_CONFIG=os.environ.get("NAS_SAMBA_CONFIG", "/etc/samba/smb.conf"),
        NAS_MOUNTINFO_PATH=os.environ.get("NAS_MOUNTINFO_PATH", "/proc/1/mountinfo"),
        NAS_DEPENDENCY_REGISTRY_PATH=os.environ.get("NAS_DEPENDENCY_REGISTRY_PATH"),
        NAS_OPERATION_JOURNAL_PATH=os.environ.get("NAS_OPERATION_JOURNAL_PATH"),
        NAS_SYNCTHING_CONFIG_PATH=os.environ.get("NAS_SYNCTHING_CONFIG_PATH"),
        NAS_ARCHIVE_CONFIG_PATH=os.environ.get("NAS_ARCHIVE_CONFIG_PATH", "/var/lib/rbp-nas/archive.json"),
        NAS_ADMIN_PASSWORD=os.environ.get("NAS_ADMIN_PASSWORD"),
        NAS_AUTH_FILE=os.environ.get("NAS_AUTH_FILE", str(Path(app.instance_path) / "auth.json")),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=os.environ.get("NAS_COOKIE_SECURE", "").lower() in ("1", "true", "yes"),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=16 * 1024,
    )
    if config:
        app.config.update(config)

    provider = drive_provider or discover_drives
    configured_registry_path = registry_path or os.environ.get("NAS_REGISTRY_PATH")
    registry = DriveRegistry(configured_registry_path or os.path.join(app.instance_path, "registrations.json"))
    configured_role_registry_path = role_registry_path or os.environ.get("NAS_ROLE_REGISTRY_PATH")
    role_registry = StorageRoleRegistry(configured_role_registry_path or str(Path(configured_registry_path or os.path.join(app.instance_path, "registrations.json")).with_name("storage-roles.json")))
    dependency_registry = ServiceDependencyRegistry(app.config["NAS_DEPENDENCY_REGISTRY_PATH"] or str(Path(configured_role_registry_path or str(Path(configured_registry_path or os.path.join(app.instance_path, "registrations.json")).with_name("storage-roles.json"))).with_name("service-dependencies.json")))
    operation_path = app.config["NAS_OPERATION_JOURNAL_PATH"] or str(
        Path(configured_registry_path or os.path.join(app.instance_path, "registrations.json")).with_name("operations.json")
    )
    operation_journal = OperationJournal(operation_path)
    archive_config_store = ArchiveConfigStore(app.config["NAS_ARCHIVE_CONFIG_PATH"])
    archive_previews = {}
    archive_preview_lock = threading.Lock()
    try:
        recovered = operation_journal.recover_interrupted()
        if recovered:
            app.logger.warning("Marked %s interrupted privileged operation(s) as outcome-unknown", recovered)
    except OperationJournalError:
        # Keep diagnostics available; privileged actions fail closed when the journal cannot be used.
        app.logger.exception("Privileged operation journal recovery failed")

    allowed_filesystems = {"ntfs", "exfat", "vfat", "ext4"}

    def run_storage_helper(operation, uuid, filesystem, name):
        if storage_runner:
            return storage_runner(operation, uuid, filesystem, name)
        return subprocess.run(
            ["sudo", "-n", app.config["NAS_STORAGE_HELPER"], operation, uuid, filesystem, name],
            check=True, capture_output=True, text=True, timeout=30,
        )

    def run_samba_helper(operation, uuid, name):
        if samba_runner:
            return samba_runner(operation, uuid, name)
        return subprocess.run(
            ["sudo", "-n", app.config["NAS_SAMBA_HELPER"], operation, uuid, name],
            check=True, capture_output=True, text=True, timeout=75,
        )

    def run_role_helper(operation, role):
        arguments = (
            operation, role["role_id"], role["uuid"],
            role["filesystem"], role.get("dataset", ""),
        )
        if role_runner:
            return role_runner(*arguments)
        return subprocess.run(
            ["sudo", "-n", app.config["NAS_STORAGE_HELPER"], *arguments],
            check=True, capture_output=True, text=True, timeout=45,
        )

    def read_mountinfo():
        with open(app.config["NAS_MOUNTINFO_PATH"], "r", encoding="utf-8") as handle:
            return handle.read()

    def role_mount_state(role, backing, mountinfo):
        target = role.get("service_path")
        if not isinstance(target, str) or not target.startswith("/mnt/rbp-nas/roles/"):
            return {"status": "unsafe-target", "verified": False, "service_path_ready": False}
        records = [item for item in parse_mountinfo(mountinfo) if item["mountpoint"] == target]
        if len(records) != 1:
            return {
                "status": "not-mounted" if not records else "ambiguous",
                "verified": False, "service_path_mounted_verified": False, "service_path_ready": False, "service_consumption_enabled": False,
                "reason": "The stable role path is not mounted exactly once.",
            }
        record = records[0]
        if not re.fullmatch(r"[0-9]+:[0-9]+", record["major_minor"]):
            return {"status": "identity-unavailable", "verified": False, "service_path_ready": False}
        if not backing.get("verified"):
            return {
                "status": "mounted-unverified-backing", "verified": False,
                "service_path_mounted_verified": False, "service_path_ready": False,
                "service_consumption_enabled": False,
                "reason": "The role mount exists, but its backing filesystem cannot currently be verified.",
            }
        if record["major_minor"] != backing.get("major_minor"):
            return {
                "status": "identity-mismatch", "verified": False,
                "service_path_mounted_verified": False, "service_path_ready": False,
                "service_consumption_enabled": False,
                "reason": "The stable role path is mounted from a different block device.",
            }
        return {
            "status": "mounted-and-verified", "verified": True,
            "service_path_mounted_verified": True,
            "service_path_ready": False, "service_consumption_enabled": False,
            "mountpoint": target,
            "major_minor": record["major_minor"],
            "filesystem": record["filesystem"],
        }

    def managed_share_sections():
        config_path = app.config["NAS_SAMBA_CONFIG"]
        try:
            with open(config_path, "r", encoding="utf-8") as handle:
                content = handle.read()
        except FileNotFoundError:
            return set()
        except OSError as exc:
            raise RegistryError("Unable to read Samba configuration") from exc
        begin = "# BEGIN RBP-NAS MANAGED SHARES"
        end = "# END RBP-NAS MANAGED SHARES"
        if content.count(begin) != content.count(end) or content.count(begin) > 1:
            raise RegistryError("Managed Samba configuration markers are inconsistent")
        if begin not in content:
            return set()
        block = content.split(begin, 1)[1].split(end, 1)[0]
        return {line.strip()[1:-1] for line in block.splitlines()
                if line.strip().startswith("[") and line.strip().endswith("]")}

    def share_section(uuid):
        return "RBP-NAS-" + hashlib.sha256(uuid.lower().encode("ascii")).hexdigest()[:12].upper()

    def csrf_token():
        token = session.get("csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["csrf_token"] = token
        return token

    def csrf_valid():
        expected = session.get("csrf_token", "")
        supplied = request.headers.get("X-CSRF-Token", "")
        return bool(expected and supplied and hmac.compare_digest(expected, supplied))

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("authenticated"):
                return jsonify({"error": "Authentication required."}), 401
            return view(*args, **kwargs)
        return wrapped

    def csrf_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not csrf_valid():
                return jsonify({"error": "Your security token is missing or expired. Refresh and try again."}), 403
            return view(*args, **kwargs)
        return wrapped

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok", "service": "rbp-nas-api"})

    @app.get("/api/system")
    @login_required
    @permission_required("system.read")
    def system_metrics():
        return jsonify(collect_system_metrics())

    def stored_credentials_exist():
        return is_configured(app.config["NAS_AUTH_FILE"])

    def authenticate(password):
        auth_path = app.config["NAS_AUTH_FILE"]
        if stored_credentials_exist():
            return verify_password(auth_path, password)
        configured_password = app.config.get("NAS_ADMIN_PASSWORD")
        return bool(configured_password and isinstance(password, str)
                    and hmac.compare_digest(password, configured_password))

    def establish_session():
        session.clear()
        session["authenticated"] = True
        session["role"] = "administrator"
        session["csrf_token"] = secrets.token_urlsafe(32)
        session.permanent = True
        return jsonify({"authenticated": True, "csrfToken": session["csrf_token"]})

    @app.get("/api/session")
    def session_status():
        try:
            configured = stored_credentials_exist() or bool(app.config.get("NAS_ADMIN_PASSWORD"))
        except AuthStoreError:
            configured = True
        return jsonify({
            "authenticated": bool(session.get("authenticated")),
            "role": role_for_session() if session.get("authenticated") else None,
            "permissions": sorted(permissions_for_role(role_for_session())) if session.get("authenticated") else [],
            "setupRequired": not configured,
            "csrfToken": csrf_token(),
        })

    @app.post("/api/setup")
    @csrf_required
    def first_run_setup():
        try:
            if app.config.get("NAS_ADMIN_PASSWORD") or stored_credentials_exist():
                return jsonify({"error": "Initial administrator setup has already been completed."}), 409
        except AuthStoreError:
            app.logger.exception("Administrator credential store is unsafe")
            return jsonify({"error": "Administrator credential storage is unavailable; recovery is required."}), 503
        payload = request.get_json(silent=True)
        password = payload.get("password") if isinstance(payload, dict) else None
        confirmation = payload.get("confirmation") if isinstance(payload, dict) else None
        if not isinstance(password, str) or not isinstance(confirmation, str):
            return jsonify({"error": "Enter and confirm an administrator password."}), 400
        if not hmac.compare_digest(password, confirmation):
            return jsonify({"error": "The passwords do not match."}), 400
        try:
            create_password(app.config["NAS_AUTH_FILE"], password)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except FileExistsError:
            return jsonify({"error": "Initial administrator setup has already been completed."}), 409
        except AuthStoreError:
            app.logger.exception("Initial administrator credential setup failed")
            return jsonify({"error": "Unable to securely save administrator credentials."}), 503
        return establish_session()

    @app.post("/api/login")
    @csrf_required
    def login():
        payload = request.get_json(silent=True)
        password = payload.get("password") if isinstance(payload, dict) else None
        try:
            valid = authenticate(password)
        except AuthStoreError:
            app.logger.exception("Stored administrator credentials could not be read")
            return jsonify({"error": "Administrator credentials are unavailable; recovery is required."}), 503
        if not valid:
            if not stored_credentials_exist() and not app.config.get("NAS_ADMIN_PASSWORD"):
                return jsonify({"error": "Initial administrator setup is required."}), 409
            return jsonify({"error": "Incorrect password."}), 401
        return establish_session()

    @app.post("/api/logout")
    @login_required
    @csrf_required
    @permission_required("session.end")
    def logout():
        session.clear()
        return jsonify({"authenticated": False})

    @app.get("/api/drives")
    @login_required
    @permission_required("storage.read")
    def drives():
        try:
            return jsonify({"drives": provider()})
        except DriveDiscoveryError as exc:
            app.logger.warning("Drive discovery failed: %s", exc)
            return jsonify({"error": "Drive discovery is temporarily unavailable."}), 503

    @app.get("/api/registrations")
    @login_required
    @permission_required("storage.read")
    def registrations():
        try:
            sections = managed_share_sections()
            items = []
            for item in registry.list():
                enriched = dict(item)
                enriched["share_enabled"] = share_section(item["uuid"]) in sections
                enriched["share_name"] = share_section(item["uuid"])
                items.append(enriched)
            return jsonify({"registrations": items})
        except (RegistryError, KeyError, UnicodeError):
            app.logger.exception("Drive registration list failed")
            return jsonify({"error": "Drive registrations are temporarily unavailable."}), 503

    @app.post("/api/registrations")
    @login_required
    @csrf_required
    @permission_required("storage.register")
    def register_drive():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "A JSON request is required."}), 400
        uuid = payload.get("uuid")
        if not isinstance(uuid, str) or not uuid.strip():
            return jsonify({"error": "A filesystem UUID is required."}), 400
        try:
            drive = next((item for item in provider() if item.get("uuid") == uuid), None)
            if drive is None:
                return jsonify({"error": "That partition is no longer connected. Refresh and try again."}), 404
            if drive.get("status") == "protected":
                return jsonify({"error": "Protected system or data volumes cannot be registered."}), 403
            if drive.get("status") != "unmounted":
                return jsonify({"error": "Only unmounted partitions can be registered right now."}), 409
            if not drive.get("removable"):
                return jsonify({"error": "Only removable USB partitions can be registered."}), 403
            if drive.get("filesystem") not in allowed_filesystems:
                return jsonify({"error": "This filesystem is not supported for managed storage."}), 400
            if drive.get("read_only"):
                return jsonify({"error": "Read-only partitions cannot be registered for managed storage."}), 403
            return jsonify({"registration": registry.register(drive, payload.get("name"))}), 201
        except DriveDiscoveryError:
            return jsonify({"error": "Drive discovery is temporarily unavailable."}), 503
        except RegistrationValidationError as exc:
            return jsonify({"error": str(exc)}), 400
        except RegistrationConflict as exc:
            return jsonify({"error": str(exc)}), 409
        except RegistryError:
            app.logger.exception("Drive registration failed")
            return jsonify({"error": "Unable to save this registration."}), 503

    @app.get("/api/roles")
    @login_required
    @permission_required("storage.roles.read")
    def storage_roles():
        try:
            registrations_by_uuid = {item["uuid"]: item for item in registry.list()}
            current_drives = {item.get("uuid"): item for item in provider() if item.get("uuid")}
            mountinfo = read_mountinfo()
            roles = []
            for item in role_registry.list():
                drive = current_drives.get(item["uuid"])
                registration = registrations_by_uuid.get(item["uuid"])
                enriched = dict(item)
                enriched["drive_connected"] = drive is not None
                enriched["drive_registered"] = registration is not None
                enriched["drive_name"] = registration.get("name") if registration else None
                enriched["current_mountpoints"] = list(drive.get("mountpoints") or []) if drive else []
                enriched["backing_storage"] = verify_role_backing(item, drive, mountinfo)
                enriched["role_mount"] = role_mount_state(item, enriched["backing_storage"], mountinfo)
                enriched["active_dependencies"] = dependency_registry.list(role_id=item["role_id"], active_only=True)
                enriched["dependency_count"] = len(enriched["active_dependencies"])
                enriched["backing_storage"]["service_path_ready"] = enriched["role_mount"]["service_path_ready"]
                enriched["activation"] = enriched["role_mount"]["status"]
                roles.append(enriched)
            return jsonify({"roles": roles})
        except (RoleRegistryError, RegistryError, DependencyRegistryError, KeyError, TypeError, OSError):
            app.logger.exception("Logical storage role list failed")
            return jsonify({"error": "Logical storage roles are temporarily unavailable."}), 503
        except DriveDiscoveryError:
            return jsonify({"error": "Drive discovery is temporarily unavailable."}), 503

    @app.get("/api/integrations/archive")
    @login_required
    @permission_required("integrations.read")
    def archive_integration():
        try:
            roles = role_registry.list()
            stored_mappings = archive_config_store.read()
            mappings = validate_archive_mappings(stored_mappings, roles) if stored_mappings else []
            return jsonify({
                "configured": bool(mappings),
                "mappings": mappings,
                "roles": [{"role_id": item["role_id"], "name": item["name"],
                           "uuid": item["uuid"], "filesystem": item["filesystem"]}
                          for item in roles],
                "scheduler_enabled_by_installer": False,
            })
        except (ArchiveConfigStoreError, RoleRegistryError):
            app.logger.exception("Archive mapping configuration could not be read")
            return jsonify({"error": "Archive mapping configuration is unavailable or unsafe."}), 503

    @app.post("/api/integrations/archive/preview")
    @login_required
    @csrf_required
    @permission_required("archive.manage")
    def preview_archive_mappings():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or set(payload) != {"mappings"}:
            return jsonify({"error": "Provide a JSON object containing only mappings."}), 400
        try:
            mappings = validate_archive_mappings(payload["mappings"], role_registry.list())
            preflight = archive_worker.preflight_archive_mappings(
                mappings, role_registry.path, mountinfo_path=app.config["NAS_MOUNTINFO_PATH"],
            )
        except (ArchiveConfigStoreError, ArchiveError, RoleRegistryError) as exc:
            return jsonify({"error": str(exc), "ready": False}), 409
        preview_id = secrets.token_urlsafe(32)
        with archive_preview_lock:
            archive_previews.clear()
            archive_previews[preview_id] = {
                "mappings": mappings,
                "created_at": time.monotonic(),
            }
        session["archive_preview_id"] = preview_id
        return jsonify({
            "preview_id": preview_id,
            "mappings": mappings,
            "preflight": preflight,
            "expires_in_seconds": 300,
            "scheduler_enabled": False,
        })

    @app.post("/api/integrations/archive/confirm")
    @login_required
    @csrf_required
    @permission_required("archive.manage")
    def confirm_archive_mappings():
        payload = request.get_json(silent=True)
        preview_id = payload.get("preview_id") if isinstance(payload, dict) and set(payload) == {"preview_id"} else None
        if (not isinstance(preview_id, str) or not preview_id
                or not hmac.compare_digest(session.get("archive_preview_id", ""), preview_id)):
            return jsonify({"error": "A matching, unexpired archive preview is required."}), 409
        with archive_preview_lock:
            pending = archive_previews.get(preview_id)
        if not pending or time.monotonic() - pending["created_at"] > 300:
            session.pop("archive_preview_id", None)
            return jsonify({"error": "Archive preview expired; create a new preview."}), 409
        try:
            mappings = validate_archive_mappings(pending["mappings"], role_registry.list())
            preflight = archive_worker.preflight_archive_mappings(
                mappings, role_registry.path, mountinfo_path=app.config["NAS_MOUNTINFO_PATH"],
            )
            saved = archive_config_store.write(mappings)
        except (ArchiveConfigStoreError, ArchiveError, RoleRegistryError) as exc:
            return jsonify({"error": str(exc), "saved": False}), 409
        with archive_preview_lock:
            archive_previews.pop(preview_id, None)
        session.pop("archive_preview_id", None)
        return jsonify({
            "saved": True,
            "mapping_count": saved["mapping_count"],
            "preflight": preflight,
            "scheduler_enabled": False,
            "message": "Archive mappings saved. The five-minute timer remains disabled until a separately implemented activation gate verifies setup.",
        })

    @app.get("/api/integrations/syncthing")
    @login_required
    @permission_required("integrations.read")
    def syncthing_integration():
        config_path = app.config.get("NAS_SYNCTHING_CONFIG_PATH")
        if not config_path:
            return jsonify({
                "status": "not-configured",
                "folders": [],
                "service_control_enabled": False,
                "configuration_mutated": False,
                "message": "Set the Syncthing configuration path after confirming the actual service configuration location.",
            })
        try:
            result = inspect_syncthing_config(config_path, role_registry.list())
            return jsonify(result)
        except (SyncthingConfigError, RoleRegistryError, OSError):
            app.logger.exception("Syncthing configuration discovery failed")
            return jsonify({"error": "Syncthing configuration is unavailable or unsafe to inspect."}), 503

    @app.post("/api/roles")
    @login_required
    @csrf_required
    @permission_required("storage.roles.manage")
    def create_storage_role():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "A JSON request is required."}), 400
        uuid = payload.get("uuid")
        try:
            registration = next((item for item in registry.list() if item.get("uuid") == uuid), None)
            if registration is None:
                return jsonify({"error": "Register this drive before assigning a logical storage role."}), 404
            drive = next((item for item in provider() if item.get("uuid") == uuid), None)
            if drive is None:
                return jsonify({"error": "The registered drive is not currently connected. Connect it before assigning a role."}), 409
            if (drive.get("status") == "protected" or not drive.get("removable")
                    or drive.get("read_only") or drive.get("filesystem") != registration.get("filesystem")
                    or drive.get("filesystem") not in allowed_filesystems):
                return jsonify({"error": "The connected drive no longer matches the registered, supported storage identity."}), 409
            role = role_registry.create(
                role_id=payload.get("role_id"),
                name=payload.get("name"),
                uuid=uuid,
                filesystem=registration.get("filesystem"),
                dataset=payload.get("dataset", ""),
            )
            return jsonify({"role": role, "activation": "metadata-only"}), 201
        except RoleValidationError as exc:
            return jsonify({"error": str(exc)}), 400
        except RoleConflict as exc:
            return jsonify({"error": str(exc)}), 409
        except (RoleRegistryError, RegistryError):
            app.logger.exception("Logical storage role creation failed")
            return jsonify({"error": "Unable to save this logical storage role."}), 503

    def manage_role_mount(operation, role_id):
        try:
            role = next((item for item in role_registry.list() if item["role_id"] == role_id), None)
            if role is None:
                return jsonify({"error": "Logical storage role was not found."}), 404
            registrations_by_uuid = {item["uuid"]: item for item in registry.list()}
            if role["uuid"] not in registrations_by_uuid:
                return jsonify({"error": "The role's backing drive is no longer registered."}), 409
            drive = next((item for item in provider() if item.get("uuid") == role["uuid"]), None)
            if operation == "role-mount" and drive is None:
                return jsonify({"error": "The role's backing drive is not connected."}), 409
            mountinfo = read_mountinfo()
            backing = verify_role_backing(role, drive, mountinfo)
            if operation == "role-mount" and not backing.get("verified"):
                return jsonify({
                    "error": "Backing storage is not verified; the logical role was not activated.",
                    "backing_storage": backing,
                }), 409
            if operation == "role-unmount":
                active_dependencies = dependency_registry.list(role_id=role_id, active_only=True)
                if active_dependencies:
                    return jsonify({
                        "error": "This role is still used by active services. Disable or safely detach each dependency before unmounting.",
                        "active_dependencies": active_dependencies,
                    }), 409
                current = role_mount_state(role, backing, mountinfo)
                if current.get("status") not in {"mounted-and-verified", "mounted-unverified-backing"}:
                    return jsonify({"error": "The logical role is not mounted at its exact stable path."}), 409
            operation_record = operation_journal.start(
                actor=session.get("username", "administrator"),
                capability="storage.mount" if operation == "role-mount" else "storage.unmount",
                operation="role.mount" if operation == "role-mount" else "role.unmount",
                target_type="role",
                target_id=role_id,
            )
            try:
                run_role_helper(operation, role)
            except (subprocess.CalledProcessError, OSError, subprocess.SubprocessError):
                operation_journal.finish(
                    operation_record["operation_id"], status="failed",
                    outcome="helper-failed", diagnostic="privileged-helper-failed",
                )
                raise
            # Re-read kernel mount state after the privileged helper returns.
            updated_mountinfo = read_mountinfo()
            updated_drive = next((item for item in provider() if item.get("uuid") == role["uuid"]), None)
            updated_backing = verify_role_backing(role, updated_drive, updated_mountinfo)
            state = role_mount_state(role, updated_backing, updated_mountinfo)
            if operation == "role-mount" and not state.get("verified"):
                app.logger.error("Role helper returned success but kernel mount verification failed for %s: backing=%r role_mount=%r", role_id, updated_backing, state)
                operation_journal.finish(operation_record["operation_id"], status="failed", outcome="postcondition-mismatch", diagnostic="role-mount-not-verified")
                return jsonify({"error": "The helper completed but the stable role mount could not be verified."}), 503
            if operation == "role-unmount" and state.get("status") != "not-mounted":
                app.logger.error("Role helper returned success but role remains mounted or ambiguous: %s", role_id)
                operation_journal.finish(operation_record["operation_id"], status="failed", outcome="postcondition-mismatch", diagnostic="role-unmount-not-verified")
                return jsonify({"error": "The role mount could not be confirmed unmounted."}), 503
            operation_journal.finish(operation_record["operation_id"], status="succeeded", outcome="verified")
            return jsonify({
                "role_id": role_id,
                "activation": state["status"],
                "mount_verified": bool(state.get("verified")),
                "service_path_ready": False,
                "service_consumption_enabled": False,
                "role_mount": state,
            })
        except OperationJournalError:
            app.logger.exception("Privileged operation journal failed during logical role operation")
            return jsonify({"error": "The operation audit journal is unavailable. Inspect the role mount state before retrying."}), 503
        except (RoleRegistryError, RegistryError, DependencyRegistryError):
            app.logger.exception("Logical role or dependency registry unavailable during mount operation")
            return jsonify({"error": "Logical storage role metadata is unavailable."}), 503
        except DriveDiscoveryError:
            return jsonify({"error": "Drive discovery is temporarily unavailable."}), 503
        except subprocess.CalledProcessError:
            app.logger.warning("Logical role helper refused %s", operation)
            return jsonify({"error": "The logical role helper failed. Inspect operation history and verify the mount state before retrying."}), 409
        except (OSError, subprocess.SubprocessError, RoleValidationError):
            app.logger.exception("Logical role storage helper failed")
            return jsonify({"error": "Logical role storage operation failed; no success was confirmed."}), 503

    @app.post("/api/roles/<role_id>/mount")
    @login_required
    @csrf_required
    @permission_required("storage.mount")
    def mount_storage_role(role_id):
        return manage_role_mount("role-mount", role_id)

    @app.post("/api/roles/<role_id>/unmount")
    @login_required
    @csrf_required
    @permission_required("storage.unmount")
    def unmount_storage_role(role_id):
        return manage_role_mount("role-unmount", role_id)

    def manage_share(operation):
        payload = request.get_json(silent=True)
        uuid = payload.get("uuid") if isinstance(payload, dict) else None
        if not isinstance(uuid, str) or not uuid.strip():
            return jsonify({"error": "A filesystem UUID is required."}), 400
        try:
            registration = next((item for item in registry.list() if item.get("uuid") == uuid), None)
            if not registration:
                return jsonify({"error": "Register this drive before managing its share."}), 404
            if operation == "add":
                drive = next((item for item in provider() if item.get("uuid") == uuid), None)
                if not drive:
                    return jsonify({"error": "That drive is not connected."}), 404
                if not drive.get("removable") or drive.get("filesystem") not in allowed_filesystems or drive.get("read_only") or drive.get("status") == "protected":
                    return jsonify({"error": "This drive is not eligible for a Samba share."}), 403
                expected = "/mnt/rbp-nas/" + registration.get("name", "")
                if drive.get("status") != "mounted" or drive.get("mountpoints") != [expected]:
                    return jsonify({"error": "Mount the drive at its managed path before sharing it."}), 409
            operation_record = operation_journal.start(
                actor=session.get("username", "administrator"),
                capability="shares.manage",
                operation="samba.share.enable" if operation == "add" else "samba.share.disable",
                target_type="filesystem",
                target_id=uuid,
            )
            try:
                run_samba_helper(operation, uuid, registration.get("name", ""))
            except (subprocess.CalledProcessError, OSError, subprocess.SubprocessError):
                operation_journal.finish(
                    operation_record["operation_id"], status="failed",
                    outcome="helper-failed", diagnostic="privileged-helper-failed",
                )
                raise
            operation_journal.finish(
                operation_record["operation_id"], status="succeeded", outcome="verified"
            )
            return jsonify({
                "share_enabled": operation == "add",
                "message": "Network share enabled." if operation == "add" else "Network share disabled.",
                "operation_id": operation_record["operation_id"],
            })
        except OperationJournalError:
            app.logger.exception("Privileged operation journal failed during Samba operation")
            return jsonify({"error": "The operation audit journal is unavailable. Inspect Samba state before retrying."}), 503
        except DriveDiscoveryError:
            return jsonify({"error": "Drive discovery is temporarily unavailable."}), 503
        except RegistryError:
            app.logger.exception("Samba registration lookup failed")
            return jsonify({"error": "Drive registrations are temporarily unavailable."}), 503
        except subprocess.CalledProcessError:
            app.logger.error("Samba helper failed during share operation")
            return jsonify({"error": "The Samba helper failed. Inspect operation history and verify the share state before retrying."}), 409
        except (OSError, subprocess.SubprocessError):
            app.logger.exception("Restricted Samba helper unavailable or failed")
            return jsonify({"error": "The restricted Samba helper is unavailable. No change was confirmed."}), 503

    @app.post("/api/shares/enable")
    @login_required
    @csrf_required
    @permission_required("shares.manage")
    def enable_share():
        return manage_share("add")

    @app.post("/api/shares/disable")
    @login_required
    @csrf_required
    @permission_required("shares.manage")
    def disable_share():
        return manage_share("remove")

    def manage_storage(operation):
        payload = request.get_json(silent=True)
        uuid = payload.get("uuid") if isinstance(payload, dict) else None
        if not isinstance(uuid, str) or not uuid.strip():
            return jsonify({"error": "A filesystem UUID is required."}), 400
        operation_record = None
        try:
            registration = next((item for item in registry.list() if item.get("uuid") == uuid), None)
            if not registration:
                return jsonify({"error": "Register this drive before managing it."}), 404
            drive = next((item for item in provider() if item.get("uuid") == uuid), None)
            if not drive:
                return jsonify({"error": "That drive is not connected."}), 404
            filesystem = drive.get("filesystem")
            if not drive.get("removable") or filesystem not in allowed_filesystems or drive.get("read_only"):
                return jsonify({"error": "This drive or filesystem is not eligible for managed storage."}), 403
            if drive.get("status") == "protected":
                return jsonify({"error": "Protected volumes cannot be managed."}), 403
            if operation == "mount" and (drive.get("status") != "unmounted" or drive.get("mountpoints")):
                return jsonify({"error": "Only an unmounted drive can be mounted."}), 409
            if operation == "unmount" and drive.get("status") != "mounted":
                return jsonify({"error": "Only a mounted drive can be unmounted."}), 409
            if operation == "unmount" and share_section(uuid) in managed_share_sections():
                return jsonify({"error": "Disable this drive's network share before unmounting it."}), 409

            # Persist the intent before invoking any privileged helper. If the
            # journal is unavailable, do not perform an unaudited host change.
            operation_record = operation_journal.start(
                actor=session.get("username", "administrator"),
                capability="storage." + operation,
                operation=operation,
                target_type="filesystem",
                target_id=uuid,
            )
            try:
                if operation == "unmount":
                    # Close only this UUID-derived share; unrelated SMB sessions remain untouched.
                    run_samba_helper("disconnect", uuid, registration.get("name", ""))
                run_storage_helper(operation, uuid, filesystem, registration.get("name", ""))
            except subprocess.CalledProcessError:
                operation_journal.finish(
                    operation_record["operation_id"], status="failed",
                    outcome="helper-failed", diagnostic="privileged-helper-failed",
                )
                raise
            except (OSError, subprocess.SubprocessError):
                operation_journal.finish(
                    operation_record["operation_id"], status="failed",
                    outcome="helper-failed", diagnostic="privileged-helper-unavailable-or-failed",
                )
                raise

            # A helper exit status is not proof of the resulting kernel state.
            # Re-discover by stable UUID and verify the exact managed mountpoint.
            try:
                updated_drive = next(
                    (item for item in provider() if item.get("uuid") == uuid), None
                )
            except DriveDiscoveryError:
                operation_journal.finish(
                    operation_record["operation_id"], status="failed",
                    outcome="discovery-failed", diagnostic="post-operation-discovery-failed",
                )
                app.logger.exception("Storage helper completed but post-operation discovery failed for UUID %s", uuid)
                return jsonify({
                    "error": "The storage helper returned, but the resulting device state could not be verified. Refresh before retrying."
                }), 503
            expected_mountpoint = "/mnt/rbp-nas/" + registration.get("name", "")
            verified = bool(updated_drive and updated_drive.get("filesystem") == filesystem)
            if operation == "mount":
                verified = verified and updated_drive.get("status") == "mounted" and updated_drive.get("mountpoints") == [expected_mountpoint]
            else:
                verified = verified and updated_drive.get("status") == "unmounted" and not updated_drive.get("mountpoints")
            if not verified:
                operation_journal.finish(
                    operation_record["operation_id"], status="failed",
                    outcome="postcondition-mismatch", diagnostic="requested-storage-state-not-verified",
                )
                app.logger.error(
                    "Storage helper returned success but postcondition failed for %s UUID %s: %r",
                    operation, uuid, updated_drive,
                )
                return jsonify({
                    "error": "The storage helper returned, but the requested storage state could not be verified. Refresh and inspect the drive before retrying."
                }), 503
            operation_journal.finish(
                operation_record["operation_id"], status="succeeded",
                outcome="verified", diagnostic=None,
            )
            return jsonify({
                "status": "mounted" if operation == "mount" else "unmounted",
                "message": "Drive mounted and verified." if operation == "mount" else "Drive unmounted and verified.",
                "operation_id": operation_record["operation_id"],
            })
        except DriveDiscoveryError:
            return jsonify({"error": "Drive discovery is temporarily unavailable."}), 503
        except RegistryError:
            app.logger.exception("Storage registration lookup failed")
            return jsonify({"error": "Drive registrations are temporarily unavailable."}), 503
        except OperationJournalError:
            app.logger.exception("Privileged operation audit journal failed")
            return jsonify({"error": "The operation audit journal is unavailable or could not be finalized. Inspect operation history and device state before retrying."}), 503
        except subprocess.CalledProcessError:
            # Helper diagnostics are retained only as a bounded failure class;
            # never reflect arbitrary stderr/stdout into the browser response.
            return jsonify({"error": "The storage helper failed. Inspect operation history and verify the device state before retrying."}), 409
        except (OSError, subprocess.SubprocessError):
            app.logger.exception("Restricted storage helper unavailable or failed")
            return jsonify({"error": "The restricted storage helper is unavailable. No change was confirmed."}), 503

    @app.post("/api/storage/mount")
    @login_required
    @csrf_required
    @permission_required("storage.mount")
    def mount_storage():
        return manage_storage("mount")

    @app.post("/api/storage/unmount")
    @login_required
    @csrf_required
    @permission_required("storage.unmount")
    def unmount_storage():
        return manage_storage("unmount")

    @app.get("/api/operations")
    @login_required
    @permission_required("system.read")
    def operation_history():
        try:
            limit_value = request.args.get("limit", "100")
            if not re.fullmatch(r"[0-9]{1,3}", limit_value) or not 1 <= int(limit_value) <= 200:
                return jsonify({"error": "History limit must be between 1 and 200."}), 400
            records = operation_journal.list(int(limit_value))
            return jsonify({"operations": records})
        except OperationJournalError:
            app.logger.exception("Unable to read privileged operation history")
            return jsonify({"error": "Privileged operation history is temporarily unavailable."}), 503

    @app.get("/")
    def frontend_index():
        root = app.config["NAS_FRONTEND_DIST"]
        index_path = safe_join(root, "index.html")
        if not index_path or not os.path.isfile(index_path):
            return jsonify({"error": "Frontend build is missing. Build the frontend before starting RBP-NAS."}), 503
        return send_from_directory(root, "index.html")

    @app.get("/<path:filename>")
    def frontend_files(filename):
        if filename == "api" or filename.startswith("api/"):
            abort(404)
        root = app.config["NAS_FRONTEND_DIST"]
        candidate = safe_join(root, filename)
        if candidate and os.path.isfile(candidate):
            return send_from_directory(root, filename)
        if "." in Path(filename).name:
            abort(404)
        index_path = safe_join(root, "index.html")
        if not index_path or not os.path.isfile(index_path):
            abort(404)
        return send_from_directory(root, "index.html")

    return app
