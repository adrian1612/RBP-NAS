# RBP-NAS

**RBP-NAS is installable software that turns a supported Raspberry Pi and an extra USB drive into a personal NAS.** The intended experience is simple: install RBP-NAS on the Pi, open its setup page from a browser, connect and select storage, choose the services to enable, and manage the resulting NAS from one dashboard. Users should not need to manually assemble and configure several Linux services.

The long-term platform combines:

- **Storage management:** discover drives, register them safely, mount and unmount them, manage logical storage roles, and handle drive replacement.
- **Samba:** provide Windows and other LAN clients with network file shares.
- **Syncthing:** synchronize files and phone photos while preserving device identities, folder IDs, and synchronization settings.
- **Tailscale:** provide secure, user-authorized remote access to the NAS.
- **PiGallery2:** browse photos and videos stored on managed media.
- **Platform management:** install, configure, monitor, update, back up, and recover the platform without routine SSH administration.

The intended audience is any Raspberry Pi owner with a supported Pi, network access, and at least one suitable extra drive—not only the original developer's home-lab setup. Supported models and OS releases must be published as a tested compatibility matrix; RBP-NAS must not claim compatibility with every Pi model until that matrix is verified.

See [the architecture](docs/ARCHITECTURE.md), [product requirements](docs/REQUIREMENTS.md), [roadmap](docs/ROADMAP.md), and [current manual deployment guide](docs/DEPLOYMENT.md).

## Current implementation

The current `main` branch is the foundation of the platform, not yet the complete installer or service manager. It currently includes:

- Flask + Waitress backend and React + TypeScript + Vite frontend.
- Password authentication, server-side sessions, and CSRF protection.
- Read-only host and USB storage inventory, health metrics, and automatic inventory refresh.
- UUID-based metadata registration for supported removable partitions.
- Explicit mount and normal-unmount actions through a separate restricted root-owned helper.
- Per-drive Samba share enable/disable through a separate restricted helper.
- Safeguards for existing Samba shares, stale FUSE mounts, and scoped release of the selected drive's SMB sessions.
- Backend and frontend tests plus GitHub Actions CI.

**Not implemented yet:** one-command installation, automated Syncthing/Tailscale/PiGallery2 installation or configuration, management of those services from the dashboard, safe adoption of existing system-managed drives such as an `/etc/fstab` drive, logical storage-role replacement, and integrated backup/restore or upgrade orchestration.

The current deployment guide is a staged manual deployment guide. It is not the future all-in-one installer. A read-only installation preflight is available now: run `python3 installer/preflight.py` from the repository checkout; add `--json` for a machine-readable report. It checks the initial Raspberry Pi OS/Debian 13 64-bit ARM target and reports active services and mounted data volumes without changing the host. Side-effect-free account validation and systemd template rendering are available in `installer/identity.py`. CI also builds a minimal deployment archive with the prebuilt frontend, manifest, and SHA-256 checksum. The artifact is currently short-lived CI output, not a published release or an install command; the transactional host installer is still pending.

## Technology

| Layer | Technology |
|---|---|
| Backend | Python 3, Flask, Waitress |
| Frontend | React, TypeScript, Vite |
| CSS | Tailwind CSS |
| Icons | Font Awesome Free |
| Backend tests | pytest |
| Frontend tests | Vitest, React Testing Library |
| CI | GitHub Actions |
| Host service management | systemd |

The design avoids Docker and heavyweight management suites by default. Service integrations should use supported host packages and service managers, with explicit version and resource constraints.

## Local development

Backend:

```sh
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
export NAS_ADMIN_PASSWORD='choose-a-long-unique-password'
export NAS_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
python run.py
```

Frontend (in another terminal):

```sh
cd frontend
npm install
npm run dev
```

The Vite server proxies `/api` to Flask on port 5000. Open the Vite URL and sign in with `NAS_ADMIN_PASSWORD`.

## Security and data safety

- Set a long, unique `NAS_ADMIN_PASSWORD` before starting the backend. If it is missing, login is disabled.
- Set a persistent random `NAS_SECRET_KEY` outside the repository. Never commit or share it.
- Session cookies are HttpOnly and SameSite=Strict. CSRF tokens are required for state-changing requests.
- Use `NAS_COOKIE_SECURE=1` when serving the app over HTTPS. Do not expose the current HTTP deployment directly to the public internet.
- The web process runs unprivileged. Storage and Samba mutations use separate, fixed, root-owned helpers and narrowly scoped sudo rules.
- Device identity is based on filesystem UUID, not transient names such as `/dev/sda1`.
- RBP-NAS must never silently format, partition, wipe, repair, or overwrite a drive, service configuration, share, or user data.
- A missing drive must never let Syncthing or another service write into the empty mountpoint directory on the Raspberry Pi root filesystem.
- Existing service configuration and data must be detected and preserved; adoption or migration requires explicit user action.

## Tests

```sh
cd backend && pytest -q
cd frontend && npm test -- --run && npm run build
```

## Documentation

- [Architecture and service boundaries](docs/ARCHITECTURE.md)
- [Product requirements and safety guardrails](docs/REQUIREMENTS.md)
- [Delivery roadmap and implementation status](docs/ROADMAP.md)
- [Current manual deployment procedure](docs/DEPLOYMENT.md)
