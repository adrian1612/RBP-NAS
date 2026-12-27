import pytest

from app import create_app
from app.services.archive import ArchiveError
from app.services.roles import StorageRoleRegistry


MAPPING = {
    "role_id": "family-photos",
    "source": "Homelab/sync/family-photos",
    "destination": "Homelab/archive/family-photos",
}


def _archive_client(tmp_path, monkeypatch, preflight=None):
    state = tmp_path / "state"
    state.mkdir(mode=0o750)
    state.chmod(0o750)
    role_path = tmp_path / "storage-roles.json"
    StorageRoleRegistry(role_path).create(
        role_id="family-photos", name="Family Photos", uuid="TEST-UUID",
        filesystem="ntfs", dataset="Homelab",
    )
    app = create_app(
        registry_path=tmp_path / "registrations.json",
        role_registry_path=role_path,
        config={
            "TESTING": True,
            "NAS_ADMIN_PASSWORD": "test-password",
            "SECRET_KEY": "test-secret",
            "NAS_ARCHIVE_CONFIG_PATH": str(state / "archive.json"),
            "NAS_MOUNTINFO_PATH": str(tmp_path / "mountinfo"),
        },
    )
    if preflight is not None:
        from app.services import archive as archive_worker
        monkeypatch.setattr(archive_worker, "preflight_archive_mappings", preflight)
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    login = client.post("/api/login", json={"password": "test-password"},
                        headers={"X-CSRF-Token": csrf})
    assert login.status_code == 200
    return client, login.get_json()["csrfToken"], state


def test_archive_mapping_preview_and_confirmation_save_private_config(tmp_path, monkeypatch):
    def preflight(mappings, *_args, **_kwargs):
        return {"status": "ready", "mappings": [{"role_id": mappings[0]["role_id"], "status": "ready"}]}
    client, csrf, state = _archive_client(tmp_path, monkeypatch, preflight)
    preview = client.post(
        "/api/integrations/archive/preview", json={"mappings": [MAPPING]},
        headers={"X-CSRF-Token": csrf},
    )
    assert preview.status_code == 200
    body = preview.get_json()
    assert body["scheduler_enabled"] is False
    assert body["preflight"]["status"] == "ready"
    assert not (state / "archive.json").exists()

    confirmed = client.post(
        "/api/integrations/archive/confirm", json={"preview_id": body["preview_id"]},
        headers={"X-CSRF-Token": csrf},
    )
    assert confirmed.status_code == 200
    assert confirmed.get_json()["saved"] is True
    assert confirmed.get_json()["scheduler_enabled"] is False
    assert (state / "archive.json").stat().st_mode & 0o777 == 0o600
    configured = client.get("/api/integrations/archive")
    assert configured.status_code == 200
    assert configured.get_json()["mappings"] == [MAPPING]


def test_archive_mapping_confirmation_requires_matching_preview(tmp_path, monkeypatch):
    client, csrf, state = _archive_client(tmp_path, monkeypatch, lambda *_a, **_k: {"status": "ready", "mappings": []})
    response = client.post(
        "/api/integrations/archive/confirm", json={"preview_id": "not-a-preview"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 409
    assert not (state / "archive.json").exists()


def test_archive_mapping_preview_fails_closed_on_permission_preflight(tmp_path, monkeypatch):
    def denied(*_args, **_kwargs):
        raise ArchiveError("The archive service account cannot write to the destination.")
    client, csrf, state = _archive_client(tmp_path, monkeypatch, denied)
    response = client.post(
        "/api/integrations/archive/preview", json={"mappings": [MAPPING]},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 409
    assert response.get_json()["ready"] is False
    assert not (state / "archive.json").exists()


def test_archive_mapping_changes_require_csrf_and_admin_capability(tmp_path, monkeypatch):
    client, _, _ = _archive_client(tmp_path, monkeypatch, lambda *_a, **_k: {"status": "ready", "mappings": []})
    response = client.post("/api/integrations/archive/preview", json={"mappings": [MAPPING]})
    assert response.status_code == 403


def test_archive_mapping_management_is_denied_to_operator_role(tmp_path, monkeypatch):
    client, csrf, _ = _archive_client(
        tmp_path, monkeypatch,
        lambda *_a, **_k: {"status": "ready", "mappings": []},
    )
    with client.session_transaction() as session:
        session["role"] = "operator"
    response = client.post(
        "/api/integrations/archive/preview", json={"mappings": [MAPPING]},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 403
    assert response.get_json()["required_permission"] == "archive.manage"
