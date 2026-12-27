import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from installer import configuration


def setup_config_tree(tmp_path):
    systemd = tmp_path / "etc/systemd/system"
    sudoers = tmp_path / "var/lib/rbp-nas-installer-candidates/sudoers"
    systemd.mkdir(parents=True)
    sudoers.mkdir(parents=True, mode=0o700)
    backup = tmp_path / "var/lib/rbp-nas-installer-backups"
    backup.parent.mkdir(parents=True, exist_ok=True)
    return systemd, sudoers, backup


def install(systemd, sudoers, backup, **kwargs):
    return configuration.install_configuration_candidates(
        "[Unit]\nDescription=RBP-NAS\n",
        "admin ALL=(root) NOPASSWD: /usr/local/libexec/rbp-nas-storage inventory\n",
        confirmation=kwargs.pop("confirmation", "INSTALL RBP-NAS CONFIGURATION"),
        systemd_dir=systemd, sudoers_dir=sudoers, backup_root=backup, **kwargs,
    )


def test_configuration_is_written_and_validated_but_not_activated(tmp_path, monkeypatch):
    systemd, sudoers, backup = setup_config_tree(tmp_path)
    calls = []
    monkeypatch.setattr(configuration.validators, "validate_systemd_candidate",
                        lambda path: calls.append(("systemd", path.name)) or {"valid": True})
    monkeypatch.setattr(configuration.validators, "validate_sudoers_candidate",
                        lambda path: calls.append(("sudoers", path.name)) or {"valid": True})
    result = install(systemd, sudoers, backup)
    assert calls == [("systemd", "rbp-nas.service"), ("sudoers", "rbp-nas")]
    assert (systemd / "rbp-nas.service").is_file()
    assert (sudoers / "rbp-nas").is_file()
    assert result["state"] == "configuration-installed-and-validated-inactive"
    assert result["systemd_reloaded"] is False
    assert result["sudoers_activated"] is False
    assert result["sudoers_candidate"] == str(sudoers / "rbp-nas")
    assert "sudoers.d" not in result["sudoers_candidate"]
    assert sudoers.stat().st_mode & 0o077 == 0
    assert result["service_enabled"] is False
    assert result["service_started"] is False


def test_invalid_sudoers_candidate_rolls_back_both_files(tmp_path, monkeypatch):
    systemd, sudoers, backup = setup_config_tree(tmp_path)
    monkeypatch.setattr(configuration.validators, "validate_systemd_candidate",
                        lambda _path: {"valid": True})

    def reject(_path):
        raise configuration.validators.CandidateValidationError("invalid policy")

    monkeypatch.setattr(configuration.validators, "validate_sudoers_candidate", reject)
    with pytest.raises(configuration.ConfigurationInstallError, match="invalid policy"):
        install(systemd, sudoers, backup)
    assert not (systemd / "rbp-nas.service").exists()
    assert not (sudoers / "rbp-nas").exists()


def test_invalid_systemd_candidate_stops_before_sudoers_write(tmp_path, monkeypatch):
    systemd, sudoers, backup = setup_config_tree(tmp_path)

    def reject(_path):
        raise configuration.validators.CandidateValidationError("invalid unit")

    monkeypatch.setattr(configuration.validators, "validate_systemd_candidate", reject)
    with pytest.raises(configuration.ConfigurationInstallError, match="invalid unit"):
        install(systemd, sudoers, backup)
    assert not (systemd / "rbp-nas.service").exists()
    assert not (sudoers / "rbp-nas").exists()


def test_configuration_confirmation_and_existing_files_are_protected(tmp_path):
    systemd, sudoers, backup = setup_config_tree(tmp_path)
    with pytest.raises(configuration.ConfigurationInstallError, match="confirmation"):
        install(systemd, sudoers, backup, confirmation="yes")
    (systemd / "rbp-nas.service").write_text("keep")
    with pytest.raises(configuration.ConfigurationInstallError, match="Only part of the inactive configuration exists"):
        install(systemd, sudoers, backup)
    assert (systemd / "rbp-nas.service").read_text() == "keep"


