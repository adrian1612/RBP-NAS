import pytest

from app import create_app

USB = {
    "name": "sdb1", "path": "/dev/sdb1", "size_bytes": 100000,
    "filesystem": "ntfs", "label": "USB", "uuid": "usb-uuid",
    "mountpoints": [], "major_minor": "8:17", "transport": "usb", "removable": True,
    "read_only": False, "model": "Ultra", "serial": "test", "status": "unmounted",
}


@pytest.fixture
def role_client(tmp_path):
    app = create_app(
        drive_provider=lambda: [USB],
        registry_path=tmp_path / "registrations.json",
        role_registry_path=tmp_path / "roles.json",
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret"},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    return client, csrf


def test_roles_require_authentication(tmp_path):
    app = create_app(role_registry_path=tmp_path / "roles.json")
    assert app.test_client().get("/api/roles").status_code == 401


def test_create_role_requires_registered_drive(role_client):
    client, csrf = role_client
    response = client.post("/api/roles", json={
        "role_id": "family-photos", "name": "Family Photos",
        "uuid": "not-registered", "dataset": "Photos",
    }, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 404


def test_role_assignment_refuses_disconnected_drive(tmp_path):
    app = create_app(
        drive_provider=lambda: [],
        registry_path=tmp_path / "registrations.json",
        role_registry_path=tmp_path / "roles.json",
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret"},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    # Seed a valid registration using the normal API before simulating removal.
    app.config["TESTING"] = True
    from app.services.registry import DriveRegistry
    DriveRegistry(tmp_path / "registrations.json").register(USB, "Spare USB")
    response = client.post("/api/roles", json={
        "role_id": "backup", "name": "Backup", "uuid": "usb-uuid",
    }, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 409
    assert "not currently connected" in response.get_json()["error"]


def test_create_and_list_role_is_metadata_only(role_client, tmp_path):
    client, csrf = role_client
    registered = client.post("/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
                             headers={"X-CSRF-Token": csrf})
    assert registered.status_code == 201
    created = client.post("/api/roles", json={
        "role_id": "family-photos", "name": "Family Photos",
        "uuid": "usb-uuid", "dataset": "Homelab/sync/family-photos",
    }, headers={"X-CSRF-Token": csrf})
    assert created.status_code == 201
    payload = created.get_json()
    assert payload["activation"] == "metadata-only"
    assert payload["role"]["service_path"] == "/mnt/rbp-nas/roles/family-photos"
    assert not (tmp_path / "mnt" / "rbp-nas" / "roles" / "family-photos").exists()

    listed = client.get("/api/roles")
    role = listed.get_json()["roles"][0]
    assert role["drive_connected"] is True
    assert role["drive_registered"] is True
    assert role["current_mountpoints"] == []
    assert role["activation"] == "backing-verified-only"
    assert role["backing_storage"]["verified"] is False
    assert role["backing_storage"]["status"] == "unmounted"
    assert role["backing_storage"]["service_path_ready"] is False


def test_role_creation_requires_csrf(role_client):
    client, _ = role_client
    assert client.post("/api/roles", json={
        "role_id": "backup", "name": "Backup", "uuid": "usb-uuid",
    }).status_code == 403


@pytest.mark.parametrize("role_id,dataset", [
    ("Family-Photos", "Photos"), ("safe", "../etc"),
])
def test_invalid_role_payload_rejected(role_client, role_id, dataset):
    client, csrf = role_client
    client.post("/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
                headers={"X-CSRF-Token": csrf})
    response = client.post("/api/roles", json={
        "role_id": role_id, "name": "Role", "uuid": "usb-uuid", "dataset": dataset,
    }, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 400
