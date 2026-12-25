"""Explicitly confirmed installation of a small, fixed Debian prerequisite set.

This module never upgrades or removes packages and does not install optional NAS
integrations such as Samba, Syncthing, Tailscale, or PiGallery2.
"""
import argparse
import json
import os
import re
import subprocess
import sys


APT_GET = "/usr/bin/apt-get"
DPKG_QUERY = "/usr/bin/dpkg-query"
COMMAND_TIMEOUT = 1200
CONFIRMATION = "INSTALL RBP-NAS OS PREREQUISITES"
REQUIRED_PACKAGES = ("python3", "python3-venv", "sudo", "util-linux", "systemd", "rsync")


class PackageInstallError(RuntimeError):
    """Raised when required host packages cannot be safely provisioned."""


def _run(command, *, timeout=30, env=None):
    try:
        result = subprocess.run(
            command, check=False, capture_output=True, text=True,
            timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise PackageInstallError(f"{command[0]} timed out.") from exc
    except OSError as exc:
        raise PackageInstallError(f"Required package-management executable is unavailable: {command[0]}.") from exc
    if result.returncode != 0:
        detail = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", (result.stderr or result.stdout or "command failed").strip())[:1200]
        raise PackageInstallError(f"{command[0]} failed: {detail}")
    return result


def package_status(*, runner=_run):
    if not os.path.isfile(DPKG_QUERY):
        raise PackageInstallError("dpkg-query is unavailable; this installer supports Debian package management only.")
    installed = []
    missing = []
    for package in REQUIRED_PACKAGES:
        try:
            result = runner([DPKG_QUERY, "-W", "-f=${db:Status-Status}", package])
        except PackageInstallError:
            missing.append(package)
            continue
        if result.returncode == 0 and result.stdout.strip() == "installed":
            installed.append(package)
        else:
            missing.append(package)
    return {"installed": installed, "missing": missing, "required": list(REQUIRED_PACKAGES)}


def install_prerequisites(*, confirmation, runner=_run):
    if confirmation != CONFIRMATION:
        raise PackageInstallError(f"Explicit owner confirmation required: {CONFIRMATION}.")
    if os.geteuid() != 0:
        raise PackageInstallError("OS prerequisite installation must run as root.")
    status = package_status(runner=runner)
    missing = status["missing"]
    if not missing:
        return {"state": "prerequisites-already-installed", **status, "packages_upgraded": False}
    if not os.path.isfile(APT_GET):
        raise PackageInstallError("apt-get is unavailable; no packages were changed.")
    environment = os.environ.copy()
    environment["DEBIAN_FRONTEND"] = "noninteractive"
    runner(
        [APT_GET, "install", "--no-install-recommends", "--no-upgrade", "--no-remove", "--yes", "--", *missing],
        timeout=COMMAND_TIMEOUT, env=environment,
    )
    verified = package_status(runner=runner)
    if verified["missing"]:
        raise PackageInstallError("Package manager returned success, but required packages remain missing: " + ", ".join(verified["missing"]))
    return {"state": "prerequisites-installed", **verified, "packages_upgraded": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check or explicitly install RBP-NAS core Debian prerequisites.")
    parser.add_argument("--install", action="store_true", help="Install missing packages; no upgrades or removals.")
    parser.add_argument("--confirm", help=f"Required exact phrase: {CONFIRMATION}")
    args = parser.parse_args(argv)
    try:
        status = package_status()
        if args.install:
            status = install_prerequisites(confirmation=args.confirm)
        print(json.dumps(status, indent=2))
        if status["missing"]:
            print("Missing packages. Review the list, then rerun with --install and the exact confirmation phrase.", file=sys.stderr)
            return 1
    except PackageInstallError as exc:
        print(f"RBP-NAS prerequisite check stopped safely: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
