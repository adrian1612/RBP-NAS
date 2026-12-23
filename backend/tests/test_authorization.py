import pytest

from app import create_app
from app.authorization import ROLE_PERMISSIONS, permissions_for_role


def _client(tmp_path):
    app = create_app(
        drive_provider=lambda: [],
        registry_path=tmp_path / "registrations.json",
        role_registry_path=tmp_path / "roles.json",
        config={
            "TESTING": True,
            "NAS_ADMIN_PASSWORD": "test-password",
            "SECRET_KEY": "test-secret",
        },
    )
    return app, app.test_client()


def test_permission_profiles_are_immutable_and_unknown_roles_fail_closed():
    assert "storage.mount" in permissions_for_role("administrator")
    assert "storage.mount" in permissions_for_role("operator")
    assert "storage.mount" not in permissions_for_role("read-only")
    assert "users.manage" not in permissions_for_role("operator")
    assert "users.manage" in permissions_for_role("administrator")
    assert permissions_for_role("unknown") == frozenset()
    with pytest.raises(AttributeError):
        ROLE_PERMISSIONS["administrator"].add("arbitrary.root")


def test_session_exposes_administrator_role_and_capabilities(tmp_path):
    _, client = _client(tmp_path)
    csrf = client.get("/api/session").get_json()["csrfToken"]
    response = client.post(
        "/api/login",
        json={"password": "test-password"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    session_data = client.get("/api/session").get_json()
    assert session_data["role"] == "administrator"
    assert "storage.mount" in session_data["permissions"]
    assert "shares.manage" in session_data["permissions"]


def test_read_only_session_cannot_register_drive_or_invoke_privileged_helper(tmp_path):
    calls = []
    app = create_app(
        registry_path=tmp_path / "registrations.json",
        role_registry_path=tmp_path / "roles.json",
        storage_runner=lambda *args: calls.append(args),
        config={"TESTING": True, "SECRET_KEY": "test-secret"},
    )
    client = app.test_client()
    with client.session_transaction() as state:
        state["authenticated"] = True
        state["role"] = "read-only"
        state["csrf_token"] = "csrf-test"

    register = client.post(
        "/api/registrations",
        json={"uuid": "usb-uuid", "name": "USB"},
        headers={"X-CSRF-Token": "csrf-test"},
    )
    mount = client.post(
        "/api/storage/mount",
        json={"uuid": "usb-uuid"},
        headers={"X-CSRF-Token": "csrf-test"},
    )
    assert register.status_code == 403
    assert register.get_json()["required_permission"] == "storage.register"
    assert mount.status_code == 403
    assert mount.get_json()["required_permission"] == "storage.mount"
    assert calls == []


def test_authenticated_session_with_invalid_role_fails_closed(tmp_path):
    _, client = _client(tmp_path)
    with client.session_transaction() as state:
        state["authenticated"] = True
        state["role"] = ["root"]
    response = client.get("/api/drives")
    assert response.status_code == 403
    assert response.get_json()["required_permission"] == "storage.read"


def test_unauthenticated_request_is_rejected_before_permission_check(tmp_path):
    _, client = _client(tmp_path)
    response = client.post("/api/storage/mount", json={"uuid": "usb-uuid"})
    assert response.status_code == 401


def test_legacy_authenticated_session_without_role_keeps_single_admin_compatibility(tmp_path):
    _, client = _client(tmp_path)
    with client.session_transaction() as state:
        state["authenticated"] = True
    response = client.get("/api/drives")
    assert response.status_code == 200
