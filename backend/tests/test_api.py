import pytest

from app import create_app
from app.services.drives import DriveDiscoveryError

USB = {"name":"sdb1","path":"/dev/sdb1","size_bytes":100000,"filesystem":"ntfs",
       "label":"USB","uuid":"usb-uuid","mountpoints":[],"transport":"usb",
       "removable":True,"read_only":False,"model":"Ultra","serial":"test","status":"unmounted"}


@pytest.fixture
def client(tmp_path):
    app = create_app(
        drive_provider=lambda: [USB],
        registry_path=tmp_path / "registry.json",
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret"},
    )
    client = app.test_client()
    session_response = client.get("/api/session")
    csrf = session_response.get_json()["csrfToken"]
    login = client.post("/api/login", json={"password": "test-password"}, headers={"X-CSRF-Token": csrf})
    assert login.status_code == 200
    return client, login.get_json()["csrfToken"]


def test_health_endpoint():
    response = create_app().test_client().get("/api/health")
    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"


def test_session_starts_unauthenticated():
    response = create_app().test_client().get("/api/session")
    assert response.status_code == 200
    assert response.get_json()["authenticated"] is False
    assert response.get_json()["csrfToken"]


def test_api_requires_login():
    client = create_app().test_client()
    assert client.get("/api/drives").status_code == 401
    assert client.get("/api/registrations").status_code == 401


