# RBP-NAS — Product Requirements

**Status:** Initial requirements and foundation  
**Target:** Raspberry Pi 3 Model B, Debian-based Raspberry Pi OS  
**Goal:** A simple browser interface for managing USB storage without routine SSH access.

## 1. Principles
- Keep the UI simple and lightweight for a 1 GB Raspberry Pi.
- Discover first; explain status; require explicit confirmation before changes.
- Preserve existing data and services: Seagate drive, Samba, Syncthing, PiGallery2, and Tailscale.
- No Docker, heavyweight admin suite, or unnecessary database.

## 2. Technology
| Layer | Technology |
|---|---|
| Backend | Python 3, Flask |
| Frontend | React, TypeScript, Vite |
| CSS | Tailwind CSS |
| Icons | Font Awesome Free |
| Backend tests | pytest |
| Frontend tests | Vitest, React Testing Library |
| CI | GitHub Actions |

## 3. MVP features
### Dashboard / discovery
- List connected disk partitions and show model, label, capacity, filesystem, UUID, device path, and mount point.
- Clearly distinguish mounted, unmounted, protected, and unknown states.
- Manual refresh plus loading, empty, and error states.

### Register drive (planned)
- Select a detected partition and give it a friendly name.
- Identify it by filesystem UUID, never by unstable /dev/sdX path.
- Preview mount path and share name before saving.
- Reject duplicate UUIDs, unsafe names, and paths outside the managed mount root.

### Drive registration — metadata only
- Allow registration only for connected, removable, unmounted partitions with a recognized filesystem and UUID.
- Assign a unique friendly name (1–32 safe characters) and store against filesystem UUID, never /dev/sdX.
- Persist metadata in the app registry using an atomic file replacement.
- Reject protected, mounted, non-removable, unrecognized, duplicate, or unsafe entries.
- Registration does not mount, format, partition, edit fstab, or change Samba.

### Mount / unmount (planned)
- Explicit user action and confirmation required.
- Refuse system/boot partitions and protected or busy volumes.
- Use stable UUID-based configuration; never force-unmount by default.
- Explain failures without hiding system details in the browser.

### Samba share (planned)
- Add one separate share per registered drive.
- Preview changes; validate Samba configuration before reload.
- Preserve unrelated shares and current share names/paths.
- Back up configuration and roll back if validation or application fails.

### Disconnect / reconnect (planned)
- Mark disconnected registered drives unavailable; never delete their registration or files.
- Re-identify on reconnect by UUID and restore service only after safe checks.

## 4. Out of scope
Formatting, partitioning, filesystem repair, RAID, LVM, ZFS, encryption management, file browser, media gallery, backup scheduler, account administration, and public-internet exposure.

## 5. Mandatory safety guardrails
1. Never execute formatting, partitioning, wiping, or filesystem-repair tools (mkfs, fdisk, parted, wipefs, fsck, etc.).
2. Discovery is read-only. No automatic mount, unmount, fstab edit, or Samba change.
3. Never rely on /dev/sdX as persistent identity; use UUID and verify metadata.
4. Protect system, boot, application-data, and configured protected mount points.
5. Never overwrite existing files, shares, mount paths, or user data.
6. Restrict managed paths to a configured root; reject traversal and symlink escapes.
7. Validate friendly names and reject shell/Samba configuration injection.
8. Web process must not run as root. Future privileged actions require a narrowly scoped helper with fixed commands and validated arguments; no unrestricted sudo or arbitrary command execution.
9. Use subprocess argument arrays, timeouts, and no shell interpolation.
10. Back up config, validate before applying, and roll back on failure.
11. Refuse uncertain or busy unmounts; never force by default.
12. Log action, UUID, timestamp, and result; never log secrets.
13. Before write actions exist, add authentication and CSRF protection; bind to trusted LAN by default.
14. Fail closed whenever device identity or state is uncertain.

## 6. Current API
- `GET /api/health`: health status.
- `GET /api/drives`: read-only partition inventory from lsblk.
- `GET /api/registrations`: list locally saved drive registrations.
- `POST /api/registrations`: register eligible partitions by UUID; metadata-only.
- No storage mutation endpoints in the foundation.

## 7. Test requirements
**Backend:** test lsblk parsing, missing fields, protected mount points, command failures/timeouts, and API responses. Mock OS commands; no root or physical disks required.

**Frontend:** test loading, populated, empty, refresh, and error states; use accessible labels and status text. No Raspberry Pi required.

**CI:** run pytest, frontend unit tests, and production build on pushes and pull requests. CI must not need secrets or hardware.

## 8. Acceptance criteria
- Local setup is documented and reproducible.
- Backend and frontend tests pass in GitHub Actions.
- Production frontend build passes in CI.
- Dashboard displays discovered partitions and mount status.
- Initial version cannot change disk or system state.
- Development/tests do not touch existing Raspberry Pi services or storage.

## 9. Delivery phases
1. Foundation: requirements, read-only discovery, UI shell, unit tests, CI.
2. Registration: registry, safe names, path validation.
3. Mount lifecycle: isolated privileged helper, confirmations, rollback, tests.
4. Samba integration: additive share management, validation, rollback.
5. Device events: safe disconnect/reconnect and testing with the spare USB drive.
