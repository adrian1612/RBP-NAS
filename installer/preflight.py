#!/usr/bin/env python3
"""Read-only RBP-NAS host preflight. This module never changes host state."""
import argparse
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path


MIN_MEMORY_BYTES = 512 * 1024 * 1024
MIN_FREE_BYTES = 1024 * 1024 * 1024
DASHBOARD_PORT = 5000
KNOWN_SERVICE_PATTERNS = ("smbd.service", "samba.service", "syncthing@", "tailscaled.service", "pigallery2.service")


def read_os_release(path):
    values = {}
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key] = value.strip().strip('"').strip("'")
    except OSError:
        return {}
    return values


def read_memory_bytes(path):
    try:
        content = Path(path).read_text(encoding="ascii")
    except OSError:
        return None
    match = re.search(r"^MemTotal:\s+(\d+)\s+kB$", content, re.MULTILINE)
    return int(match.group(1)) * 1024 if match else None


def command_result(command, timeout=3):
    try:
        return subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=timeout
        )
    except (OSError, subprocess.SubprocessError):
        return None


def check_network():
    try:
        addresses = socket.getaddrinfo("deb.debian.org", 443, type=socket.SOCK_STREAM)
        if not addresses:
            return False, "DNS lookup for deb.debian.org returned no addresses."
        with socket.create_connection(("deb.debian.org", 443), timeout=3):
            return True, "DNS and outbound HTTPS connectivity are available."
    except OSError as exc:
        return False, f"Could not reach deb.debian.org over HTTPS ({exc.__class__.__name__})."


def result(check_id, label, status, detail, *, blocking=None):
    if blocking is None:
        blocking = status == "fail"
    return {
        "id": check_id,
        "label": label,
        "status": status,
        "blocking": bool(blocking),
        "detail": str(detail),
    }


def parse_listening_ports(output):
    ports = set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        local = fields[3]
        match = re.search(r":(\d+)$", local)
        if match:
            ports.add(int(match.group(1)))
    return ports


