from flask import Flask, jsonify

from .services.drives import DriveDiscoveryError, discover_drives


def create_app(drive_provider=None):
    app = Flask(__name__)
    provider = drive_provider or discover_drives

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

    return app
