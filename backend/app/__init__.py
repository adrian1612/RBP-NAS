import hmac
import os
import secrets
from datetime import timedelta
from functools import wraps

from flask import Flask, jsonify, request, session
from .services.drives import DriveDiscoveryError, discover_drives
from .services.registry import (
    DriveRegistry,
    RegistrationConflict,
    RegistrationValidationError,
    RegistryError,
)


def create_app(drive_provider=None, registry_path=None, config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("NAS_SECRET_KEY") or secrets.token_hex(32),
        NAS_ADMIN_PASSWORD=os.environ.get("NAS_ADMIN_PASSWORD"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=os.environ.get("NAS_COOKIE_SECURE", "").lower() in ("1", "true", "yes"),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=16 * 1024,
    )
    if config:
        app.config.update(config)

    provider = drive_provider or discover_drives
    registry = DriveRegistry(registry_path or os.path.join(app.instance_path, "registrations.json"))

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

    @app.get("/api/session")
    def session_status():
        return jsonify({
            "authenticated": bool(session.get("authenticated")),
            "csrfToken": csrf_token(),
        })

    @app.post("/api/login")
    @csrf_required
    def login():
        configured_password = app.config.get("NAS_ADMIN_PASSWORD")
        if not configured_password:
            return jsonify({"error": "NAS_ADMIN_PASSWORD is not configured on the server."}), 503
        payload = request.get_json(silent=True)
        password = payload.get("password") if isinstance(payload, dict) else None
        if not isinstance(password, str) or not hmac.compare_digest(password, configured_password):
            return jsonify({"error": "Incorrect password."}), 401
        session.clear()
        session["authenticated"] = True
        session["csrf_token"] = secrets.token_urlsafe(32)
        session.permanent = True
        return jsonify({"authenticated": True, "csrfToken": session["csrf_token"]})

    @app.post("/api/logout")
    @login_required
    @csrf_required
    def logout():
        session.clear()
        return jsonify({"authenticated": False})

    @app.get("/api/drives")
    @login_required
    def drives():
        try:
            return jsonify({"drives": provider()})
        except DriveDiscoveryError as exc:
            app.logger.warning("Drive discovery failed: %s", exc)
            return jsonify({"error": "Drive discovery is temporarily unavailable."}), 503

    @app.get("/api/registrations")
    @login_required
    def registrations():
        try:
            return jsonify({"registrations": registry.list()})
        except RegistryError:
            app.logger.exception("Drive registration list failed")
            return jsonify({"error": "Drive registrations are temporarily unavailable."}), 503

    @app.post("/api/registrations")
    @login_required
    @csrf_required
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
            if not drive.get("filesystem"):
                return jsonify({"error": "This partition has no recognized filesystem."}), 400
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

    return app
