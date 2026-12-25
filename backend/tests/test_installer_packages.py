import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from types import SimpleNamespace

import pytest

from installer import packages


def test_package_status_reports_exact_missing_prerequisites(monkeypatch):
    monkeypatch.setattr(packages.os.path, "isfile", lambda path: True)
    def runner(command, **kwargs):
        package = command[-1]
        return SimpleNamespace(returncode=0, stdout="installed" if package != "sudo" else "config-files")
    status = packages.package_status(runner=runner)
    assert status["missing"] == ["sudo"]
    assert status["installed"] == ["python3", "python3-venv", "util-linux", "systemd", "rsync"]


def test_install_requires_exact_confirmation_and_root(monkeypatch):
    monkeypatch.setattr(packages.os, "geteuid", lambda: 1000)
    with pytest.raises(packages.PackageInstallError, match="confirmation"):
        packages.install_prerequisites(confirmation="yes")
    with pytest.raises(packages.PackageInstallError, match="root"):
        packages.install_prerequisites(confirmation=packages.CONFIRMATION)


def test_install_only_missing_packages_without_upgrades(monkeypatch):
    monkeypatch.setattr(packages.os, "geteuid", lambda: 0)
    monkeypatch.setattr(packages.os.path, "isfile", lambda path: True)
    installed = {"python3", "python3-venv", "util-linux", "systemd"}
    calls = []
    def runner(command, **kwargs):
        calls.append((command, kwargs))
        if command[0] == packages.DPKG_QUERY:
            package = command[-1]
            return SimpleNamespace(returncode=0, stdout="installed" if package in installed else "not-installed")
        if command[0] == packages.APT_GET:
            assert "--no-upgrade" in command
            assert "--no-remove" in command
            assert "--no-install-recommends" in command
            assert command[-2:] == ["sudo", "rsync"]
            installed.update({"sudo", "rsync"})
            assert kwargs["env"]["DEBIAN_FRONTEND"] == "noninteractive"
            return SimpleNamespace(returncode=0, stdout="")
        raise AssertionError(command)
    result = packages.install_prerequisites(confirmation=packages.CONFIRMATION, runner=runner)
    assert result["state"] == "prerequisites-installed"
    assert result["missing"] == []
    assert result["packages_upgraded"] is False
    assert sum(command[0] == packages.APT_GET for command, _ in calls) == 1


def test_install_does_not_run_apt_when_all_packages_exist(monkeypatch):
    monkeypatch.setattr(packages.os, "geteuid", lambda: 0)
    monkeypatch.setattr(packages.os.path, "isfile", lambda path: True)
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="installed")
    result = packages.install_prerequisites(confirmation=packages.CONFIRMATION, runner=runner)
    assert result["state"] == "prerequisites-already-installed"
    assert not any(command[0] == packages.APT_GET for command in calls)


def test_preflight_blocks_missing_core_os_packages(tmp_path):
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace
    script = Path(__file__).resolve().parents[2] / "installer" / "preflight.py"
    spec = importlib.util.spec_from_file_location("preflight_packages_test", script)
    preflight = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(preflight)
    root = tmp_path / "root"
    proc = tmp_path / "proc"
    (root / "etc").mkdir(parents=True)
    (root / "run/systemd/system").mkdir(parents=True)
    (proc / "1").mkdir(parents=True)
    (proc / "device-tree").mkdir(parents=True)
    (root / "etc/os-release").write_text('PRETTY_NAME="Raspberry Pi OS 13"\nID=debian\nVERSION_ID="13"\nVERSION_CODENAME=trixie\n')
    (root / "etc/rpi-issue").write_text("Raspberry Pi OS")
    (proc / "1/comm").write_text("systemd")
    (proc / "meminfo").write_text("MemTotal: 1048576 kB")
    (proc / "device-tree/model").write_bytes(b"Raspberry Pi 4 Model B\\0")
    def command(argv, timeout=3):
        if argv[0].endswith("dpkg-query"):
            return SimpleNamespace(returncode=0, stdout="not-installed" if argv[-1] == "python3-venv" else "installed")
        return SimpleNamespace(returncode=0, stdout="")
    report = preflight.collect_preflight(
        system_root=root, proc_root=proc, machine="aarch64",
        disk_usage_fn=lambda _: SimpleNamespace(free=2 * 1024**3),
        which_fn=lambda name: "/usr/bin/" + name if name in {"apt-get", "dpkg-query", "ss"} else None,
        command_fn=command, network_fn=lambda: (True, "online"),
    )
    item = next(item for item in report["checks"] if item["id"] == "os_prerequisites")
    assert item["status"] == "fail"
    assert "python3-venv" in item["detail"]
    assert report["can_install"] is False


def test_failed_apt_install_is_reported_and_never_claims_success(monkeypatch):
    monkeypatch.setattr(packages.os, "geteuid", lambda: 0)
    monkeypatch.setattr(packages.os.path, "isfile", lambda path: True)
    def runner(command, **kwargs):
        if command[0] == packages.DPKG_QUERY:
            return SimpleNamespace(returncode=1, stdout="")
        return SimpleNamespace(returncode=100, stdout="", stderr="package installation failed")
    with pytest.raises(packages.PackageInstallError):
        packages.install_prerequisites(confirmation=packages.CONFIRMATION, runner=runner)
