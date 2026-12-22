from app import create_app
from app.services.drives import DriveDiscoveryError

USB = {"name":"sdb1","path":"/dev/sdb1","size_bytes":100000,"filesystem":"ntfs",
       "label":"USB","uuid":"usb-uuid","mountpoints":[],"transport":"usb",
       "removable":True,"read_only":False,"model":"Ultra","serial":"test","status":"unmounted"}

def test_health_endpoint():
    response = create_app().test_client().get("/api/health")
    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"

def test_drives_endpoint_returns_inventory():
    app = create_app(drive_provider=lambda: [{"uuid":"abc","status":"unmounted"}])
    response = app.test_client().get("/api/drives")
    assert response.status_code == 200
    assert response.get_json()["drives"][0]["uuid"] == "abc"

def test_drives_endpoint_hides_internal_error_details():
    def fail(): raise DriveDiscoveryError("internal command detail")
    response = create_app(drive_provider=fail).test_client().get("/api/drives")
    assert response.status_code == 503
    assert "internal command detail" not in response.get_data(as_text=True)

def test_registration_list_starts_empty(tmp_path):
    response = create_app(registry_path=tmp_path/"registry.json").test_client().get("/api/registrations")
    assert response.status_code == 200
    assert response.get_json()["registrations"] == []

def test_register_usb_partition(tmp_path):
    app = create_app(drive_provider=lambda:[USB], registry_path=tmp_path/"registry.json")
    response = app.test_client().post("/api/registrations", json={"uuid":"usb-uuid","name":"Spare USB"})
    assert response.status_code == 201
    assert response.get_json()["registration"]["name"] == "Spare USB"

def test_protected_volume_rejected(tmp_path):
    drive = {**USB, "status":"protected"}
    response = create_app(drive_provider=lambda:[drive], registry_path=tmp_path/"r.json").test_client().post("/api/registrations", json={"uuid":"usb-uuid","name":"No"})
    assert response.status_code == 403

def test_mounted_volume_rejected(tmp_path):
    drive = {**USB, "status":"mounted"}
    response = create_app(drive_provider=lambda:[drive], registry_path=tmp_path/"r.json").test_client().post("/api/registrations", json={"uuid":"usb-uuid","name":"No"})
    assert response.status_code == 409

def test_non_removable_partition_rejected(tmp_path):
    drive = {**USB, "removable":False}
    response = create_app(drive_provider=lambda:[drive], registry_path=tmp_path/"r.json").test_client().post("/api/registrations", json={"uuid":"usb-uuid","name":"No"})
    assert response.status_code == 403

def test_missing_filesystem_rejected(tmp_path):
    drive = {**USB, "filesystem":None}
    response = create_app(drive_provider=lambda:[drive], registry_path=tmp_path/"r.json").test_client().post("/api/registrations", json={"uuid":"usb-uuid","name":"No"})
    assert response.status_code == 400

def test_unknown_uuid_rejected(tmp_path):
    response = create_app(drive_provider=lambda:[USB], registry_path=tmp_path/"r.json").test_client().post("/api/registrations", json={"uuid":"missing","name":"No"})
    assert response.status_code == 404
