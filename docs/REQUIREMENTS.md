# RBP-NAS — Product Requirements

**Status:** Production web runtime, security baseline, and metadata-only registration  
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
| Backend | Python 3, Flask, Waitress |
| Frontend | React, TypeScript, Vite |
| CSS | Tailwind CSS |
| Icons | Font Awesome Free |
| Backend tests | pytest |
| Frontend tests | Vitest, React Testing Library |
| CI | GitHub Actions |

## 3. Features
### Dashboard / discovery
- Show authenticated server health and read-only Raspberry Pi metrics: CPU utilization, CPU temperature, memory use, root filesystem use, uptime, and load average.
- Refresh server metrics automatically every 10 seconds; unavailable sensors must display as unavailable rather than fabricated values.
- Show Raspberry Pi firmware power flags from vcgencmd get_throttled: current and since-boot undervoltage, throttling/frequency-cap, and soft-temperature-limit events. This is event/status monitoring, not a measured voltage in volts.
- Power monitoring must use a fixed argument-array subprocess call with a short timeout, no shell, no elevated privileges, and graceful unavailable handling when vcgencmd is missing or fails.
- Display a degraded health state and warnings for high CPU temperature (75°C warning, 80°C critical), memory use (90%), or root filesystem use (90%).
- Collect metrics from procfs, sysfs, and read-only filesystem statistics; do not require root, shell commands, extra services, or third-party monitoring agents.
- List connected disk partitions and show model, label, capacity, filesystem, UUID, device path, and mount point.
- Clearly distinguish mounted, unmounted, protected, and unknown states.
- Manual refresh plus loading, empty, and error states.

### Authentication and request protection
- Password-based sign-in using a server-side configured secret.
- Signed, HttpOnly, SameSite=Strict session cookie with an eight-hour lifetime.
- CSRF token required for login, logout, and every state-changing request.
- Authenticated access required for drive inventory and registration APIs.
- No default password; login is disabled if the server password is not configured.
- Configure a persistent random Flask secret key outside the repository.
- Intended for a trusted LAN only; no public-internet exposure.

### Production runtime
- Serve the compiled React frontend and API from one origin.
- Use Waitress, not Flask's development server.
- Default to loopback binding; allow explicit trusted-LAN binding through configuration.
- Store the persistent session secret and registration registry outside the repository.
- Run as an unprivileged service account.
- The systemd address-family sandbox must allow `AF_NETLINK`; Samba uses it to discover host interfaces during configuration validation and reload. Privileged helpers inherit this restriction.

### Drive registration — metadata only
- Allow registration only for connected, removable, writable, unmounted partitions with a UUID and a supported filesystem (NTFS, exFAT, vfat, or ext4).
- Assign a unique friendly name (1–32 safe characters) and store against filesystem UUID, never /dev/sdX.
- Persist metadata in the app registry using an atomic file replacement.
- Reject protected, mounted, non-removable, unrecognized, duplicate, or unsafe entries.
- Registration does not mount, format, partition, edit fstab, or change Samba.

### Mount / unmount
- Show explicit Mount or Unmount controls only for registered removable drives.
- Require browser confirmation and authenticated CSRF-protected API requests.
- Invoke one fixed root-owned helper through a narrow sudo rule; never run the web process as root.
- Helper re-checks UUID, filesystem, removable/read-only status, and expected mount location before acting.
- Managed paths are restricted to /mnt/rbp-nas/<registered-name>; normal unmount only, never force or lazy unmount. If a FUSE daemon has exited and the mountpoint returns ENOTCONN, unmount validation must avoid stat/lstat of the stale child mountpoint while still verifying the UUID, findmnt source, and exact managed target before a normal unmount. Samba disable/status/scoped disconnect must not require traversing the mounted drive; enabling a share must fail closed with a clear stale-mount message.
- Supported filesystems: NTFS, exFAT, FAT (vfat), and ext4.
- Mount operations do not change Samba. Before unmount, require the managed share to be disabled, then close only that drive's UUID-derived SMB share sessions; leave all other Samba shares and sessions untouched. No fstab edits, formatting, partitioning, or filesystem repair.
- Explicit user action and confirmation required.
- Refuse system/boot partitions and protected or busy volumes.
- Use stable UUID-based configuration; never force-unmount by default.
- Explain failures without hiding system details in the browser.

