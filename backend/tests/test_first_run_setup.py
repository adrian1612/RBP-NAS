import os
import stat

import pytest

from app import create_app


def test_first_run_setup_persists_salted_hash_and_authenticates(tmp_path):
    auth_file = tmp_path / "state" / "auth.json"
    auth_file.parent.mkdir(mode=0o750)
    app = create_app(drive_provider=lambda: [], config={
        "TESTING": True, "SECRET_KEY": "test-secret",
        "NAS_ADMIN_PASSWORD": None, "NAS_AUTH_FILE": str(auth_file),
    })
    client = app.test_client()
    session = client.get("/api/session").get_json()
    assert session["setupRequired"] is True
    response = client.post("/api/setup", json={
        "password": "correct horse battery",
        "confirmation": "correct horse battery",
    }, headers={"X-CSRF-Token": session["csrfToken"]})
    assert response.status_code == 200
    assert response.get_json()["authenticated"] is True
    assert auth_file.is_file()
    assert stat.S_IMODE(auth_file.stat().st_mode) == 0o600
    assert "correct horse battery" not in auth_file.read_text()
    assert client.get("/api/drives").status_code == 200


def test_first_run_setup_requires_csrf(tmp_path):
    auth_file = tmp_path / "state" / "auth.json"
    auth_file.parent.mkdir()
    client = create_app(config={
        "TESTING": True, "SECRET_KEY": "test-secret",
        "NAS_ADMIN_PASSWORD": None, "NAS_AUTH_FILE": str(auth_file),
    }).test_client()
    response = client.post("/api/setup", json={
        "password": "correct horse battery", "confirmation": "correct horse battery",
    })
    assert response.status_code == 403
    assert not auth_file.exists()


@pytest.mark.parametrize("password,confirmation,expected", [
    ("short", "short", 400),
    ("correct horse battery", "different password", 400),
])
def test_first_run_setup_rejects_weak_or_mismatched_password(tmp_path, password, confirmation, expected):
    auth_file = tmp_path / "state" / "auth.json"
    auth_file.parent.mkdir()
    client = create_app(config={
        "TESTING": True, "SECRET_KEY": "test-secret",
        "NAS_ADMIN_PASSWORD": None, "NAS_AUTH_FILE": str(auth_file),
    }).test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    response = client.post("/api/setup", json={"password": password, "confirmation": confirmation},
                           headers={"X-CSRF-Token": csrf})
    assert response.status_code == expected
    assert not auth_file.exists()


def test_first_run_setup_is_one_time_and_login_uses_hash(tmp_path):
    auth_file = tmp_path / "state" / "auth.json"
    auth_file.parent.mkdir()
    client = create_app(config={
        "TESTING": True, "SECRET_KEY": "test-secret",
        "NAS_ADMIN_PASSWORD": None, "NAS_AUTH_FILE": str(auth_file),
    }).test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    password = "a sufficiently long password"
    assert client.post("/api/setup", json={"password": password, "confirmation": password},
                       headers={"X-CSRF-Token": csrf}).status_code == 200
    csrf = client.get("/api/session").get_json()["csrfToken"]
    assert client.post("/api/setup", json={"password": password, "confirmation": password},
                       headers={"X-CSRF-Token": csrf}).status_code == 409
    client.post("/api/logout", headers={"X-CSRF-Token": csrf})
    csrf = client.get("/api/session").get_json()["csrfToken"]
    assert client.post("/api/login", json={"password": "wrong password"},
                       headers={"X-CSRF-Token": csrf}).status_code == 401
    assert client.post("/api/login", json={"password": password},
                       headers={"X-CSRF-Token": csrf}).status_code == 200


def test_corrupt_existing_credential_store_cannot_be_reinitialized(tmp_path):
    auth_file = tmp_path / "state" / "auth.json"
    auth_file.parent.mkdir()
    auth_file.write_text("not-json")
    auth_file.chmod(0o600)
    client = create_app(config={
        "TESTING": True, "SECRET_KEY": "test-secret",
        "NAS_ADMIN_PASSWORD": None, "NAS_AUTH_FILE": str(auth_file),
    }).test_client()
    session = client.get("/api/session").get_json()
    assert session["setupRequired"] is False
    response = client.post("/api/setup", json={
        "password": "correct horse battery", "confirmation": "correct horse battery",
    }, headers={"X-CSRF-Token": session["csrfToken"]})
    assert response.status_code == 409
    csrf = client.get("/api/session").get_json()["csrfToken"]
    login = client.post("/api/login", json={"password": "correct horse battery"},
                        headers={"X-CSRF-Token": csrf})
    assert login.status_code == 503
    assert auth_file.read_text() == "not-json"