def collect_preflight(
    *,
    system_root="/",
    proc_root="/proc",
    machine=None,
    disk_usage_fn=shutil.disk_usage,
    which_fn=shutil.which,
    command_fn=command_result,
    network_fn=check_network,
):
    """Collect read-only checks. Dependencies are injectable for unprivileged CI."""
    root = Path(system_root)
    proc = Path(proc_root)
    checks = []

    release = read_os_release(root / "etc/os-release")
    codename = release.get("VERSION_CODENAME", "").lower()
    version = release.get("VERSION_ID", "")
    distro_ok = release.get("ID", "").lower() in {"debian", "raspbian"} and (
        version.startswith("13") or codename == "trixie"
    )
    pi_marker = (root / "etc/rpi-issue").is_file() or "raspberry pi os" in release.get("PRETTY_NAME", "").lower()
    if distro_ok and pi_marker:
        checks.append(result("os", "Operating system", "pass", f"{release.get('PRETTY_NAME', 'Raspberry Pi OS')} ({codename or version})."))
    elif distro_ok:
        checks.append(result("os", "Operating system", "fail", "Debian 13 (Trixie) was detected, but the Raspberry Pi OS marker is missing. Use a supported Raspberry Pi OS image."))
    else:
        checks.append(result("os", "Operating system", "fail", "RBP-NAS initial installer target is 64-bit Raspberry Pi OS based on Debian 13 (Trixie). Detected: " + (release.get("PRETTY_NAME") or "unknown OS") + "."))

    architecture = machine or platform.machine()
    if architecture in {"aarch64", "arm64"}:
        checks.append(result("architecture", "CPU architecture", "pass", f"{architecture} (64-bit ARM)."))
    else:
        checks.append(result("architecture", "CPU architecture", "fail", f"{architecture} detected; the initial installer target is 64-bit ARM (aarch64)."))

    pid1 = ""
    try:
        pid1 = (proc / "1/comm").read_text(encoding="ascii").strip()
    except OSError:
        pass
    systemd_runtime = (root / "run/systemd/system").is_dir()
    if pid1 == "systemd" and systemd_runtime:
        checks.append(result("systemd", "systemd", "pass", "systemd is PID 1 and its runtime directory is present."))
    else:
        checks.append(result("systemd", "systemd", "fail", "systemd must be PID 1 with /run/systemd/system available."))

    apt = which_fn("apt-get")
    if apt:
        checks.append(result("package_manager", "Package manager", "pass", f"apt-get found at {apt}."))
    else:
        checks.append(result("package_manager", "Package manager", "fail", "apt-get was not found; the initial installer requires the Debian package manager."))

    dpkg_query = which_fn("dpkg-query")
    required_packages = ("python3", "python3-venv", "sudo", "util-linux", "systemd", "rsync")
    if dpkg_query:
        missing_packages = []
        package_probe_failed = False
        for package in required_packages:
            package_result = command_fn([dpkg_query, "-W", "-f=${db:Status-Status}", package])
            if package_result is None or package_result.returncode != 0:
                missing_packages.append(package)
            elif package_result.stdout.strip() != "installed":
                missing_packages.append(package)
        if missing_packages:
            checks.append(result(
                "os_prerequisites", "OS prerequisites", "fail",
                "Missing required Debian packages: " + ", ".join(missing_packages)
                + ". Install only these packages with: sudo python3 installer/packages.py --install --confirm 'INSTALL RBP-NAS OS PREREQUISITES'.",
            ))
        else:
            checks.append(result("os_prerequisites", "OS prerequisites", "pass",
                                 "Python venv, sudo, util-linux, systemd, and rsync prerequisites are installed."))
    else:
        checks.append(result("os_prerequisites", "OS prerequisites", "fail",
                             "dpkg-query is unavailable; verify/install python3, python3-venv, sudo, util-linux, systemd, and rsync."))

    memory = read_memory_bytes(proc / "meminfo")
    if memory is None:
        checks.append(result("memory", "Physical memory", "fail", "Unable to read MemTotal from /proc/meminfo."))
    elif memory < MIN_MEMORY_BYTES:
        checks.append(result("memory", "Physical memory", "fail", f"{memory // (1024 * 1024)} MiB detected; the provisional minimum is {MIN_MEMORY_BYTES // (1024 * 1024)} MiB."))
    else:
        checks.append(result("memory", "Physical memory", "pass", f"{memory // (1024 * 1024)} MiB detected; provisional minimum is {MIN_MEMORY_BYTES // (1024 * 1024)} MiB."))

    try:
        free = disk_usage_fn(root).free
    except OSError:
        free = None
    if free is None:
        checks.append(result("disk_space", "Root filesystem free space", "fail", "Unable to determine free space on the root filesystem."))
    elif free < MIN_FREE_BYTES:
        checks.append(result("disk_space", "Root filesystem free space", "fail", f"{free // (1024 * 1024)} MiB free; at least {MIN_FREE_BYTES // (1024 * 1024)} MiB is required for the initial core installation."))
    else:
        checks.append(result("disk_space", "Root filesystem free space", "pass", f"{free // (1024 * 1024)} MiB free."))

    network_ok, network_detail = network_fn()
    checks.append(result("network", "Network access", "pass" if network_ok else "fail", network_detail))

    model = ""
    for candidate in (proc / "device-tree/model",):
        try:
            model = candidate.read_bytes().decode("utf-8", errors="replace").strip("\x00\n ")
            if model:
                break
        except OSError:
            continue
    if model and "raspberry pi" in model.lower():
        checks.append(result("hardware", "Raspberry Pi model", "warn", f"{model}. Model-specific compatibility still requires validation; see the published compatibility matrix.", blocking=False))
    else:
        checks.append(result("hardware", "Raspberry Pi model", "warn", "Could not confirm a Raspberry Pi model from device-tree. Hardware compatibility is not established by this preflight.", blocking=False))

    ss = which_fn("ss")
    listening_ports = set()
    if ss:
        output = command_fn([ss, "-H", "-ltn"])
        if output and output.returncode == 0:
            listening_ports = parse_listening_ports(output.stdout)
    port_scan = command_fn([ss, "-H", "-ltn"]) if ss else None
    if port_scan and port_scan.returncode == 0:
        listening_ports = parse_listening_ports(port_scan.stdout)
        if DASHBOARD_PORT in listening_ports:
            state = command_fn(["systemctl", "is-active", "rbp-nas.service"])
            if state and state.returncode == 0 and state.stdout.strip() == "active":
                checks.append(result("dashboard_port", "Dashboard port", "warn", f"Port {DASHBOARD_PORT} is already used by the active RBP-NAS service; an installer rerun must preserve and update it safely.", blocking=False))
            else:
                checks.append(result("dashboard_port", "Dashboard port", "fail", f"TCP port {DASHBOARD_PORT} is already in use by another process. Resolve the conflict before installation."))
        else:
            checks.append(result("dashboard_port", "Dashboard port", "pass", f"TCP port {DASHBOARD_PORT} is available."))
    else:
        checks.append(result("dashboard_port", "Dashboard port", "warn", "TCP listener inspection is unavailable; dashboard port availability could not be verified.", blocking=False))

    detected_services = []
    active_units = command_fn(["systemctl", "list-units", "--type=service", "--state=active", "--no-legend"])
    if active_units and active_units.returncode == 0:
        for line in active_units.stdout.splitlines():
            fields = line.split()
            if fields and any(fields[0].startswith(pattern) for pattern in KNOWN_SERVICE_PATTERNS):
                detected_services.append(fields[0])
        if detected_services:
            checks.append(result("existing_services", "Existing services", "warn", "Active services detected (adoption candidates; no configuration will be changed during preflight): " + ", ".join(detected_services), blocking=False))
        else:
            checks.append(result("existing_services", "Existing services", "pass", "No known optional service units were detected as active."))
    else:
        checks.append(result("existing_services", "Existing services", "warn", "Unable to inspect active systemd services; existing services must be reviewed before installation.", blocking=False))

    mount_scan = command_fn(["findmnt", "--noheadings", "--raw", "--output", "SOURCE,TARGET,FSTYPE"])
    if mount_scan and mount_scan.returncode == 0:
        mounted_data = []
        for line in mount_scan.stdout.splitlines():
            fields = line.split(None, 2)
            if len(fields) >= 2 and (fields[0].startswith("/dev/") or fields[0].startswith("UUID=")):
                mounted_data.append(f"{fields[1]} ({fields[0]})")
        if mounted_data:
            checks.append(result("existing_mounts", "Existing data mounts", "warn", "Mounted block devices were found; they are informational only and will not be modified: " + "; ".join(mounted_data[:10]), blocking=False))
        else:
            checks.append(result("existing_mounts", "Existing data mounts", "pass", "No mounted block-device data volumes were reported."))
    else:
        checks.append(result("existing_mounts", "Existing data mounts", "warn", "Unable to inspect current mounts; do not proceed until existing storage has been reviewed.", blocking=False))

    blocking = [item for item in checks if item["blocking"]]
    return {
        "product": "RBP-NAS",
        "mode": "read-only",
        "supported_target": "64-bit Raspberry Pi OS / Debian 13 (Trixie) on aarch64",
        "can_install": not blocking,
        "summary": {
            "passed": sum(item["status"] == "pass" for item in checks),
            "warnings": sum(item["status"] == "warn" for item in checks),
            "failed": sum(item["status"] == "fail" for item in checks),
        },
        "checks": checks,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run a read-only RBP-NAS installation preflight.")
    parser.add_argument("--json", action="store_true", help="Print the complete report as JSON.")
    args = parser.parse_args(argv)
    report = collect_preflight()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("RBP-NAS read-only installation preflight")
        print("No host configuration or storage was changed.\n")
        for item in report["checks"]:
            print(f"[{item['status'].upper():4}] {item['label']}: {item['detail']}")
        summary = report["summary"]
        print(f"\n{summary['passed']} passed, {summary['warnings']} warnings, {summary['failed']} failed.")
        print("Installation preconditions met." if report["can_install"] else "Do not install yet: resolve the blocking checks above.")
    return 0 if report["can_install"] else 1


if __name__ == "__main__":
    sys.exit(main())
