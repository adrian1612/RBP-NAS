import importlib.util
from pathlib import Path
from types import SimpleNamespace


SCRIPT = Path(__file__).resolve().parents[2] / "installer" / "preflight.py"
SPEC = importlib.util.spec_from_file_location("rbp_nas_preflight", SCRIPT)
preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preflight)


def make_host(tmp_path, *, memory_mib=1024, free_bytes=2 * 1024**3, ports=""):
    root = tmp_path / "root"
    proc = tmp_path / "proc"
    (root / "etc").mkdir(parents=True)
    (root / "run/systemd/system").mkdir(parents=True)
    (proc / "1").mkdir(parents=True)
    (proc / "device-tree").mkdir(parents=True)
    (root / "etc/os-release").write_text(
        'PRETTY_NAME="Raspberry Pi OS 13 (trixie)"\nID=debian\nVERSION_ID="13"\nVERSION_CODENAME=trixie\n',
        encoding="utf-8",
    )
    (root / "etc/rpi-issue").write_text("Raspberry Pi OS\n", encoding="utf-8")
    (proc / "1/comm").write_text("systemd\n", encoding="ascii")
    (proc / "meminfo").write_text(f"MemTotal:       {memory_mib * 1024} kB\n", encoding="ascii")
    (proc / "device-tree/model").write_bytes(b"Raspberry Pi 3 Model B Rev 1.2\x00")
    commands = []

    def command(command, timeout=3):
        commands.append(command)
        if command[0].endswith("dpkg-query"):
            return SimpleNamespace(returncode=0, stdout="installed")
        if command[0].endswith("/ss"):
            return SimpleNamespace(returncode=0, stdout=ports)
        if command[0].endswith("dpkg-query"):
            return SimpleNamespace(returncode=0, stdout="installed")
        if command[:2] == ["systemctl", "is-active"]:
            return SimpleNamespace(returncode=3, stdout="inactive")
        return SimpleNamespace(returncode=0, stdout="")

    report = preflight.collect_preflight(
        system_root=root,
        proc_root=proc,
        machine="aarch64",
        disk_usage_fn=lambda _: SimpleNamespace(free=free_bytes),
        which_fn=lambda name: f"/usr/bin/{name}" if name in {"apt-get", "ss", "dpkg-query"} else None,
        command_fn=command,
        network_fn=lambda: (True, "network test passed"),
    )
    return report, commands


def test_preflight_passes_supported_host_and_is_read_only(tmp_path):
    report, commands = make_host(tmp_path)
    assert report["can_install"] is True
    assert report["summary"]["failed"] == 0
    assert any(item["id"] == "hardware" and item["status"] == "warn" for item in report["checks"])
    assert all(command[0] in {"/usr/bin/ss", "/usr/bin/dpkg-query", "systemctl", "findmnt"} for command in commands)


def test_preflight_rejects_unsupported_os_and_architecture(tmp_path):
    report, _ = make_host(tmp_path)
    os_release = tmp_path / "root/etc/os-release"
    os_release.write_text('PRETTY_NAME="Debian 12"\nID=debian\nVERSION_ID="12"\nVERSION_CODENAME=bookworm\n')
    report = preflight.collect_preflight(
        system_root=tmp_path / "root",
        proc_root=tmp_path / "proc",
        machine="armv7l",
        disk_usage_fn=lambda _: SimpleNamespace(free=2 * 1024**3),
        which_fn=lambda name: "/usr/bin/apt-get" if name == "apt-get" else None,
        command_fn=lambda *args, **kwargs: SimpleNamespace(returncode=3, stdout="inactive"),
        network_fn=lambda: (True, "network test passed"),
    )
    assert report["can_install"] is False
    assert {item["id"] for item in report["checks"] if item["status"] == "fail"} >= {"os", "architecture"}


def test_preflight_blocks_low_memory_and_low_disk_space(tmp_path):
    report, _ = make_host(tmp_path, memory_mib=256, free_bytes=128 * 1024**2)
    failed = {item["id"] for item in report["checks"] if item["status"] == "fail"}
    assert {"memory", "disk_space"} <= failed
    assert report["can_install"] is False


