import json
import os
import sys
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from installer import identity, runtime


def setup_runtime_tree(tmp_path):
    app = tmp_path / "opt/rbp-nas"
    backend = app / "backend"
    config = tmp_path / "etc/rbp-nas"
    backend.mkdir(parents=True)
    config.mkdir(parents=True)
    (backend / "requirements.txt").write_text("Flask>=3.0,<4.0\nwaitress>=3.0,<4.0\n")
    backup = tmp_path / "var/lib/rbp-nas-installer-backups"
    backup.parent.mkdir(parents=True)
    return app, backend, config, backup


def service_identity():
    import pwd
    import grp
    account = pwd.getpwuid(os.getuid())
    group = grp.getgrgid(os.getgid())
    return identity.ServiceIdentity(account.pw_name, account.pw_uid or 1, account.pw_gid, group.gr_name)


def mock_runtime_commands(monkeypatch, *, fail_call=None):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        module = command[command.index("-m") + 1] if "-m" in command else None
        if module == "venv":
            stage = Path(command[-1])
            (stage / "bin").mkdir()
            (stage / "bin/python").write_text("#!/bin/sh\n")
            (stage / "bin/python").chmod(0o755)
        if fail_call == len(calls):
            return SimpleNamespace(returncode=1, stdout="", stderr="injected failure")
        if module == "pip" and "freeze" in command:
            output = "Flask==3.0.0\npip==24.0\n"
        elif "-c" in command:
            output = "3.13.1\n"
        else:
            output = ""
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    monkeypatch.setattr(runtime, "RUNUSER", sys.executable)
    monkeypatch.setattr(runtime, "SYSTEM_PYTHON", sys.executable)
    return calls


def test_runtime_provisions_as_selected_user_and_records_manifest(tmp_path, monkeypatch):
    app, backend, config, backup = setup_runtime_tree(tmp_path)
    state_dir = backup.parent / "rbp-nas"
    calls = mock_runtime_commands(monkeypatch)
    result = runtime.provision_runtime(
        service_identity(), app_dir=app, config_dir=config, state_dir=state_dir, backup_root=backup,
    )
    assert result["state"] == "runtime-provisioned"
    assert result["service_user"] == service_identity().username
    assert (backend / ".venv/bin/python").is_file()
    manifest = json.loads((config / "runtime-manifest.json").read_text())
    assert manifest["service_uid"] == service_identity().uid
    assert manifest["python_version"] == "3.13.1"
    assert manifest["installed_packages"] == ["Flask==3.0.0", "pip==24.0"]
    env_file = config / "rbp-nas.env"
    env_text = env_file.read_text()
    assert "NAS_SECRET_KEY=" in env_text
    assert "NAS_ADMIN_PASSWORD" not in env_text
    assert "NAS_REGISTRY_PATH=" in env_text
    assert "NAS_AUTH_FILE=" in env_text
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o640
    assert len(calls) == 5
    assert all(call[0] == sys.executable and "--user" in call for call in calls)


def test_existing_runtime_is_never_overwritten(tmp_path, monkeypatch):
    app, backend, config, backup = setup_runtime_tree(tmp_path)
    (backend / ".venv").mkdir()
    with pytest.raises(runtime.RuntimeProvisionError, match="partial or contains symlinks"):
        runtime.provision_runtime(
            service_identity(), app_dir=app, config_dir=config, state_dir=backup.parent / "rbp-nas", backup_root=backup,
        )
    assert not (config / "runtime-manifest.json").exists()
    assert not (config / "rbp-nas.env").exists()


def test_identical_runtime_rerun_verifies_and_does_not_rotate_secrets(tmp_path, monkeypatch):
    app, backend, config, backup = setup_runtime_tree(tmp_path)
    state_dir = backup.parent / "rbp-nas"
    mock_runtime_commands(monkeypatch)
    first = runtime.provision_runtime(
        service_identity(), app_dir=app, config_dir=config, state_dir=state_dir, backup_root=backup,
    )
    secret_before = (config / "rbp-nas.env").read_text()
    calls = mock_runtime_commands(monkeypatch)
    second = runtime.provision_runtime(
        service_identity(), app_dir=app, config_dir=config, state_dir=state_dir, backup_root=backup,
    )
    assert first["state"] == "runtime-provisioned"
    assert second["state"] == "runtime-already-current"
    assert second["host_modified"] is False
    assert (config / "rbp-nas.env").read_text() == secret_before
    assert len(calls) == 3
    assert any("pip" in call for call in calls)
    assert any("freeze" in call for call in calls)
    assert any("-c" in call for call in calls)


