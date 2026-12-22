import os
from flask import Flask, jsonify, request
from .services.drives import DriveDiscoveryError, discover_drives
from .services.registry import DriveRegistry, RegistrationConflict, RegistrationValidationError, RegistryError

def create_app(drive_provider=None, registry_path=None):
    app = Flask(__name__)
    provider = drive_provider or discover_drives
    registry = DriveRegistry(registry_path or os.path.join(app.instance_path, "registrations.json"))

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok", "service": "rbp-nas-api"})

    @app.get("/api/drives")
    def drives():
        try:
            return jsonify({"drives": provider()})
        except DriveDiscoveryError as exc:
            app.logger.warning("Drive discovery failed: %s", exc)
            return jsonify({"error": "Drive discovery is temporarily unavailable."}), 503

    @app.get("/api/registrations")
    def registrations():
        try:
            return jsonify({"registrations": registry.list()})
        except RegistryError:
            app.logger.exception("Drive registration list failed")
            return jsonify({"error": "Drive registrations are temporarily unavailable."}), 503

    @app.post("/api/registrations")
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
