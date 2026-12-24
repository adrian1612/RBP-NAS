import pytest

from app import create_app
from app.services.dependencies import ServiceDependencyRegistry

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
    assert role["activation"] == "not-mounted"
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


def _seed_role(client, csrf):
    registered = client.post(
        "/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
        headers={"X-CSRF-Token": csrf},
    )
    assert registered.status_code == 201
    created = client.post(
        "/api/roles",
        json={"role_id": "family-photos", "name": "Family Photos", "uuid": "usb-uuid", "dataset": "Photos"},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 201


def _mountinfo_line(mount_id, major_minor, mountpoint):
    escaped = str(mountpoint).replace(" ", "\\040")
    return f"{mount_id} 25 {major_minor} / {escaped} rw,relatime - ntfs /dev/sdb1 rw"


def test_role_mount_api_requires_authentication_and_csrf(tmp_path, role_client):
    app = create_app(role_registry_path=tmp_path / "roles.json")
    client = app.test_client()
    assert client.post("/api/roles/family-photos/mount").status_code == 401

    client, csrf = role_client
    assert client.post("/api/roles/family-photos/mount").status_code == 403


def test_role_mount_api_activates_only_verified_backing_and_reports_live_state(tmp_path):
    backing = tmp_path / "backing"
    (backing / "Photos").mkdir(parents=True)
    mountinfo_path = tmp_path / "mountinfo"
    mountinfo_path.write_text(_mountinfo_line(40, "8:17", backing) + "\n", encoding="utf-8")
    state = dict(USB)
    role_path = "/mnt/rbp-nas/roles/family-photos"
    calls = []

    def provider():
        return [dict(state)]

    def role_runner(operation, role_id, uuid, filesystem, dataset):
        calls.append(operation)
        lines = mountinfo_path.read_text(encoding="utf-8").splitlines()
        if operation == "role-mount":
            lines.append(_mountinfo_line(41, "8:17", role_path))
            state["mountpoints"] = [str(backing), role_path]
        else:
            lines = [line for line in lines if f" {role_path} " not in line]
            state["mountpoints"] = [str(backing)]
        mountinfo_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    app = create_app(
        drive_provider=provider,
        registry_path=tmp_path / "registrations.json",
        role_registry_path=tmp_path / "roles.json",
        role_runner=role_runner,
        config={
            "TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret",
            "NAS_MOUNTINFO_PATH": str(mountinfo_path),
        },
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    _seed_role(client, csrf)

    state["status"] = "mounted"
    state["mountpoints"] = [str(backing)]
    mounted = client.post("/api/roles/family-photos/mount", headers={"X-CSRF-Token": csrf})
    assert mounted.status_code == 200
    assert mounted.get_json()["mount_verified"] is True
    assert mounted.get_json()["service_path_ready"] is False
    assert mounted.get_json()["service_consumption_enabled"] is False
    assert mounted.get_json()["activation"] == "mounted-and-verified"
    listed = client.get("/api/roles").get_json()["roles"][0]
    assert listed["role_mount"]["verified"] is True
    assert listed["backing_storage"]["service_path_ready"] is False
    assert listed["role_mount"]["service_path_mounted_verified"] is True
    assert listed["role_mount"]["service_consumption_enabled"] is False
    assert calls == ["role-mount"]

    unmounted = client.post("/api/roles/family-photos/unmount", headers={"X-CSRF-Token": csrf})
    assert unmounted.status_code == 200
    assert unmounted.get_json()["service_path_ready"] is False
    assert unmounted.get_json()["activation"] == "not-mounted"
    assert calls == ["role-mount", "role-unmount"]
    history = client.get("/api/operations").get_json()["operations"]
    assert [item["operation"] for item in history] == ["role.unmount", "role.mount"]
    assert all(item["status"] == "succeeded" and item["outcome"] == "verified" for item in history)
    assert all(item["target_type"] == "role" and item["target_id"] == "family-photos" for item in history)


def test_role_mount_api_refuses_unverified_backing_without_calling_helper(tmp_path):
    calls = []
    app = create_app(
        drive_provider=lambda: [USB],
        registry_path=tmp_path / "registrations.json",
        role_registry_path=tmp_path / "roles.json",
        role_runner=lambda *args: calls.append(args),
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret",
                "NAS_MOUNTINFO_PATH": str(tmp_path / "missing-mountinfo")},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    _seed_role(client, csrf)
    response = client.post("/api/roles/family-photos/mount", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 503
    assert calls == []


def test_role_unmount_api_allows_cleanup_after_backing_drive_disappears(tmp_path):
    backing = tmp_path / "backing"
    (backing / "Photos").mkdir(parents=True)
    mountinfo_path = tmp_path / "mountinfo"
    role_path = "/mnt/rbp-nas/roles/family-photos"
    mountinfo_path.write_text(
        _mountinfo_line(40, "8:17", backing) + "\n" + _mountinfo_line(41, "8:17", role_path) + "\n",
        encoding="utf-8",
    )
    connected = {"value": True}
    calls = []

    def provider():
        return [dict(USB)] if connected["value"] else []

    def role_runner(operation, role_id, uuid, filesystem, dataset):
        calls.append(operation)
        mountinfo_path.write_text(_mountinfo_line(40, "8:17", backing) + "\n", encoding="utf-8")

    app = create_app(
        drive_provider=provider,
        registry_path=tmp_path / "registrations.json",
        role_registry_path=tmp_path / "roles.json",
        role_runner=role_runner,
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret",
                "NAS_MOUNTINFO_PATH": str(mountinfo_path)},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    _seed_role(client, csrf)
    connected["value"] = False
    response = client.post("/api/roles/family-photos/unmount", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["activation"] == "not-mounted"
    assert response.get_json()["service_path_ready"] is False
    assert calls == ["role-unmount"]



def test_role_unmount_is_blocked_by_active_service_dependency(tmp_path):
    backing = tmp_path / "backing"
    (backing / "Photos").mkdir(parents=True)
    mountinfo_path = tmp_path / "mountinfo"
    role_path = "/mnt/rbp-nas/roles/family-photos"
    mountinfo_path.write_text(
        _mountinfo_line(40, "8:17", backing) + "\\n" + _mountinfo_line(41, "8:17", role_path) + "\\n",
        encoding="utf-8",
    )
    calls = []
    app = create_app(
        drive_provider=lambda: [dict(USB)],
        registry_path=tmp_path / "registrations.json",
        role_registry_path=tmp_path / "roles.json",
        role_runner=lambda *args: calls.append(args),
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret",
                "NAS_MOUNTINFO_PATH": str(mountinfo_path)},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    _seed_role(client, csrf)
    ServiceDependencyRegistry(tmp_path / "service-dependencies.json").put(
        dependency_id="syncthing:family-photos", role_id="family-photos",
        service="syncthing", target_id="folder-family-photos",
    )

    listed = client.get("/api/roles").get_json()["roles"][0]
    assert listed["dependency_count"] == 1
    assert listed["active_dependencies"][0]["service"] == "syncthing"

    response = client.post("/api/roles/family-photos/unmount", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 409
    assert "active services" in response.get_json()["error"]
    assert response.get_json()["active_dependencies"][0]["target_id"] == "folder-family-photos"
    assert calls == []



def test_syncthing_discovery_requires_authentication(tmp_path):
    app = create_app(config={"TESTING": True}, role_registry_path=tmp_path / "roles.json")
    assert app.test_client().get("/api/integrations/syncthing").status_code == 401


def test_syncthing_discovery_reports_unconfigured_without_mutating_services(tmp_path):
    app = create_app(
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret"},
        role_registry_path=tmp_path / "roles.json",
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    client.post("/api/login", json={"password": "test-password"}, headers={"X-CSRF-Token": csrf})
    response = client.get("/api/integrations/syncthing")
    assert response.status_code == 200
    assert response.get_json()["status"] == "not-configured"
    assert response.get_json()["service_control_enabled"] is False
    assert response.get_json()["configuration_mutated"] is False


def test_syncthing_discovery_api_returns_folder_metadata_only(tmp_path):
    config_path = tmp_path / "syncthing.xml"
    config_path.write_text(
        '<configuration><folder id="family-photos" label="Family Photos" '
        'path="/mnt/rbp-nas/roles/family-photos/Photos" type="sendreceive">'
        '<paused>false</paused></folder><gui><apikey>secret-value</apikey></gui></configuration>',
        encoding="utf-8",
    )
    config_path.chmod(0o600)
    app = create_app(
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret",
                "NAS_SYNCTHING_CONFIG_PATH": str(config_path)},
        role_registry_path=tmp_path / "roles.json",
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    response = client.get("/api/integrations/syncthing")
    assert response.status_code == 200
    folder = response.get_json()["folders"][0]
    assert folder["folder_id"] == "family-photos"
    assert folder["role_mapping_candidate"] is None
    assert "secret-value" not in response.get_data(as_text=True)
    assert response.get_json()["service_control_enabled"] is False
