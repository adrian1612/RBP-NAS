import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


MODULE_PATH = Path(__file__).resolve().parents[2] / "installer" / "validators.py"
SPEC = importlib.util.spec_from_file_location("rbp_nas_installer_validators", MODULE_PATH)
validators = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = validators
SPEC.loader.exec_module(validators)


def setup_candidate(tmp_path, monkeypatch, kind, name, content):
    parent = tmp_path / kind
    parent.mkdir(mode=0o700)
    if kind == "systemd":
        monkeypatch.setattr(validators, "SYSTEMD_UNIT_DIR", parent)
    else:
        monkeypatch.setattr(validators, "SUDOERS_CANDIDATE_DIR", parent)
    path = parent / name
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)
    return path


def test_systemd_candidate_runs_fixed_validator_without_activation(tmp_path, monkeypatch):
    path = setup_candidate(tmp_path, monkeypatch, "systemd", "rbp-nas.service", "[Service]\n")
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(validators.subprocess, "run", run)
    assert validators.validate_systemd_candidate(path)["valid"] is True
    assert calls[0][0] == [validators.SYSTEMD_ANALYZE, "verify", str(path)]
    assert calls[0][1]["timeout"] == validators.VALIDATION_TIMEOUT_SECONDS
    assert calls[0][1]["check"] is False


def test_sudoers_candidate_runs_visudo_check_only(tmp_path, monkeypatch):
    path = setup_candidate(tmp_path, monkeypatch, "sudoers", "rbp-nas", "admin ALL=(root) NOPASSWD: /usr/local/libexec/rbp-nas-storage status\n")
    calls = []
    monkeypatch.setattr(
        validators.subprocess, "run",
        lambda args, **kwargs: (calls.append((args, kwargs)) or SimpleNamespace(returncode=0, stdout="", stderr="")),
    )
    assert validators.validate_sudoers_candidate(path)["valid"] is True
    assert calls[0][0] == [validators.VISUDO, "-cf", str(path)]


@pytest.mark.parametrize("content", [
    "#include /tmp/other-policy",
    "@include /tmp/other-policy",
    "#includedir /tmp/policies",
])
def test_sudoers_candidate_rejects_policy_includes(tmp_path, monkeypatch, content):
    path = setup_candidate(tmp_path, monkeypatch, "sudoers", "rbp-nas", content)
    monkeypatch.setattr(validators.subprocess, "run", lambda *a, **k: pytest.fail("visudo must not run"))
    with pytest.raises(validators.CandidateValidationError, match="must not include"):
        validators.validate_sudoers_candidate(path)


def test_validator_failure_is_reported_without_running_shell(tmp_path, monkeypatch):
    path = setup_candidate(tmp_path, monkeypatch, "systemd", "rbp-nas.service", "[Service]\n")
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=1, stdout="", stderr="invalid unit")

    monkeypatch.setattr(validators.subprocess, "run", run)
    with pytest.raises(validators.CandidateValidationError, match="invalid unit"):
        validators.validate_systemd_candidate(path)
    assert len(calls) == 1


def test_validator_timeout_and_missing_binary_fail_closed(tmp_path, monkeypatch):
    path = setup_candidate(tmp_path, monkeypatch, "systemd", "rbp-nas.service", "[Service]\n")

    def timeout(*args, **kwargs):
        raise validators.subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(validators.subprocess, "run", timeout)
    with pytest.raises(validators.CandidateValidationError, match="timed out"):
        validators.validate_systemd_candidate(path)

    def missing(*args, **kwargs):
        raise FileNotFoundError("validator missing")

    monkeypatch.setattr(validators.subprocess, "run", missing)
    with pytest.raises(validators.CandidateValidationError, match="unavailable"):
        validators.validate_systemd_candidate(path)


def test_validator_rejects_symlinks_and_group_writable_candidates(tmp_path, monkeypatch):
    parent = tmp_path / "systemd"
    parent.mkdir()
    monkeypatch.setattr(validators, "SYSTEMD_UNIT_DIR", parent)
    real = parent / "real.service"
    real.write_text("[Service]\n")
    link = parent / "linked.service"
    link.symlink_to(real)
    with pytest.raises(validators.CandidateValidationError, match="regular file"):
        validators.validate_systemd_candidate(link)

    real.chmod(0o664)
    with pytest.raises(validators.CandidateValidationError, match="writable"):
        validators.validate_systemd_candidate(real)


def test_validator_rejects_candidate_outside_expected_directory(tmp_path, monkeypatch):
    parent = tmp_path / "systemd"
    parent.mkdir()
    monkeypatch.setattr(validators, "SYSTEMD_UNIT_DIR", parent)
    outside = tmp_path / "elsewhere.service"
    outside.write_text("[Service]\n")
    with pytest.raises(validators.CandidateValidationError, match="designated"):
        validators.validate_systemd_candidate(outside)


def test_systemd_timer_candidate_runs_same_fixed_validator(tmp_path, monkeypatch):
    path = setup_candidate(tmp_path, monkeypatch, "systemd", "rbp-nas-archive.timer", "[Timer]\\n")
    calls = []
    monkeypatch.setattr(
        validators.subprocess, "run",
        lambda args, **kwargs: (calls.append(args) or SimpleNamespace(returncode=0, stdout="", stderr="")),
    )
    assert validators.validate_systemd_candidate(path)["valid"] is True
    assert calls == [[validators.SYSTEMD_ANALYZE, "verify", str(path)]]


def test_systemd_validator_rejects_unsupported_unit_suffix(tmp_path, monkeypatch):
    path = setup_candidate(tmp_path, monkeypatch, "systemd", "rbp-nas.socket", "[Socket]\\n")
    monkeypatch.setattr(validators.subprocess, "run", lambda *a, **k: pytest.fail("systemd-analyze must not run"))
    with pytest.raises(validators.CandidateValidationError, match="Only reviewed"):
        validators.validate_systemd_candidate(path)