def test_identical_configuration_rerun_revalidates_without_mutation(tmp_path, monkeypatch):
    systemd, sudoers, backup = setup_config_tree(tmp_path)
    calls = []
    monkeypatch.setattr(configuration.validators, "validate_systemd_candidate",
                        lambda path: calls.append(("systemd", path.name)) or {"valid": True})
    monkeypatch.setattr(configuration.validators, "validate_sudoers_candidate",
                        lambda path: calls.append(("sudoers", path.name)) or {"valid": True})
    first = install(systemd, sudoers, backup)
    second = install(systemd, sudoers, backup)
    assert first["state"] == "configuration-installed-and-validated-inactive"
    assert second["state"] == "configuration-already-current"
    assert second["host_modified"] is False
    assert calls == [
        ("systemd", "rbp-nas.service"), ("sudoers", "rbp-nas"),
        ("systemd", "rbp-nas.service"), ("sudoers", "rbp-nas"),
    ]


def test_configuration_rerun_refuses_modified_candidate(tmp_path, monkeypatch):
    systemd, sudoers, backup = setup_config_tree(tmp_path)
    monkeypatch.setattr(configuration.validators, "validate_systemd_candidate", lambda _path: {"valid": True})
    monkeypatch.setattr(configuration.validators, "validate_sudoers_candidate", lambda _path: {"valid": True})
    install(systemd, sudoers, backup)
    unit = systemd / "rbp-nas.service"
    unit.write_text("modified")
    with pytest.raises(configuration.ConfigurationInstallError, match="differ"):
        install(systemd, sudoers, backup)
    assert unit.read_text() == "modified"


def test_unsafe_configuration_directory_is_rejected(tmp_path):
    systemd, sudoers, backup = setup_config_tree(tmp_path)
    systemd.chmod(0o777)
    with pytest.raises(configuration.ConfigurationInstallError, match="permissions"):
        install(systemd, sudoers, backup)


def test_archive_units_are_installed_transactionally_but_never_enabled(tmp_path, monkeypatch):
    systemd, _, backup = setup_config_tree(tmp_path)
    calls = []
    monkeypatch.setattr(
        configuration.validators, "validate_systemd_candidate",
        lambda path: calls.append(path.name) or {"valid": True},
    )
    result = configuration.install_archive_unit_candidates(
        "[Unit]\\nDescription=Archive worker\\n",
        "[Unit]\\nDescription=Archive timer\\n",
        confirmation="INSTALL RBP-NAS ARCHIVE UNITS",
        systemd_dir=systemd, backup_root=backup,
    )
    assert calls == ["rbp-nas-archive.service", "rbp-nas-archive.timer"]
    assert (systemd / "rbp-nas-archive.service").is_file()
    assert (systemd / "rbp-nas-archive.timer").is_file()
    assert result["state"] == "archive-units-installed-inactive"
    assert result["systemd_reloaded"] is False
    assert result["timer_enabled"] is False
    assert result["timer_started"] is False


def test_archive_unit_validation_failure_rolls_back_both_units(tmp_path, monkeypatch):
    systemd, _, backup = setup_config_tree(tmp_path)
    def reject_timer(path):
        if path.name.endswith(".timer"):
            raise configuration.validators.CandidateValidationError("timer rejected")
        return {"valid": True}
    monkeypatch.setattr(configuration.validators, "validate_systemd_candidate", reject_timer)
    with pytest.raises(configuration.ConfigurationInstallError, match="timer rejected"):
        configuration.install_archive_unit_candidates(
            "[Unit]\\nDescription=Archive worker\\n",
            "[Unit]\\nDescription=Archive timer\\n",
            confirmation="INSTALL RBP-NAS ARCHIVE UNITS",
            systemd_dir=systemd, backup_root=backup,
        )
    assert not (systemd / "rbp-nas-archive.service").exists()
    assert not (systemd / "rbp-nas-archive.timer").exists()


def test_archive_unit_partial_existing_pair_is_not_repaired(tmp_path):
    systemd, _, backup = setup_config_tree(tmp_path)
    (systemd / "rbp-nas-archive.service").write_text("existing")
    with pytest.raises(configuration.ConfigurationInstallError, match="Only part"):
        configuration.install_archive_unit_candidates(
            "[Unit]\\nDescription=Archive worker\\n",
            "[Unit]\\nDescription=Archive timer\\n",
            confirmation="INSTALL RBP-NAS ARCHIVE UNITS",
            systemd_dir=systemd, backup_root=backup,
        )
    assert (systemd / "rbp-nas-archive.service").read_text() == "existing"
