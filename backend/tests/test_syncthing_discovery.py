import os

import pytest

from app.services.syncthing import SyncthingConfigError, inspect_syncthing_config


ROLE = {
    "role_id": "family-photos",
    "service_path": "/mnt/rbp-nas/roles/family-photos",
}


def _write(path, xml):
    path.write_text(xml, encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def test_inspects_folder_identity_without_exposing_api_key_or_mutating_config(tmp_path):
    path = _write(tmp_path / "config.xml", """<configuration>
      <folder id="default" label="Family Photos" path="/mnt/rbp-nas/roles/family-photos/Photos" type="sendreceive">
        <paused>false</paused>
      </folder>
      <gui><apikey>never-return-this-secret</apikey></gui>
    </configuration>""")
    before = path.read_bytes()

    result = inspect_syncthing_config(path, [ROLE])

    assert result["status"] == "read-only-discovery"
    assert result["service_control_enabled"] is False
    assert result["configuration_mutated"] is False
    assert result["folders"] == [{
        "folder_id": "default",
        "label": "Family Photos",
        "path": "/mnt/rbp-nas/roles/family-photos/Photos",
        "folder_type": "sendreceive",
        "paused": False,
        "role_mapping_candidate": {
            "role_id": "family-photos",
            "dataset_subpath": "Photos",
        },
        "dependency_registered": False,
        "lifecycle_control": "not-implemented",
    }]
    assert b"never-return-this-secret" not in str(result).encode()
    assert path.read_bytes() == before


def test_unmapped_existing_folders_are_not_assigned_to_a_role(tmp_path):
    path = _write(tmp_path / "config.xml", """<configuration>
      <folder id="tecno-spark" label="Tecno Spark" path="/mnt/homelab-drive/sync/tecno" />
      <folder id="xiaomi-12t" label="Xiaomi" path="/home/admin/Sync/xiaomi" />
    </configuration>""")

    result = inspect_syncthing_config(path, [ROLE])

    assert [folder["folder_id"] for folder in result["folders"]] == ["tecno-spark", "xiaomi-12t"]
    assert all(folder["role_mapping_candidate"] is None for folder in result["folders"])
    assert all(folder["dependency_registered"] is False for folder in result["folders"])


@pytest.mark.parametrize("folder_path", [
    "/mnt/rbp-nas/roles/family-photos-backup/photos",
    "/mnt/rbp-nas/roles/family-photos/../other",
    "relative/path",
    "~/Sync",
    "/mnt/rbp-nas/roles/family-photos//Photos",
])
def test_role_mapping_requires_safe_absolute_path_and_component_boundary(tmp_path, folder_path):
    path = _write(tmp_path / "config.xml", f'<configuration><folder id="f1" path="{folder_path}" /></configuration>')
    result = inspect_syncthing_config(path, [ROLE])
    assert result["folders"][0]["role_mapping_candidate"] is None


def test_paused_flag_is_reported_but_not_treated_as_quiescence(tmp_path):
    path = _write(tmp_path / "config.xml", """<configuration>
      <folder id="f1" path="/mnt/rbp-nas/roles/family-photos" type="receiveonly"><paused>true</paused></folder>
    </configuration>""")
    folder = inspect_syncthing_config(path, [ROLE])["folders"][0]
    assert folder["paused"] is True
    assert folder["lifecycle_control"] == "not-implemented"


@pytest.mark.parametrize("xml", [
    "<not-configuration />",
    "<configuration><folder id='f1' /></configuration>",
    "<configuration><folder id='bad/id' path='/safe' /></configuration>",
    "<configuration><folder id='f1' path='/safe'><paused>maybe</paused></folder></configuration>",
    "<configuration><folder id='f1' path='/safe'/><folder id='f1' path='/other'/></configuration>",
])
def test_invalid_syncthing_configuration_fails_closed(tmp_path, xml):
    path = _write(tmp_path / "config.xml", xml)
    with pytest.raises(SyncthingConfigError):
        inspect_syncthing_config(path, [ROLE])


def test_symlinked_or_foreign_owned_config_is_rejected(tmp_path, monkeypatch):
    target = _write(tmp_path / "target.xml", "<configuration />")
    link = tmp_path / "link.xml"
    link.symlink_to(target)
    with pytest.raises(SyncthingConfigError):
        inspect_syncthing_config(link, [ROLE])

    monkeypatch.setattr("app.services.syncthing.os.geteuid", lambda: 0)
    with pytest.raises(SyncthingConfigError):
        inspect_syncthing_config(target, [ROLE])



def test_xml_document_type_and_entity_declarations_are_rejected(tmp_path):
    path = _write(tmp_path / "config.xml", """<!DOCTYPE configuration [<!ENTITY x "expanded">]>
    <configuration><folder id="f1" label="&x;" path="/safe" /></configuration>""")
    with pytest.raises(SyncthingConfigError):
        inspect_syncthing_config(path, [ROLE])



def test_relative_and_oversized_config_files_are_rejected(tmp_path, monkeypatch):
    path = _write(tmp_path / "config.xml", "<configuration />")
    with pytest.raises(SyncthingConfigError):
        inspect_syncthing_config("relative/config.xml", [ROLE])

    path.write_bytes(b"<configuration>" + b" " * (4 * 1024 * 1024) + b"</configuration>")
    with pytest.raises(SyncthingConfigError):
        inspect_syncthing_config(path, [ROLE])
