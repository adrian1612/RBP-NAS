import subprocess

from app import create_app

USB = {
    "name": "sdb1", "path": "/dev/sdb1", "size_bytes": 100000,
    "filesystem": "ntfs", "label": "USB", "uuid": "usb-uuid",
    "mountpoints": [], "transport": "usb", "removable": True,
    "read_only": False, "model": "Ultra", "serial": "test", "status": "unmounted",
}


def authenticated_client(app):
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    login = client.post(
        "/api/login", json={"password": "test-password"},
        headers={"X-CSRF-Token": csrf},
    )
    assert login.status_code == 200
    return client, login.get_json()["csrfToken"]


def test_operation_history_requires_authentication(tmp_path):
    app = create_app(
        registry_path=tmp_path / "registry.json",
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test"},
    )
    assert app.test_client().get("/api/operations").status_code == 401


def test_storage_mount_writes_successful_audit_record(tmp_path):
    drive = dict(USB)

    def storage_runner(*args):
        drive.update(status="mounted", mountpoints=["/mnt/rbp-nas/Spare USB"])

    app = create_app(
        drive_provider=lambda: [dict(drive)],
        registry_path=tmp_path / "registry.json",
        storage_runner=storage_runner,
        config={
            "TESTING": True, "NAS_ADMIN_PASSWORD": "test-password",
            "SECRET_KEY": "test", "NAS_OPERATION_JOURNAL_PATH": str(tmp_path / "operations.json"),
        },
    )
    client, csrf = authenticated_client(app)
    assert client.post(
        "/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
        headers={"X-CSRF-Token": csrf},
    ).status_code == 201
    response = client.post(
        "/api/storage/mount", json={"uuid": "usb-uuid"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    operation_id = response.get_json()["operation_id"]
    history = client.get("/api/operations").get_json()["operations"]
    assert len(history) == 1
    assert history[0]["operation_id"] == operation_id
    assert history[0]["actor"] == "administrator"
    assert history[0]["capability"] == "storage.mount"
    assert history[0]["target_type"] == "filesystem"
    assert history[0]["target_id"] == "usb-uuid"
    assert history[0]["status"] == "succeeded"
    assert history[0]["outcome"] == "verified"


def test_storage_helper_failure_is_audited_without_helper_output(tmp_path):
    app = create_app(
        drive_provider=lambda: [dict(USB)],
        registry_path=tmp_path / "registry.json",
        storage_runner=lambda *args: (_ for _ in ()).throw(
            subprocess.CalledProcessError(1, args, stderr="password=do-not-log")
        ),
        config={
            "TESTING": True, "NAS_ADMIN_PASSWORD": "test-password",
            "SECRET_KEY": "test", "NAS_OPERATION_JOURNAL_PATH": str(tmp_path / "operations.json"),
        },
    )
    client, csrf = authenticated_client(app)
    assert client.post(
        "/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
        headers={"X-CSRF-Token": csrf},
    ).status_code == 201
    response = client.post(
        "/api/storage/mount", json={"uuid": "usb-uuid"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 409
    assert "do-not-log" not in response.get_data(as_text=True)
    assert "password=" not in response.get_data(as_text=True)
    history = client.get("/api/operations").get_json()["operations"]
    assert history[0]["status"] == "failed"
    assert history[0]["outcome"] == "helper-failed"
    raw = (tmp_path / "operations.json").read_text(encoding="utf-8")
    assert "do-not-log" not in raw
    assert "password=" not in raw


def test_operation_history_rejects_invalid_limit(tmp_path):
    app = create_app(
        registry_path=tmp_path / "registry.json",
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test"},
    )
    client, _ = authenticated_client(app)
    assert client.get("/api/operations?limit=0").status_code == 400
    assert client.get("/api/operations?limit=201").status_code == 400
    assert client.get("/api/operations?limit=abc").status_code == 400


def test_storage_action_fails_closed_when_audit_journal_is_corrupt(tmp_path):
    journal = tmp_path / "operations.json"
    journal.write_text("{broken", encoding="utf-8")
    calls = []
    app = create_app(
        drive_provider=lambda: [dict(USB)],
        registry_path=tmp_path / "registry.json",
        storage_runner=lambda *args: calls.append(args),
        config={
            "TESTING": True, "NAS_ADMIN_PASSWORD": "test-password",
            "SECRET_KEY": "test", "NAS_OPERATION_JOURNAL_PATH": str(journal),
        },
    )
    client, csrf = authenticated_client(app)
    assert client.post(
        "/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
        headers={"X-CSRF-Token": csrf},
    ).status_code == 201
    response = client.post(
        "/api/storage/mount", json={"uuid": "usb-uuid"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 503
    assert calls == []