def test_runtime_rerun_refuses_modified_installed_package_inventory(tmp_path, monkeypatch):
    app, backend, config, backup = setup_runtime_tree(tmp_path)
    state_dir = backup.parent / "rbp-nas"
    mock_runtime_commands(monkeypatch)
    runtime.provision_runtime(
        service_identity(), app_dir=app, config_dir=config, state_dir=state_dir, backup_root=backup,
    )
    def changed_inventory(command, **kwargs):
        if "freeze" in command:
            return SimpleNamespace(returncode=0, stdout="Flask==99.0.0\npip==24.0\n", stderr="")
        if "-c" in command:
            return SimpleNamespace(returncode=0, stdout="3.13.1\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(runtime.subprocess, "run", changed_inventory)
    with pytest.raises(runtime.RuntimeProvisionError, match="package inventory differs"):
        runtime.provision_runtime(
            service_identity(), app_dir=app, config_dir=config, state_dir=state_dir, backup_root=backup,
        )


def test_runtime_rerun_refuses_changed_requirements_without_mutation(tmp_path, monkeypatch):
    app, backend, config, backup = setup_runtime_tree(tmp_path)
    state_dir = backup.parent / "rbp-nas"
    mock_runtime_commands(monkeypatch)
    runtime.provision_runtime(
        service_identity(), app_dir=app, config_dir=config, state_dir=state_dir, backup_root=backup,
    )
    env_before = (config / "rbp-nas.env").read_bytes()
    (backend / "requirements.txt").write_text("Flask==0.1\n")
    with pytest.raises(runtime.RuntimeProvisionError, match="dependency set"):
        runtime.provision_runtime(
            service_identity(), app_dir=app, config_dir=config, state_dir=state_dir, backup_root=backup,
        )
    assert (config / "rbp-nas.env").read_bytes() == env_before


def test_pip_failure_cleans_only_private_staging_runtime(tmp_path, monkeypatch):
    app, backend, config, backup = setup_runtime_tree(tmp_path)
    mock_runtime_commands(monkeypatch, fail_call=2)
    with pytest.raises(runtime.RuntimeProvisionError, match="injected failure"):
        runtime.provision_runtime(
            service_identity(), app_dir=app, config_dir=config, state_dir=backup.parent / "rbp-nas", backup_root=backup,
        )
    assert not (backend / ".venv").exists()
    assert not list(backend.glob(".venv.staging-*"))


def test_requirements_options_and_direct_urls_are_rejected(tmp_path):
    path = tmp_path / "requirements.txt"
    for value in ("--index-url https://example.invalid", "-r other.txt", "https://example.invalid/pkg.whl", "git+https://example.invalid/repo"):
        path.write_text(value + "\n")
        with pytest.raises(runtime.RuntimeProvisionError, match="package specifiers"):
            runtime._requirements(path)


def test_runtime_manifest_write_failure_removes_new_runtime(tmp_path, monkeypatch):
    app, backend, config, backup = setup_runtime_tree(tmp_path)
    mock_runtime_commands(monkeypatch)
    original = runtime.FileTransaction.replace_file

    def fail_manifest(self, target, content, **kwargs):
        raise OSError("manifest write injected")

    monkeypatch.setattr(runtime.FileTransaction, "replace_file", fail_manifest)
    with pytest.raises(runtime.RuntimeProvisionError, match="manifest write injected"):
        runtime.provision_runtime(
            service_identity(), app_dir=app, config_dir=config, state_dir=backup.parent / "rbp-nas", backup_root=backup,
        )
    assert not (backend / ".venv").exists()
    assert not (config / "runtime-manifest.json").exists()