### Samba share management
- Offer an explicit enable/disable action for each registered, mounted drive.
- Generate a stable share section identifier from the filesystem UUID; never use a raw device path or untrusted friendly name as a section identifier.
- Restrict share paths to /mnt/rbp-nas/<registered-name> and verify the mounted filesystem UUID independently in the privileged helper.
- Add only within a clearly marked RBP-NAS-managed block at the end of smb.conf.
- Preserve all existing Samba sections, including FamilyPhotos and ExternalDrive.
- Validate a temporary candidate with testparm before replacing smb.conf; back up the original configuration and roll back if reload fails.
- Reload Samba configuration only after validation; never restart the service for a share change.
- Add a pre-exec UUID/mountpoint check so new SMB connections are refused if the drive is no longer mounted at the expected path.
- Require a share to be disabled before unmounting its drive. Disabling removes the managed share from configuration; unmount then explicitly closes any lingering client sessions for only that share using `smbcontrol smbd close-share <generated-share-name>` before attempting a normal unmount.

### Disconnect / reconnect
- While signed in, refresh the read-only drive inventory automatically every 10 seconds and retain the manual refresh control.
- Show only partitions currently reported by the operating system; a missing device must never be treated as an unregistered or newly formatted drive.
- Keep registration metadata persisted by filesystem UUID when a drive disconnects; do not delete registrations or files.
- On reconnect, match the returning partition by UUID and restore its saved friendly name and share metadata.
- Never automatically mount, unmount, enable, or disable a share in response to device events.
- Samba's managed pre-exec UUID/mountpoint check remains the final guard against opening a share when its expected drive is absent or mounted elsewhere.
- Polling must not overlap inventory requests, interrupt an in-progress storage action, or block the dashboard when discovery fails.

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
11. Before unmount, close only the selected drive's disabled managed SMB share sessions; preserve every other share/session. Refuse uncertain or still-busy unmounts; never force or lazy-unmount by default.
12. Log action, UUID, timestamp, and result; never log secrets.
13. Authentication and CSRF protection must be in place before adding storage mutation endpoints.
14. Fail closed whenever device identity or state is uncertain.

## 6. API
- `GET /api/health`: basic API liveness status (public, no sensitive data).
- `GET /api/system`: authenticated read-only host metrics and health warnings.
- `GET /api/session`: current authentication state and CSRF token.
- `POST /api/login`: authenticate using the configured password; CSRF required.
- `POST /api/logout`: end session; authentication and CSRF required.
- `GET /api/drives`: authenticated, read-only partition inventory from lsblk.
- `GET /api/registrations`: authenticated list of saved registrations.
- `POST /api/registrations`: authenticated, CSRF-protected metadata-only registration.
- `POST /api/storage/mount` and `/api/storage/unmount`: authenticated, CSRF-protected storage actions through the restricted helper.
- `POST /api/shares/enable` and `/api/shares/disable`: authenticated, CSRF-protected managed Samba share actions.
- `GET /api/registrations` includes each registration's generated share name and enabled state.

## 7. Test requirements
**Backend:** authentication, session, CSRF, lsblk parsing, missing fields, protected mount points, command failures/timeouts, system metric parsing, missing sensors, CPU sampling, health thresholds, power-flag parsing, command failure/timeout handling, API responses, and unmount ordering that closes only the selected managed SMB share before normal unmount. Mock OS commands; no root or physical disks required.

**Frontend:** login, loading, populated, empty, refresh, registration, error states, and server health metrics/warnings. No Raspberry Pi required.

**CI:** run pytest, frontend unit tests, and production build on pushes and pull requests. CI must not need secrets or hardware.

## 8. Acceptance criteria
- Login is required before viewing inventory or registrations.
- State-changing endpoints reject missing or invalid CSRF tokens.
- No default password or repository-stored secrets.
- Existing data, services, and existing Samba shares remain untouched; only the marked RBP-NAS block may be changed.
- Mount, unmount, and Samba share actions are available only through separately installed restricted helpers; no formatting, partitioning, filesystem repair, or fstab edits are exposed.
- Backend and frontend tests pass in GitHub Actions.

## 9. Delivery phases
1. Foundation: requirements, read-only discovery, UI shell, unit tests, CI.
2. Registration and security: persistent metadata registry, safe names, password login, CSRF.
3. Mount lifecycle: isolated privileged helper, confirmations, rollback, tests.
4. Samba integration: additive share management, validation, rollback.
5. Device events: read-only automatic inventory refresh and safe disconnect/reconnect using UUID identity; test with the spare USB drive.


## Storage helper diagnostics

- Privileged storage helper failures must preserve and report the underlying command's stderr/stdout (with bounded output) or a clear timeout message. Never replace an actionable unmount failure such as a busy mount with a generic error; do not use force or lazy unmount as an automatic workaround.


- Regression coverage must simulate `errno.ENOTCONN` from stale FUSE mountpoint metadata access. Recovery must use a normal, UUID-verified unmount and explicit remount; never force/lazy-unmount or modify filesystem contents.
