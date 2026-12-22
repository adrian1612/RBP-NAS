import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from installer import activation, sudoers


def _fixture(tmp_path, monkeypatch):
    systemd = tmp_path / "systemd"
    sudoers_live = tmp_path / "sudoers-live"
    candidate_parent = tmp_path / "candidates-parent"
    candidate_dir = candidate_parent / "sudoers"
    env_dir = tmp_path / "config"
    backup = tmp_path / "backups"
    for directory in (systemd, sudoers_live, candidate_parent, candidate_dir, env_dir):
        directory.mkdir()
    unit = systemd / "rbp-nas.service"
    unit.write_text("[Unit]\nDescription=RBP-NAS USB Storage Manager\n[Service]\nUser=admin\n")
    unit.chmod(0o644)
    candidate = candidate_dir / "rbp-nas"
    candidate.write_text(sudoers.render_sudoers_policy("admin"))
    candidate.chmod(0o440)
    env = env_dir / "rbp-nas.env"
    env.write_text("NAS_SECRET_KEY=do-not-print\nNAS_COOKIE_SECURE=false\n")
    env.chmod(0o640)
    monkeypatch.setattr(activation.validators, "validate_systemd_candidate", lambda path: {"valid": True})
    monkeypatch.setattr(activation.validators, "validate_sudoers_candidate", lambda path: {"valid": True})
    return {
        "username": "admin", "expected_unit_content": unit.read_text(),
        "confirmation": activation.CONFIRMATION_PHRASE,
        "systemd_dir": systemd, "sudoers_candidate_dir": candidate_dir,
        "sudoers_live_dir": sudoers_live, "environment_path": env,
        "backup_root": backup, "effective_uid": 0,
    }, unit, candidate, env, sudoers_live / "rbp-nas"


class Runner:
    def __init__(self, fail_at=None, cleanup_failure=False):
        self.commands = []
        self.fail_at = fail_at
        self.cleanup_failure = cleanup_failure

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        if self.cleanup_failure and command[:3] == ["/usr/bin/systemctl", "disable", "--now"]:
            return SimpleNamespace(returncode=1, stdout="", stderr="cleanup failure")
        if self.fail_at and any(self.fail_at in part for part in command):
            return SimpleNamespace(returncode=1, stdout="", stderr="injected failure")
        return SimpleNamespace(returncode=0, stdout="allowed", stderr="")


GOOD_HEALTH = lambda url, timeout: json.dumps({"status": "ok", "service": "rbp-nas-api"})


def test_activation_publishes_policy_checks_permissions_starts_and_health_checks(tmp_path, monkeypatch):
    args, unit, candidate, env, live_policy = _fixture(tmp_path, monkeypatch)
    runner = Runner()
    result = activation.activate_services(**args, runner=runner, health_checker=GOOD_HEALTH)
    assert result["state"] == "service-active-and-healthy"
    assert result["listen_address"] == "127.0.0.1"
    assert live_policy.read_text() == candidate.read_text()
    assert "NAS_SECRET_KEY=do-not-print" in env.read_text()
    assert "NAS_HOST=127.0.0.1" in env.read_text()
    assert len([cmd for cmd in runner.commands if cmd[1:4] == ["-n", "-l", "-U"]]) == 9
    assert ["/usr/bin/systemctl", "enable", "--now", "rbp-nas.service"] in runner.commands
    assert unit.exists()


def test_activation_accepts_explicit_tailscale_address(tmp_path, monkeypatch):
    args, _, _, env, _ = _fixture(tmp_path, monkeypatch)
    activation.activate_services(**args, listen_address="100.100.17.64", runner=Runner(), health_checker=GOOD_HEALTH)
    assert "NAS_HOST=100.100.17.64" in env.read_text()


def test_activation_accepts_explicit_private_lan_address(tmp_path, monkeypatch):
    args, _, _, env, _ = _fixture(tmp_path, monkeypatch)
    activation.activate_services(**args, listen_address="192.168.1.20", runner=Runner(), health_checker=GOOD_HEALTH)
    assert "NAS_HOST=192.168.1.20" in env.read_text()


@pytest.mark.parametrize("address", ["0.0.0.0", "::", "8.8.8.8", "example.com", "169.254.1.2", "224.0.0.1"])
def test_activation_rejects_unsafe_listen_addresses(tmp_path, monkeypatch, address):
    args, _, _, _, _ = _fixture(tmp_path, monkeypatch)
    with pytest.raises(activation.ActivationError):
        activation.activate_services(**args, listen_address=address, runner=Runner(), health_checker=GOOD_HEALTH)


@pytest.mark.parametrize("failure", ["visudo", "rbp-nas-storage", "daemon-reload", "enable", "is-active"])
def test_activation_rolls_back_policy_and_environment_after_stage_failure(tmp_path, monkeypatch, failure):
    args, _, _, env, live_policy = _fixture(tmp_path, monkeypatch)
    runner = Runner(fail_at=failure)
    with pytest.raises(activation.ActivationError, match="rolled back"):
        activation.activate_services(**args, runner=runner, health_checker=GOOD_HEALTH)
    assert not live_policy.exists()
    assert "NAS_HOST=" not in env.read_text()


