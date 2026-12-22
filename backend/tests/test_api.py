from app import create_app
from app.services.drives import DriveDiscoveryError


def test_health_endpoint():
    response = create_app().test_client().get("/api/health")
    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"


def test_drives_endpoint_returns_inventory():
    app = create_app(drive_provider=lambda: [{"uuid": "abc", "status": "unmounted"}])
    response = app.test_client().get("/api/drives")
    assert response.status_code == 200
    assert response.get_json()["drives"][0]["uuid"] == "abc"


def test_drives_endpoint_hides_internal_error_details():
    def fail():
        raise DriveDiscoveryError("internal command detail")
    response = create_app(drive_provider=fail).test_client().get("/api/drives")
    assert response.status_code == 503
    assert "internal command detail" not in response.get_data(as_text=True)