def test_preflight_blocks_when_required_network_is_unavailable(tmp_path):
    report, _ = make_host(tmp_path)
    report = preflight.collect_preflight(
        system_root=tmp_path / "root",
        proc_root=tmp_path / "proc",
        machine="aarch64",
        disk_usage_fn=lambda _: SimpleNamespace(free=2 * 1024**3),
        which_fn=lambda name: f"/usr/bin/{name}" if name in {"apt-get", "ss", "dpkg-query"} else None,
        command_fn=lambda command, timeout=3: SimpleNamespace(returncode=3, stdout=""),
        network_fn=lambda: (False, "offline"),
    )
    assert report["can_install"] is False
    assert next(item for item in report["checks"] if item["id"] == "network")["status"] == "fail"


def test_preflight_detects_dashboard_port_conflict(tmp_path):
    report, _ = make_host(tmp_path, ports="LISTEN 0 128 0.0.0.0:5000 0.0.0.0:*\n")
    assert report["can_install"] is False
    assert next(item for item in report["checks"] if item["id"] == "dashboard_port")["status"] == "fail"


def test_preflight_warns_about_existing_services_without_blocking(tmp_path):
    root = tmp_path / "root"
    proc = tmp_path / "proc"
    report, _ = make_host(tmp_path)

    def command(command, timeout=3):
        if command[0].endswith("dpkg-query"):
            return SimpleNamespace(returncode=0, stdout="installed")
        if command[:2] == ["systemctl", "list-units"]:
            return SimpleNamespace(returncode=0, stdout="smbd.service loaded active running Samba SMB Daemon\\n")
        return SimpleNamespace(returncode=0, stdout="")

    report = preflight.collect_preflight(
        system_root=root, proc_root=proc, machine="aarch64",
        disk_usage_fn=lambda _: SimpleNamespace(free=2 * 1024**3),
        which_fn=lambda name: f"/usr/bin/{name}" if name in {"apt-get", "ss", "dpkg-query"} else None,
        command_fn=command, network_fn=lambda: (True, "online"),
    )
    item = next(item for item in report["checks"] if item["id"] == "existing_services")
    assert item["status"] == "warn"
    assert item["blocking"] is False
    assert report["can_install"] is True

def test_preflight_reports_existing_mounted_data_without_modifying_it(tmp_path):
    root = tmp_path / "root"
    proc = tmp_path / "proc"
    make_host(tmp_path)

    def command(command, timeout=3):
        if command[0].endswith("dpkg-query"):
            return SimpleNamespace(returncode=0, stdout="installed")
        if command[0] == "findmnt":
            return SimpleNamespace(returncode=0, stdout="/dev/sda1 /mnt/family ntfs3\\n")
        if command[0] == "/usr/bin/ss":
            return SimpleNamespace(returncode=0, stdout="")
        if command[:2] == ["systemctl", "list-units"]:
            return SimpleNamespace(returncode=0, stdout="")
        return SimpleNamespace(returncode=3, stdout="inactive")

    report = preflight.collect_preflight(
        system_root=root, proc_root=proc, machine="aarch64",
        disk_usage_fn=lambda _: SimpleNamespace(free=2 * 1024**3),
        which_fn=lambda name: f"/usr/bin/{name}" if name in {"apt-get", "ss", "dpkg-query"} else None,
        command_fn=command, network_fn=lambda: (True, "online"),
    )
    item = next(item for item in report["checks"] if item["id"] == "existing_mounts")
    assert item["status"] == "warn"
    assert "/mnt/family" in item["detail"]
    assert report["can_install"] is True


def test_preflight_warns_when_mount_inspection_cannot_run(tmp_path):
    report, _ = make_host(tmp_path)
    report = preflight.collect_preflight(
        system_root=tmp_path / "root", proc_root=tmp_path / "proc", machine="aarch64",
        disk_usage_fn=lambda _: SimpleNamespace(free=2 * 1024**3),
        which_fn=lambda name: f"/usr/bin/{name}" if name in {"apt-get", "ss", "dpkg-query"} else None,
        command_fn=lambda command, timeout=3: SimpleNamespace(returncode=1, stdout="") if command[0] == "findmnt" else SimpleNamespace(returncode=0, stdout=""),
        network_fn=lambda: (True, "online"),
    )
    item = next(item for item in report["checks"] if item["id"] == "existing_mounts")
    assert item["status"] == "warn"
    assert item["blocking"] is False
