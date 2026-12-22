import json
import os
import stat
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0, str(ROOT))

from installer import identity, payload
from installer.transaction import FileTransaction


def make_package(tmp_path):
    root = tmp_path / "package"
    (root / "backend/helpers").mkdir(parents=True)
    (root / "frontend/dist").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "manifest.json").write_text(json.dumps({
        "product": "RBP-NAS", "manifest_version": 1,
        "package_version": "0.1.0", "commit": "b" * 40,
    }))
    (root / "backend/run.py").write_text("print('run')\n")
    (root / "backend/requirements.txt").write_text("Flask>=3\n")
    (root / "frontend/dist/index.html").write_text("<html></html>\n")
    (root / "backend/helpers/rbp-nas-storage").write_text("#!/usr/bin/env python3\nprint('storage')\n")
    (root / "backend/helpers/rbp-nas-samba").write_text("#!/usr/bin/env python3\nprint('samba')\n")
    (root / "docs/readme.md").write_text("docs\n")
    for path in root.rglob("*"):
        if path.is_file() and path.name in {"rbp-nas-storage", "rbp-nas-samba"}:
            path.chmod(0o755)
    return root


def identity_record():
    return identity.ServiceIdentity("admin", 1000, 1000, "admin")


def paths(tmp_path):
    app = tmp_path / "opt/rbp-nas"
    config = tmp_path / "etc/rbp-nas"
    libexec = tmp_path / "usr/local/libexec"
    app.parent.mkdir(parents=True)
    config.parent.mkdir(parents=True)
    libexec.mkdir(parents=True)
    backup = tmp_path / "var/lib/rbp-nas-installer-backups"
    backup.parent.mkdir(parents=True)
    return app, config, libexec, backup


def run_install(root, locations, *, confirmation="INSTALL RBP-NAS CORE FILES"):
    app, config, libexec, backup = locations
    return payload.install_core_payload(
        root, identity_record(), confirmation=confirmation,
        app_dir=str(app), config_dir=config, libexec_dir=libexec,
        backup_root=backup,
    )


def test_core_payload_installs_files_and_trusted_identity_without_activation(tmp_path):
    package = make_package(tmp_path)
    locations = paths(tmp_path)
    result = run_install(package, locations)
    app, config, libexec, backup = locations
    assert result["state"] == "core-files-installed-awaiting-runtime"
    assert result["service_activation"] == "not performed"
    assert result["sudoers_activation"] == "not performed"
    assert result["packages_installed"] is False
    assert (app / "backend/run.py").is_file()
    assert (app / "frontend/dist/index.html").is_file()
    assert stat.S_IMODE((libexec / "rbp-nas-storage").stat().st_mode) == 0o755
    assert json.loads((config / "identity.json").read_text()) == {"username": "admin"}
    manifest = json.loads((config / "install-manifest.json").read_text())
    assert manifest["service_user"] == "admin"
    assert len(manifest["files"]) == result["file_count"]
    assert (backup).is_dir()


def test_confirmation_is_required_before_any_host_path_is_created(tmp_path):
    package = make_package(tmp_path)
    locations = paths(tmp_path)
    with pytest.raises(payload.PayloadInstallError, match="confirmation"):
        run_install(package, locations, confirmation="INSTALL RBP-NAS")
    assert not locations[0].exists()
    assert not locations[1].joinpath("identity.json").exists()


def test_existing_app_or_helper_paths_are_never_overwritten(tmp_path):
    package = make_package(tmp_path)
    locations = paths(tmp_path)
    (locations[2] / "rbp-nas-storage").write_text("keep me")
    with pytest.raises(payload.PayloadInstallError, match="incomplete or mixed"):
        run_install(package, locations)
    assert (locations[2] / "rbp-nas-storage").read_text() == "keep me"
    assert not locations[0].exists()


def test_identical_payload_rerun_is_a_no_op(tmp_path):
    package = make_package(tmp_path)
    locations = paths(tmp_path)
    first = run_install(package, locations)
    second = run_install(package, locations)
    assert first["state"] == "core-files-installed-awaiting-runtime"
    assert second["state"] == "core-files-already-current"
    assert second["host_modified"] is False


def test_payload_rerun_refuses_different_release_without_overwriting(tmp_path):
    package = make_package(tmp_path)
    locations = paths(tmp_path)
    run_install(package, locations)
    original = (locations[0] / "backend/run.py").read_bytes()
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["commit"] = "c" * 40
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(payload.PayloadInstallError, match="differs"):
        run_install(package, locations)
    assert (locations[0] / "backend/run.py").read_bytes() == original


def test_payload_rerun_refuses_modified_installed_file(tmp_path):
    package = make_package(tmp_path)
    locations = paths(tmp_path)
    run_install(package, locations)
    installed = locations[0] / "backend/run.py"
    installed.write_text("locally modified\n")
    with pytest.raises(payload.PayloadInstallError, match="differs from the verified release"):
        run_install(package, locations)
    assert installed.read_text() == "locally modified\n"


def test_bad_helper_python_is_rejected_before_transaction(tmp_path):
    package = make_package(tmp_path)
    (package / "backend/helpers/rbp-nas-storage").write_text("def broken(:\n")
    locations = paths(tmp_path)
    with pytest.raises(payload.PayloadInstallError, match="syntax"):
        run_install(package, locations)
    assert not locations[0].exists()


def test_symlink_in_staged_payload_is_rejected(tmp_path):
    package = make_package(tmp_path)
    (package / "backend/evil").symlink_to(package / "backend/run.py")
    locations = paths(tmp_path)
    with pytest.raises(payload.PayloadInstallError, match="link"):
        run_install(package, locations)
    assert not locations[0].exists()


def test_partial_payload_failure_rolls_back_created_files_and_directories(tmp_path, monkeypatch):
    package = make_package(tmp_path)
    locations = paths(tmp_path)
    original = FileTransaction.replace_file
    count = {"calls": 0}

    def fail_after_first_write(self, target, content, **kwargs):
        count["calls"] += 1
        if count["calls"] == 3:
            raise OSError("injected write failure")
        return original(self, target, content, **kwargs)

    monkeypatch.setattr(FileTransaction, "replace_file", fail_after_first_write)
    with pytest.raises(payload.PayloadInstallError, match="transaction failed"):
        run_install(package, locations)
    assert not locations[0].exists()
    assert not (locations[1] / "identity.json").exists()
    assert not (locations[1] / "install-manifest.json").exists()
    assert not (locations[2] / "rbp-nas-storage").exists()