def test_login_rejects_wrong_password():
    client = create_app(config={"TESTING": True, "NAS_ADMIN_PASSWORD": "correct", "SECRET_KEY": "test"}).test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    response = client.post("/api/login", json={"password": "wrong"}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 401


def test_login_requires_csrf():
    client = create_app(config={"TESTING": True, "NAS_ADMIN_PASSWORD": "correct", "SECRET_KEY": "test"}).test_client()
    assert client.post("/api/login", json={"password": "correct"}).status_code == 403


def test_login_requires_first_run_setup_when_no_password_is_configured():
    client = create_app(config={"TESTING": True, "NAS_ADMIN_PASSWORD": None, "SECRET_KEY": "test"}).test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    response = client.post("/api/login", json={"password": "anything"}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 409
    assert "setup" in response.get_json()["error"].lower()


def test_drives_endpoint_returns_inventory(client):
    browser, _ = client
    response = browser.get("/api/drives")
    assert response.status_code == 200
    assert response.get_json()["drives"][0]["uuid"] == "usb-uuid"


def test_drives_endpoint_hides_internal_error_details(client):
    browser, _ = client
    app = create_app(drive_provider=lambda: (_ for _ in ()).throw(DriveDiscoveryError("internal command detail")),
                     config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret"})
    # Authenticate a client against the app whose provider is failing.
    failing = app.test_client()
    csrf = failing.get("/api/session").get_json()["csrfToken"]
    token = failing.post("/api/login", json={"password": "test-password"}, headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    response = failing.get("/api/drives")
    assert response.status_code == 503
    assert "internal command detail" not in response.get_data(as_text=True)


def test_registration_list_starts_empty(client):
    browser, _ = client
    response = browser.get("/api/registrations")
    assert response.status_code == 200
    assert response.get_json()["registrations"] == []


def test_register_usb_partition(client):
    browser, csrf = client
    response = browser.post("/api/registrations", json={"uuid":"usb-uuid","name":"Spare USB"},
                            headers={"X-CSRF-Token": csrf})
    assert response.status_code == 201
    assert response.get_json()["registration"]["name"] == "Spare USB"


def test_registration_write_requires_csrf(client):
    browser, _ = client
    response = browser.post("/api/registrations", json={"uuid":"usb-uuid","name":"Spare USB"})
    assert response.status_code == 403


@pytest.mark.parametrize("drive,status,expected", [
    ({**USB, "status":"protected"}, 403, "Protected"),
    ({**USB, "status":"mounted"}, 409, "unmounted"),
    ({**USB, "removable":False}, 403, "removable"),
    ({**USB, "filesystem":None}, 400, "filesystem"),
    ({**USB, "filesystem":"btrfs"}, 400, "supported"),
    ({**USB, "read_only":True}, 403, "read-only"),
])
def test_ineligible_drive_rejected(tmp_path, drive, status, expected):
    app = create_app(drive_provider=lambda: [drive], registry_path=tmp_path/"r.json",
                     config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test"})
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password":"test-password"}, headers={"X-CSRF-Token":csrf}).get_json()["csrfToken"]
    response = client.post("/api/registrations", json={"uuid":"usb-uuid","name":"No"}, headers={"X-CSRF-Token":csrf})
    assert response.status_code == status
    assert expected.lower() in response.get_json()["error"].lower()


def test_unknown_uuid_rejected(client):
    browser, csrf = client
    response = browser.post("/api/registrations", json={"uuid":"missing","name":"No"},
                            headers={"X-CSRF-Token": csrf})
    assert response.status_code == 404


def test_logout_clears_session(client):
    browser, csrf = client
    response = browser.post("/api/logout", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert browser.get("/api/drives").status_code == 401

def test_frontend_is_served_from_same_origin(tmp_path):
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<html>RBP-NAS frontend</html>", encoding="utf-8")
    (assets / "app.js").write_text("console.log('ready')", encoding="utf-8")
    app = create_app(config={"TESTING": True, "NAS_FRONTEND_DIST": str(dist)})
    client = app.test_client()
    assert "RBP-NAS frontend" in client.get("/").get_data(as_text=True)
    assert "RBP-NAS frontend" in client.get("/settings").get_data(as_text=True)
    assert "console.log" in client.get("/assets/app.js").get_data(as_text=True)
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/api/unknown").status_code == 404


def test_frontend_missing_returns_clear_error(tmp_path):
    app = create_app(config={"TESTING": True, "NAS_FRONTEND_DIST": str(tmp_path / "missing")})
    response = app.test_client().get("/")
    assert response.status_code == 503
    assert "Frontend build is missing" in response.get_json()["error"]

def test_mount_requires_registration_and_calls_restricted_helper(tmp_path):
    calls = []
    current_drive = dict(USB)
    def runner(*args):
        calls.append(args)
        current_drive.update(status="mounted", mountpoints=["/mnt/rbp-nas/Spare USB"])
    app = create_app(
        drive_provider=lambda: [dict(current_drive)], registry_path=tmp_path / "registry.json",
        storage_runner=runner,
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret"},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password":"test-password"}, headers={"X-CSRF-Token":csrf}).get_json()["csrfToken"]
    response = client.post("/api/storage/mount", json={"uuid":"usb-uuid"}, headers={"X-CSRF-Token":csrf})
    assert response.status_code == 404
    assert calls == []

    # Registering stores metadata only; the injected runner is only reached by an explicit mount request.
    assert client.post("/api/registrations", json={"uuid":"usb-uuid","name":"Spare USB"},
                       headers={"X-CSRF-Token":csrf}).status_code == 201
    response = client.post("/api/storage/mount", json={"uuid":"usb-uuid"}, headers={"X-CSRF-Token":csrf})
    assert response.status_code == 200
    assert response.get_json()["status"] == "mounted"
    assert calls == [("mount", "usb-uuid", "ntfs", "Spare USB")]
    assert response.get_json()["message"] == "Drive mounted and verified."


@pytest.mark.parametrize("operation,initial_state", [
    ("mount", "unmounted"),
    ("unmount", "mounted"),
])
def test_storage_helper_success_without_verified_postcondition_is_not_success(tmp_path, operation, initial_state):
    current_drive = dict(USB)
    calls = []
    app = create_app(
        drive_provider=lambda: [dict(current_drive)],
        registry_path=tmp_path / "registry.json",
        storage_runner=lambda *args: calls.append(args),
        samba_runner=lambda *args: None,
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret"},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    assert client.post("/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
                       headers={"X-CSRF-Token": csrf}).status_code == 201
    if initial_state == "mounted":
        current_drive.update(status="mounted", mountpoints=["/mnt/rbp-nas/Spare USB"])
    response = client.post(f"/api/storage/{operation}", json={"uuid": "usb-uuid"},
                           headers={"X-CSRF-Token": csrf})
    assert response.status_code == 503
    assert "could not be verified" in response.get_json()["error"]
    assert calls == [(operation, "usb-uuid", "ntfs", "Spare USB")]


def test_storage_action_requires_csrf(client):
    browser, _ = client
    response = browser.post("/api/storage/mount", json={"uuid":"usb-uuid"})
    assert response.status_code == 403


def test_mount_refuses_ineligible_drive(tmp_path):
    calls = []
    current_drive = {**USB}
    app = create_app(
        drive_provider=lambda: [current_drive],
        registry_path=tmp_path / "registry.json", storage_runner=lambda *args: calls.append(args),
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret"},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password":"test-password"}, headers={"X-CSRF-Token":csrf}).get_json()["csrfToken"]
    assert client.post("/api/registrations", json={"uuid":"usb-uuid","name":"Spare USB"}, headers={"X-CSRF-Token":csrf}).status_code == 201
    current_drive["removable"] = False
    response = client.post("/api/storage/mount", json={"uuid":"usb-uuid"}, headers={"X-CSRF-Token":csrf})
    assert response.status_code == 403
    assert calls == []

def test_restricted_storage_helper_is_valid_python():
    from pathlib import Path
    helper = Path(__file__).resolve().parents[1] / "helpers" / "rbp-nas-storage"
    source = helper.read_text(encoding="utf-8")
    compile(source, str(helper), "exec")
    assert 'argv[0] not in {"mount", "unmount"}' in source
    assert '"umount", "--"' in source
    assert '"mkfs"' not in source


def test_samba_share_requires_mounted_registered_usb_and_calls_helper(tmp_path):
    calls = []
    current_drive = {**USB}
    samba_config = tmp_path / "smb.conf"
    samba_config.write_text("[global]\n   workgroup = WORKGROUP\n\n[FamilyPhotos]\n   path = /mnt/homelab-drive/Homelab/sync/family-photos\n\n[ExternalDrive]\n   path = /mnt/homelab-drive\n", encoding="utf-8")
    app = create_app(
        drive_provider=lambda: [current_drive],
        registry_path=tmp_path / "registry.json",
        samba_runner=lambda *args: calls.append(args),
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret",
                "NAS_SAMBA_CONFIG": str(samba_config)},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    assert client.post("/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
                       headers={"X-CSRF-Token": csrf}).status_code == 201
    refused = client.post("/api/shares/enable", json={"uuid": "usb-uuid"},
                          headers={"X-CSRF-Token": csrf})
    assert refused.status_code == 409
    assert calls == []

    current_drive.update(status="mounted", mountpoints=["/mnt/rbp-nas/Spare USB"])
    enabled = client.post("/api/shares/enable", json={"uuid": "usb-uuid"},
                          headers={"X-CSRF-Token": csrf})
    assert enabled.status_code == 200
    assert enabled.get_json()["share_enabled"] is True
    assert calls == [("add", "usb-uuid", "Spare USB")]
    disabled = client.post("/api/shares/disable", json={"uuid": "usb-uuid"},
                           headers={"X-CSRF-Token": csrf})
    assert disabled.status_code == 200
    assert calls[-1] == ("remove", "usb-uuid", "Spare USB")
    # The app never edits either existing user share.
    assert "[FamilyPhotos]" in samba_config.read_text(encoding="utf-8")
    assert "[ExternalDrive]" in samba_config.read_text(encoding="utf-8")


def test_unmount_is_refused_while_managed_share_is_enabled(tmp_path):
    import hashlib
    calls = []
    current_drive = {**USB}
    section = "RBP-NAS-" + hashlib.sha256(b"usb-uuid").hexdigest()[:12].upper()
    samba_config = tmp_path / "smb.conf"
    samba_config.write_text(
        "[global]\n\n# BEGIN RBP-NAS MANAGED SHARES\n[" + section +
        "]\n   path = /mnt/rbp-nas/Spare USB\n# END RBP-NAS MANAGED SHARES\n",
        encoding="utf-8",
    )
    app = create_app(
        drive_provider=lambda: [current_drive],
        registry_path=tmp_path / "registry.json",
        storage_runner=lambda *args: calls.append(args),
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret",
                "NAS_SAMBA_CONFIG": str(samba_config)},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    assert client.post("/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
                       headers={"X-CSRF-Token": csrf}).status_code == 201
    current_drive.update(status="mounted", mountpoints=["/mnt/rbp-nas/Spare USB"])
    response = client.post("/api/storage/unmount", json={"uuid": "usb-uuid"},
                           headers={"X-CSRF-Token": csrf})
    assert response.status_code == 409
    assert "Disable" in response.get_json()["error"]
    assert calls == []



def test_unmount_disconnects_only_its_managed_samba_share_before_unmount(tmp_path):
    calls = []
    current_drive = {**USB}
    samba_config = tmp_path / "smb.conf"
    samba_config.write_text(
        "[global]\\n[FamilyPhotos]\\n   path = /mnt/homelab-drive/photos\\n"
        "[ExternalDrive]\\n   path = /mnt/homelab-drive\\n",
        encoding="utf-8",
    )
    app = create_app(
        drive_provider=lambda: [current_drive],
        registry_path=tmp_path / "registry.json",
        storage_runner=lambda *args: (
            calls.append(("storage", *args)),
            current_drive.update(status="unmounted", mountpoints=[]),
        ),
        samba_runner=lambda *args: calls.append(("samba", *args)),
        config={"TESTING": True, "NAS_ADMIN_PASSWORD": "test-password", "SECRET_KEY": "test-secret",
                "NAS_SAMBA_CONFIG": str(samba_config)},
    )
    client = app.test_client()
    csrf = client.get("/api/session").get_json()["csrfToken"]
    csrf = client.post("/api/login", json={"password": "test-password"},
                       headers={"X-CSRF-Token": csrf}).get_json()["csrfToken"]
    assert client.post("/api/registrations", json={"uuid": "usb-uuid", "name": "Spare USB"},
                       headers={"X-CSRF-Token": csrf}).status_code == 201
    current_drive.update(status="mounted", mountpoints=["/mnt/rbp-nas/Spare USB"])

    response = client.post("/api/storage/unmount", json={"uuid": "usb-uuid"},
                           headers={"X-CSRF-Token": csrf})

    assert response.status_code == 200
    assert calls == [
        ("samba", "disconnect", "usb-uuid", "Spare USB"),
        ("storage", "unmount", "usb-uuid", "ntfs", "Spare USB"),
    ]
    assert "[FamilyPhotos]" in samba_config.read_text(encoding="utf-8")
    assert "[ExternalDrive]" in samba_config.read_text(encoding="utf-8")

def test_samba_helper_is_valid_python_and_uses_validation_and_reload():
    from pathlib import Path
    helper = Path(__file__).resolve().parents[1] / "helpers" / "rbp-nas-samba"
    source = helper.read_text(encoding="utf-8")
    compile(source, str(helper), "exec")
    assert 'argv[0] not in {"add", "remove", "status", "disconnect"}' in source
    assert '"testparm", "-s"' in source
    assert '"smbcontrol", "all", "reload-config"' in source
    assert "BEGIN RBP-NAS MANAGED SHARES" in source
    assert "END RBP-NAS MANAGED SHARES" in source
    assert '"mkfs"' not in source


def test_samba_helper_reports_underlying_command_failure():
    import importlib.machinery
    import importlib.util
    from pathlib import Path
    import subprocess

    helper = Path(__file__).resolve().parents[1] / "helpers" / "rbp-nas-samba"
    loader = importlib.machinery.SourceFileLoader("rbp_nas_samba_error_test", str(helper))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)

    failure = subprocess.CalledProcessError(
        1, ["testparm", "-s", "/etc/samba/candidate.conf"],
        stderr="ERROR: invalid Samba configuration",
    )
    assert module.failure_detail(failure) == "ERROR: invalid Samba configuration"
    timeout = subprocess.TimeoutExpired(["smbcontrol", "all", "reload-config"], 20)
    assert module.failure_detail(timeout) == "smbcontrol timed out."


def test_samba_helper_adds_and_removes_only_its_managed_block(tmp_path, monkeypatch, capsys):
    import importlib.machinery
    import importlib.util
    import json
    from pathlib import Path
    from types import SimpleNamespace

    helper = Path(__file__).resolve().parents[1] / "helpers" / "rbp-nas-samba"
    loader = importlib.machinery.SourceFileLoader("rbp_nas_samba_helper", str(helper))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    monkeypatch.setattr(module, "service_username", lambda: "admin")

    mount_root = tmp_path / "rbp-nas"
    target = mount_root / "Spare USB"
    target.mkdir(parents=True)
    config = tmp_path / "smb.conf"
    original = (
        "[global]\n   workgroup = WORKGROUP\n\n"
        "[FamilyPhotos]\n   path = /mnt/homelab-drive/Homelab/sync/family-photos\n\n"
        "[ExternalDrive]\n   path = /mnt/homelab-drive\n"
    )
    config.write_text(original, encoding="utf-8")
    backup = tmp_path / "smb.conf.rbp-nas.bak"
    monkeypatch.setattr(module, "CONFIG", config)
    monkeypatch.setattr(module, "BACKUP", backup)
    monkeypatch.setattr(module, "MOUNT_ROOT", mount_root)
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    commands = []

    def fake_run(command, timeout=20):
        commands.append(command)
        if command[0] == "lsblk":
            return SimpleNamespace(stdout=json.dumps({"blockdevices": [
                {"rm": True, "children": [{"type": "part", "uuid": "a1b2-c3d4", "fstype": "ntfs", "ro": False}]}
            ]}))
        if command[0] == "readlink":
            return SimpleNamespace(stdout="/dev/sdb1\n")
        if command[0] == "findmnt" and "SOURCE" in command:
            return SimpleNamespace(stdout="/dev/sdb1\n")
        if command[0] == "findmnt":
            return SimpleNamespace(stdout=str(target) + "\n")
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(module, "run", fake_run)
    monkeypatch.setattr(module, "host_run", fake_run)
    module.main(["add", "a1b2-c3d4", "Spare USB"])
    added = config.read_text(encoding="utf-8")
    assert backup.read_text(encoding="utf-8") == original
    assert "[FamilyPhotos]" in added and "[ExternalDrive]" in added
    assert module.BEGIN in added and module.END in added
    assert f"[{module.share_section('a1b2-c3d4')}]" in added
    assert str(target) in added
    assert "preexec close = yes" in added
    assert "findmnt --noheadings --source /dev/disk/by-uuid/a1b2-c3d4" in added

    with pytest.raises(module.Refusal, match="Disable this drive"):
        module.main(["disconnect", "a1b2-c3d4", "Spare USB"])

    module.main(["remove", "a1b2-c3d4", "Spare USB"])
    removed = config.read_text(encoding="utf-8")
    assert "[FamilyPhotos]" in removed and "[ExternalDrive]" in removed
    assert module.BEGIN not in removed and module.END not in removed
    assert f"[{module.share_section('a1b2-c3d4')}]" not in removed
    module.main(["disconnect", "a1b2-c3d4", "Spare USB"])
    assert config.read_text(encoding="utf-8") == removed
    assert ["smbcontrol", "smbd", "close-share", module.share_section("a1b2-c3d4")] in commands
    assert sum(command[0] == "testparm" for command in commands) == 2
    assert sum(command[0] == "smbcontrol" for command in commands) == 3



def test_system_metrics_requires_login():
    client = create_app().test_client()
    assert client.get("/api/system").status_code == 401


def test_system_metrics_returns_read_only_host_status(client, monkeypatch):
    import app as app_module

    browser, _ = client
    metrics = {
        "status": "healthy", "cpu_percent": 12.5, "temperature_c": 48.2,
        "memory": {"total_bytes": 1000, "used_bytes": 500, "used_percent": 50.0},
        "root_disk": {"total_bytes": 2000, "used_bytes": 1000, "used_percent": 50.0},
        "uptime_seconds": 12345, "load_average": [0.1, 0.2, 0.3], "power": {"available": False}, "warnings": [],
    }
    monkeypatch.setattr(app_module, "collect_system_metrics", lambda: metrics)
    response = browser.get("/api/system")
    assert response.status_code == 200
    assert response.get_json() == metrics


def test_systemd_service_allows_netlink_for_samba_interface_discovery():
    from pathlib import Path

    service = Path(__file__).resolve().parents[2] / "deploy" / "rbp-nas.service"
    content = service.read_text(encoding="utf-8")
    restriction = next(line for line in content.splitlines()
                       if line.startswith("RestrictAddressFamilies="))
    allowed = restriction.split("=", 1)[1].split()
    assert "AF_UNIX" in allowed
    assert "AF_INET" in allowed
    assert "AF_INET6" in allowed
    assert "AF_NETLINK" in allowed


def test_storage_helper_reports_underlying_command_failure():
    import importlib.machinery
    import importlib.util
    from pathlib import Path
    import subprocess

    helper = Path(__file__).resolve().parents[1] / "helpers" / "rbp-nas-storage"
    loader = importlib.machinery.SourceFileLoader("rbp_nas_storage_error_test", str(helper))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)

    failure = subprocess.CalledProcessError(
        32, ["umount", "--", "/mnt/rbp-nas/Ultra"],
        stderr="umount: /mnt/rbp-nas/Ultra: target is busy.",
    )
    assert module.failure_detail(failure) == "umount: /mnt/rbp-nas/Ultra: target is busy."
    timeout = subprocess.TimeoutExpired(["umount", "--", "/mnt/rbp-nas/Ultra"], 15)
    assert module.failure_detail(timeout) == "umount timed out."
