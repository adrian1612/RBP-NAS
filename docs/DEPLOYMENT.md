> **Deployment status:** This document describes the current staged, manual deployment of the storage-management foundation. It is **not** the future all-in-one RBP-NAS installer. The current repository does not yet install or manage Syncthing, Tailscale, or PiGallery2 as integrated features. Existing installations of those services must be preserved. See [ARCHITECTURE.md](ARCHITECTURE.md), [REQUIREMENTS.md](REQUIREMENTS.md), and [ROADMAP.md](ROADMAP.md) for the target platform and planned installer.
>
> Do not use this guide as evidence that the full platform can be installed on a clean Pi with one command. That capability is a later release gate.

# Production deployment

This guide separates the unprivileged web application from privileged drive and Samba operations. Follow the stages in order; do not install either privileged helper until the web application is running and the spare USB drive has been positively identified.

## Runtime

- Waitress runs Flask as the unprivileged Linux user `admin`.
- Flask serves the compiled React app and API from one origin.
- The service binds to loopback by default. Set `NAS_HOST=0.0.0.0` only for trusted-LAN access.
- No Docker, reverse proxy, or root web process is required.
- Privileged storage and Samba changes are delegated to two fixed helpers, installed separately.

## Stage 1 — Install the web application only

The commands below assume the repository is installed at `/home/admin/apps/rbp-nas` and the existing Linux account is `admin`.

Clone the repository:

    cd /home/admin/apps
    git clone https://github.com/adrian1612/RBP-NAS.git rbp-nas
    cd /home/admin/apps/rbp-nas

Build the frontend:

    cd frontend
    npm install
    npm run build
    cd ..

The repository currently does not include an npm lockfile, so use `npm install` rather than `npm ci`. This matches the frontend CI workflow. npm will create a local lockfile during installation; it is not committed by this deployment step.

Create the Python environment:

    cd backend
    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    cd ..

Create the persistent registry directory and protected environment directory:

    sudo install -d -o admin -g admin -m 0750 /var/lib/rbp-nas
    sudo install -d -o root -g admin -m 0750 /etc/rbp-nas

For the current manual deployment, write the selected account name to a root-owned identity file. The privileged helpers resolve its actual UID/GID through the system account database; do not store numeric IDs here:

    printf '%s\\n' '{"username":"admin"}' | sudo tee /etc/rbp-nas/identity.json >/dev/null
    sudo chown root:root /etc/rbp-nas/identity.json
    sudo chmod 0644 /etc/rbp-nas/identity.json

This file is host configuration, not a secret. Do not make it writable by the web-service account. The current checked-in unit remains specific to the existing `admin` deployment; the future installer will render `deploy/rbp-nas.service.in` for the selected existing account and installation path.

Create `/etc/rbp-nas/rbp-nas.env` with these values. Generate the secret locally on the Pi with `openssl rand -hex 32`; choose a long, unique admin password yourself. Do not paste either secret into chat or commit them.

    NAS_ADMIN_PASSWORD=replace-with-a-long-unique-password
    NAS_SECRET_KEY=paste-the-output-of-openssl-rand-hex-32
    NAS_REGISTRY_PATH=/var/lib/rbp-nas/registrations.json
    NAS_HOST=0.0.0.0
    NAS_PORT=5000
    NAS_FRONTEND_DIST=/home/admin/apps/rbp-nas/frontend/dist
    NAS_COOKIE_SECURE=0

Set restrictive permissions:

    sudo chown root:admin /etc/rbp-nas/rbp-nas.env
    sudo chmod 0640 /etc/rbp-nas/rbp-nas.env

Install and start the systemd service:

    sudo install -o root -g root -m 0644 deploy/rbp-nas.service /etc/systemd/system/rbp-nas.service
    sudo systemctl daemon-reload
    sudo systemctl enable --now rbp-nas
    sudo systemctl status rbp-nas --no-pager

Check the local health endpoint:

    curl http://127.0.0.1:5000/api/health

Then open `http://<PI-LAN-IP>:5000` from a device on the trusted home network and sign in with the password configured in the environment file. Do not expose this HTTP service to the public internet. The Secure cookie option must remain disabled for this local HTTP setup; enable it only after HTTPS is configured.

The systemd unit runs as `admin`, not root. It keeps the repository read-only to the service and applies basic process hardening. It intentionally does not use `NoNewPrivileges` or a private device namespace because later, separately authorized helper processes need to perform narrowly scoped privileged operations.

**Stage 1 does not install privileged helpers or sudoers rules.** Drive discovery, registration, and the dashboard can be tested. Mount, unmount, and Samba actions must remain unavailable until their helpers are reviewed and installed in later stages.

## Environment reference

Keep these values in `/etc/rbp-nas/rbp-nas.env`, never in Git:

- `NAS_ADMIN_PASSWORD`: long unique sign-in password.
- `NAS_SECRET_KEY`: persistent random secret generated once.
- `NAS_REGISTRY_PATH`: persistent registration file, normally `/var/lib/rbp-nas/registrations.json`.
- `NAS_HOST`: default `127.0.0.1`; use `0.0.0.0` for trusted-LAN access.
- `NAS_PORT`: default `5000`.
- `NAS_FRONTEND_DIST`: compiled frontend directory.
- `NAS_COOKIE_SECURE`: enable only when HTTPS is configured.

The service account must be able to read the environment file and write the registry directory. The environment file must not be readable by other users. The privileged storage and Samba helpers read the root-owned `/etc/rbp-nas/identity.json`; NTFS/exFAT/FAT ownership is derived from the selected account's actual UID/GID rather than assuming 1000.

## Stage 2 — Restricted storage helper (explicit installation required)

Do not proceed until Stage 1 is healthy and the spare Ultra USB drive has been identified by its current UUID, label, filesystem, and device path. Never use the Seagate data drive for testing.

Mount and unmount API requests call one fixed helper through non-interactive sudo. The web process does not run as root and cannot pass arbitrary commands. The helper accepts only an operation, filesystem UUID, filesystem type, and registered friendly name. It independently checks the live block-device inventory before acting.

For a future test deployment, an administrator must manually install and review the helper:

    sudo install -o root -g root -m 0755 backend/helpers/rbp-nas-storage /usr/local/libexec/rbp-nas-storage

Create a sudoers drop-in with `visudo` (adjust the service account if it is not `admin`):

    admin ALL=(root) NOPASSWD: /usr/local/libexec/rbp-nas-storage

Validate the sudoers file with `visudo -cf /etc/sudoers.d/rbp-nas-storage`. The helper file and its parent directory must remain owned by root and not writable by the service account. Do not grant the web account access to any other sudo command.

Managed mount locations are created only under `/mnt/rbp-nas/<registered-name>`. Supported filesystems are NTFS, exFAT, FAT (vfat), and ext4. The helper does not format, repair, partition, edit fstab, or change Samba. It refuses protected/non-removable/read-only partitions, mismatched UUID/filesystem metadata, already-mounted partitions, and unmounts not located at the expected managed path. Unmount uses a normal `umount`; it never uses force or lazy unmount.

**Important:** The repository update does not install or authorize this helper automatically. Install it manually only after reviewing the source and confirming the spare USB drive identity.

## Stage 3 — Restricted Samba helper (explicit installation required)

Do not proceed until storage mount/unmount has been tested successfully with the spare USB drive and the drive is mounted at its registered managed path.

The Samba helper manages only a marked RBP-NAS block at the end of `/etc/samba/smb.conf`. It does not rewrite existing share sections. Before applying a change it:

- Verifies the UUID belongs to one writable removable partition with a supported filesystem.
- Confirms that the partition is mounted at `/mnt/rbp-nas/<registered-name>`.
- Uses a generated section identifier rather than user-provided text.
- Adds a Samba pre-exec check that verifies the expected UUID is still mounted at the share path before a client connects; connections are refused if the check fails.
- Builds a temporary candidate and validates it with `testparm`.
- Creates `/etc/samba/smb.conf.rbp-nas.bak` before the first configuration replacement.
- Atomically replaces the configuration and asks Samba to reload it; if reload fails, it restores the prior content.

Install and review the helper manually on the Pi:

    sudo install -o root -g root -m 0755 backend/helpers/rbp-nas-samba /usr/local/libexec/rbp-nas-samba

Add a separate sudoers drop-in using `visudo`:

    admin ALL=(root) NOPASSWD: /usr/local/libexec/rbp-nas-samba

Validate it:

    sudo visudo -cf /etc/sudoers.d/rbp-nas-samba

The helper and its parent directory must be root-owned and not writable by the web-service account. The helper uses `testparm` and `smbcontrol`; ensure Samba is installed and these commands are available.

A share is enabled only for a registered mounted drive. Disable its share before unmounting. Existing `[FamilyPhotos]` and `[ExternalDrive]` shares are outside the managed block and must remain unchanged.

**Important:** The repository update does not install or authorize this helper automatically. Install it manually only after storage operations have been tested and the Samba configuration has been backed up and reviewed.

## Updating an existing installation

After reviewing the changes on `main`:

    cd /home/admin/apps/rbp-nas
    git pull --ff-only
    cd frontend
    npm install
    npm run build
    cd ../backend
    .venv/bin/pip install -r requirements.txt
    cd ..
    sudo systemctl restart rbp-nas

The environment file and registry are outside the repository and must not be overwritten during updates.