def test_activation_health_failure_stops_service_and_rolls_back(tmp_path, monkeypatch):
    args, _, _, env, live_policy = _fixture(tmp_path, monkeypatch)
    runner = Runner()
    with pytest.raises(activation.ActivationError, match="rolled back"):
        activation.activate_services(**args, runner=runner, health_checker=lambda url, timeout: b'{"status":"bad"}')
    assert ["/usr/bin/systemctl", "disable", "--now", "rbp-nas.service"] in runner.commands
    assert not live_policy.exists()
    assert "NAS_HOST=" not in env.read_text()


def test_activation_preserves_journal_when_service_cleanup_fails(tmp_path, monkeypatch):
    args, _, _, env, live_policy = _fixture(tmp_path, monkeypatch)
    runner = Runner(fail_at="enable", cleanup_failure=True)
    with pytest.raises(activation.ActivationError, match="rollback is incomplete"):
        activation.activate_services(**args, runner=runner, health_checker=GOOD_HEALTH)
    assert live_policy.exists()
    assert "NAS_HOST=127.0.0.1" in env.read_text()
    assert list((tmp_path / "backups").glob("*/transaction.json"))


def test_activation_requires_confirmation_and_root(tmp_path, monkeypatch):
    args, _, _, _, _ = _fixture(tmp_path, monkeypatch)
    with pytest.raises(activation.ActivationError, match="confirmation"):
        activation.activate_services(**{**args, "confirmation": "wrong"}, runner=Runner())
    with pytest.raises(activation.ActivationError, match="root"):
        activation.activate_services(**{**args, "effective_uid": 1000}, runner=Runner())


def test_activation_refuses_existing_live_policy(tmp_path, monkeypatch):
    args, _, _, _, live_policy = _fixture(tmp_path, monkeypatch)
    live_policy.write_text("existing policy")
    with pytest.raises(activation.ActivationError, match="unsafe type"):
        activation.activate_services(**args, runner=Runner(), health_checker=GOOD_HEALTH)


def test_already_active_service_rerun_is_verified_no_op(tmp_path, monkeypatch):
    args, _, candidate, env, live_policy = _fixture(tmp_path, monkeypatch)
    runner = Runner()
    first = activation.activate_services(**args, runner=runner, health_checker=GOOD_HEALTH)
    env_after_first = env.read_bytes()
    runner.commands.clear()
    second = activation.activate_services(**args, runner=runner, health_checker=GOOD_HEALTH)
    assert first["state"] == "service-active-and-healthy"
    assert second["state"] == "service-already-active-and-healthy"
    assert second["host_modified"] is False
    assert env.read_bytes() == env_after_first
    assert live_policy.read_bytes() == candidate.read_bytes()
    assert ["/usr/bin/systemctl", "is-enabled", "--quiet", "rbp-nas.service"] in runner.commands
    assert ["/usr/bin/systemctl", "is-active", "--quiet", "rbp-nas.service"] in runner.commands
    assert not any("daemon-reload" in command for command in runner.commands)
    assert not any(command[:2] == ["/usr/bin/systemctl", "enable"] for command in runner.commands)


def test_existing_policy_with_inactive_service_is_not_auto_repaired(tmp_path, monkeypatch):
    args, _, candidate, env, live_policy = _fixture(tmp_path, monkeypatch)
    runner = Runner()
    activation.activate_services(**args, runner=runner, health_checker=GOOD_HEALTH)
    runner.fail_at = "is-active"
    with pytest.raises(activation.ActivationError, match="automatic repair is disabled"):
        activation.activate_services(**args, runner=runner, health_checker=GOOD_HEALTH)
    assert live_policy.read_bytes() == candidate.read_bytes()
    assert "NAS_HOST=127.0.0.1" in env.read_text()
    assert not any(command[:2] == ["/usr/bin/systemctl", "enable"] for command in runner.commands[-10:])


def test_activation_refuses_modified_systemd_unit(tmp_path, monkeypatch):
    args, unit, _, _, _ = _fixture(tmp_path, monkeypatch)
    unit.write_text(unit.read_text() + "ExecStart=/bin/sh\n")
    with pytest.raises(activation.ActivationError, match="differs from the verified"):
        activation.activate_services(**args, runner=Runner(), health_checker=GOOD_HEALTH)


def test_activation_rejects_group_writable_environment(tmp_path, monkeypatch):
    args, _, _, env, _ = _fixture(tmp_path, monkeypatch)
    env.chmod(0o660)
    with pytest.raises(activation.ActivationError, match="group-writable"):
        activation.activate_services(**args, runner=Runner(), health_checker=GOOD_HEALTH)


def test_activation_refuses_noncanonical_candidate(tmp_path, monkeypatch):
    args, _, candidate, _, _ = _fixture(tmp_path, monkeypatch)
    candidate.unlink()
    candidate.write_text("admin ALL=(root) NOPASSWD: ALL\n")
    candidate.chmod(0o440)
    with pytest.raises(activation.ActivationError, match="fixed least-privilege"):
        activation.activate_services(**args, runner=Runner(), health_checker=GOOD_HEALTH)


def test_activation_invalid_health_payload_rolls_back(tmp_path, monkeypatch):
    args, _, _, env, live_policy = _fixture(tmp_path, monkeypatch)
    with pytest.raises(activation.ActivationError, match="rolled back"):
        activation.activate_services(**args, runner=Runner(), health_checker=lambda url, timeout: b"not-json")
    assert not live_policy.exists()
    assert "NAS_HOST=" not in env.read_text()
