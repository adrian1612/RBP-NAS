import hashlib
import importlib.util
import io
import json
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "installer"))
MODULE_PATH = ROOT / "installer" / "install.py"
SPEC = importlib.util.spec_from_file_location("rbp_nas_installer_install", MODULE_PATH)
install_module = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = install_module
SPEC.loader.exec_module(install_module)


def make_archive(tmp_path):
    path = tmp_path / "release.tar.gz"
    manifest = {
        "product": "RBP-NAS", "package_version": "0.1.0",
        "commit": "a" * 40, "manifest_version": 1,
    }
    with tarfile.open(path, "w:gz") as archive:
        for name, content in {
            "rbp-nas/manifest.json": json.dumps(manifest).encode(),
            "rbp-nas/backend/run.py": b"print('ok')",
        }.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    checksum = tmp_path / "release.tar.gz.sha256"
    checksum.write_text(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n",
        encoding="ascii",
    )
    return path, checksum


def good_identity(*_args, **_kwargs):
    return install_module.identity.ServiceIdentity("admin", 1000, 1000, "admin")


def test_plan_is_read_only_and_lists_all_host_changes(tmp_path, monkeypatch):
    archive_path, checksum = make_archive(tmp_path)
    monkeypatch.setattr(install_module.identity, "resolve_service_identity", good_identity)
    report = {"can_install": True, "checks": [], "summary": {"failed": 0}}
    plan = install_module.build_install_plan(
        archive_path, checksum, preflight_report=report,
    )
    assert plan["mode"] == "verified-install-plan"
    assert plan["identity"]["username"] == "admin"
    assert len(plan["planned_host_changes"]) >= 6
    assert not plan.get("activation_performed", False)
    assert not (tmp_path / "stage").exists()


def test_blocked_preflight_stops_before_identity_or_archive(monkeypatch, tmp_path):
    monkeypatch.setattr(
        install_module.identity, "resolve_service_identity",
        lambda *_a, **_k: pytest.fail("identity must not be resolved after failed preflight"),
    )
    with pytest.raises(install_module.InstallPlanError, match="preflight"):
        install_module.build_install_plan(
            tmp_path / "missing.tar.gz", preflight_report={"can_install": False},
        )


def test_confirmation_is_required_before_staging(tmp_path, monkeypatch):
    archive_path, checksum = make_archive(tmp_path)
    monkeypatch.setattr(install_module.identity, "resolve_service_identity", good_identity)
    plan = install_module.build_install_plan(
        archive_path, checksum, preflight_report={"can_install": True},
    )
    destination = tmp_path / "stage"
    with pytest.raises(install_module.InstallPlanError, match="confirmation"):
        install_module.stage_install(plan, archive_path, destination, confirmation="yes")
    assert not destination.exists()


def test_confirmed_stage_contains_candidates_but_does_not_touch_host(tmp_path, monkeypatch):
    archive_path, checksum = make_archive(tmp_path)
    monkeypatch.setattr(install_module.identity, "resolve_service_identity", good_identity)
    plan = install_module.build_install_plan(
        archive_path, checksum, preflight_report={"can_install": True},
    )
    destination = tmp_path / "stage"
    result = install_module.stage_install(
        plan, archive_path, destination,
        confirmation=install_module.CONFIRMATION_PHRASE,
    )
    assert result["state"] == "staged-not-installed"
    assert result["host_modified"] is False
    assert destination.stat().st_mode & 0o777 == 0o700
    assert (destination / "package/rbp-nas/backend/run.py").is_file()
    assert "User=admin" in (destination / "candidates/rbp-nas.service").read_text()
    assert json.loads((destination / "candidates/identity.json").read_text()) == {"username": "admin"}
    assert "rbp-nas-storage" in (destination / "candidates/rbp-nas.sudoers").read_text()
    assert "User=admin" in (destination / "candidates/rbp-nas-archive.service").read_text()
    assert (destination / "candidates/rbp-nas-archive.timer").is_file()
    assert "OnUnitActiveSec=5min" in (destination / "candidates/rbp-nas-archive.timer").read_text()


def test_existing_staging_destination_is_never_overwritten(tmp_path):
    destination = tmp_path / "existing"
    destination.mkdir()
    with pytest.raises(install_module.InstallPlanError, match="unsafe"):
        install_module.stage_install(
            {"mode": "verified-install-plan"}, tmp_path / "unused",
            destination, confirmation=install_module.CONFIRMATION_PHRASE,
        )


def test_identical_archive_staging_rerun_is_a_verified_no_op(tmp_path, monkeypatch):
    archive_path, checksum = make_archive(tmp_path)
    monkeypatch.setattr(install_module.identity, "resolve_service_identity", good_identity)
    plan = install_module.build_install_plan(
        archive_path, checksum, preflight_report={"can_install": True},
    )
    destination = tmp_path / "stage"
    first = install_module.stage_install(
        plan, archive_path, destination, confirmation=install_module.CONFIRMATION_PHRASE,
    )
    second = install_module.stage_install(
        plan, archive_path, destination, confirmation=install_module.CONFIRMATION_PHRASE,
    )
    assert first["state"] == "staged-not-installed"
    assert second["state"] == "staging-already-current"
    assert second["package"]["staging_directory"] == str(destination / "package")
    assert (Path(second["package"]["staging_directory"]) / "rbp-nas/backend/run.py").is_file()
    assert (destination / "candidates/rbp-nas-archive.service").is_file()
    assert (destination / "candidates/rbp-nas-archive.timer").is_file()
    assert second["host_modified"] is False


def test_staging_rerun_refuses_tampered_extracted_package(tmp_path, monkeypatch):
    archive_path, checksum = make_archive(tmp_path)
    monkeypatch.setattr(install_module.identity, "resolve_service_identity", good_identity)
    plan = install_module.build_install_plan(
        archive_path, checksum, preflight_report={"can_install": True},
    )
    destination = tmp_path / "stage"
    install_module.stage_install(
        plan, archive_path, destination, confirmation=install_module.CONFIRMATION_PHRASE,
    )
    staged_file = destination / "package/rbp-nas/backend/run.py"
    staged_file.write_text("tampered")
    with pytest.raises(install_module.InstallPlanError, match="differs from the verified archive"):
        install_module.stage_install(
            plan, archive_path, destination, confirmation=install_module.CONFIRMATION_PHRASE,
        )
    assert staged_file.read_text() == "tampered"


def test_failed_archive_extraction_cleans_private_staging_tree(tmp_path, monkeypatch):
    archive_path, checksum = make_archive(tmp_path)
    monkeypatch.setattr(install_module.identity, "resolve_service_identity", good_identity)
    plan = install_module.build_install_plan(
        archive_path, checksum, preflight_report={"can_install": True},
    )
    archive_path.write_bytes(archive_path.read_bytes() + b"tampered")
    destination = tmp_path / "failed-stage"
    with pytest.raises(install_module.archive.ArchiveError, match="SHA-256"):
        install_module.stage_install(
            plan, archive_path, destination,
            confirmation=install_module.CONFIRMATION_PHRASE,
        )
    assert not destination.exists()
