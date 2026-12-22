# Production deployment

This document describes the runtime layout. It does not install anything on the Raspberry Pi.

## Runtime

- Waitress runs Flask as an unprivileged Linux user.
- Flask serves the compiled React app and the API from the same origin.
- The frontend must be built before the service starts.
- The default listen address is 127.0.0.1. Use 0.0.0.0 only for trusted-LAN access.
- No Docker, reverse proxy, or root web process is required. Privileged storage and Samba changes are delegated to two fixed, narrowly scoped helpers.

## Environment

Keep these values in a root-readable environment file, not in Git:

- NAS_ADMIN_PASSWORD: long unique password.
- NAS_SECRET_KEY: persistent random secret generated once.
- NAS_REGISTRY_PATH: persistent registry file, planned location /var/lib/rbp-nas/registrations.json.
- NAS_HOST: default 127.0.0.1; set 0.0.0.0 for LAN access.
- NAS_PORT: default 5000.
- NAS_FRONTEND_DIST: optional frontend build path.
- NAS_COOKIE_SECURE: enable only when HTTPS is configured.

The service account must be able to write the registry directory. The app itself must not run as root.

## Build and start

From a development checkout:

    cd frontend
    npm ci
    npm run build
    cd ../backend
    python -m venv .venv
    . .venv/bin/activate
    pip install -r requirements.txt
    NAS_ADMIN_PASSWORD='set-outside-the-repository' NAS_SECRET_KEY='persistent-random-secret' python run.py

For an actual Raspberry Pi deployment, generate secrets locally on the Pi and store them in a permission-restricted environment file. Do not paste secrets into chat or commit them.

## Safety boundary

The web process remains unprivileged. Mount/unmount and Samba share operations are available in the API, but remain unavailable until their respective helpers are manually installed and narrowly authorized. No formatting, partitioning, filesystem repair, or fstab edits are implemented.

## Restricted storage helper (not yet installed)

Mount and unmount API requests call one fixed helper through non-interactive sudo. The web process does not run as root and cannot pass arbitrary commands. The helper accepts only an operation, filesystem UUID, filesystem type, and registered friendly name. It independently checks the live block-device inventory before acting.

For a future deployment, an administrator must manually install and review the helper:

    sudo install -o root -g root -m 0755 backend/helpers/rbp-nas-storage /usr/local/libexec/rbp-nas-storage

Create a sudoers drop-in with `visudo` (adjust the service account if it is not `admin`):

    admin ALL=(root) NOPASSWD: /usr/local/libexec/rbp-nas-storage

The helper file and its parent directory must remain owned by root and not writable by the service account. Validate the sudoers file with `visudo -cf /etc/sudoers.d/rbp-nas-storage`. Do not grant the web account access to any other sudo command.

Managed mount locations are created only under `/mnt/rbp-nas/<registered-name>`. Supported filesystems are NTFS, exFAT, FAT (vfat), and ext4. The helper does not format, repair, partition, edit fstab, or change Samba. It refuses protected/non-removable/read-only partitions, mismatched UUID/filesystem metadata, already-mounted partitions, and unmounts not located at the expected managed path. Unmount uses a normal `umount`; it never uses force or lazy unmount.

**Important:** This helper is committed as source code only. It has not been installed or granted sudo permission on the Raspberry Pi. Do not enable the API until it has been reviewed and tested with the spare USB drive.


## Restricted Samba helper (not yet installed)

The Samba helper manages only a marked RBP-NAS block at the end of /etc/samba/smb.conf. It does not rewrite existing share sections. Before applying a change it:

- Verifies the UUID belongs to one writable removable partition with a supported filesystem.
- Confirms that the partition is mounted at /mnt/rbp-nas/<registered-name>.
- Uses a generated section identifier rather than user-provided text.
- Adds a Samba pre-exec check that verifies the expected UUID is still mounted at the share path before a client connects; connections are refused if the check fails.
- Builds a temporary candidate and validates it with testparm.
- Creates /etc/samba/smb.conf.rbp-nas.bak before the first configuration replacement.
- Atomically replaces the configuration and asks Samba to reload it; if reload fails, it restores the prior content.

Install and review the helper manually on the Pi:

    sudo install -o root -g root -m 0755 backend/helpers/rbp-nas-samba /usr/local/libexec/rbp-nas-samba

Add a separate sudoers drop-in using visudo:

    admin ALL=(root) NOPASSWD: /usr/local/libexec/rbp-nas-samba

Validate it:

    sudo visudo -cf /etc/sudoers.d/rbp-nas-samba

The helper and its parent directory must be root-owned and not writable by the web-service account. The service account receives no general Samba or shell permissions. The helper uses testparm and smbcontrol; ensure Samba is installed and these commands are available.

A share is enabled only for a registered mounted drive. Disable its share before unmounting. Existing [FamilyPhotos] and [ExternalDrive] shares are outside the managed block and must remain unchanged.

**Important:** The Samba helper is source code only. It has not been installed, authorized, or run on the Raspberry Pi. The current Samba configuration has not been changed.
