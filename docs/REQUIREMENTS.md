# RBP-NAS — Product Requirements

**Status:** Storage-management foundation implemented; complete NAS platform is the target  
**Target:** A lightweight, installable Raspberry Pi NAS platform on supported Debian-based Raspberry Pi OS  
**Goal:** Let a Raspberry Pi owner install RBP-NAS on a supported Pi, connect an extra drive, complete a guided browser setup, and get a personal NAS with storage management plus selected integrations for Samba, Syncthing, Tailscale, and PiGallery2. The current repository contains the storage-management foundation, partial installer phases, Debian prerequisite handling, one-time administrator credential setup, same-release idempotent installer reruns, and explicit transaction recovery for current-schema journals. Version upgrades, broader post-install verification, the integration setup wizard, and Syncthing/Tailscale/PiGallery2 adapters remain incomplete. See [ARCHITECTURE.md](ARCHITECTURE.md) and [ROADMAP.md](ROADMAP.md).

## 1. Principles
- Keep the UI simple and lightweight for a 1 GB Raspberry Pi.
- Discover first; explain status; require explicit confirmation before changes.
- Preserve existing data and services: drives, Samba shares, Syncthing identities/folders, PiGallery2 libraries, and Tailscale enrollment.
- Treat the web dashboard as the control plane; the integrated services remain responsible for their own data and protocol behavior.
- Separate physical drive UUIDs from stable logical storage roles and service-facing dataset paths.
- Keep missing or stale storage unavailable; never let a dependent service write into an empty mountpoint on the Pi root filesystem. Mode-000 target permissions are defense in depth only; root-run services require explicit dependency-aware service gating.
- The target platform includes Samba, Syncthing, Tailscale, and PiGallery2 integrations, but documentation must distinguish planned integrations from implemented code.
- Provide a repeatable, idempotent installer and safe upgrade/recovery path as later product milestones.
- No Docker, heavyweight admin suite, or unnecessary database by default.

## 1.1. Intended user experience and product promise

RBP-NAS is intended to be a reusable product for other Raspberry Pi owners, not a one-off configuration for the original development device.

The expected customer journey is:

1. Start with a supported Raspberry Pi running a documented base OS image and connected to the network.
2. Install RBP-NAS using one documented installation entry point. The installer checks compatibility and reports what it will change before making changes.
3. Open the RBP-NAS setup page from a phone, tablet, or computer on the local network.
4. Create the NAS administrator credentials and configure the selected services.
5. Connect an extra USB drive. RBP-NAS discovers it and explains its identity, filesystem, capacity, current mount, and whether existing data was detected.
6. Assign the drive to one or more supported logical storage roles and map selected services to those roles.
7. Complete a verification check, then manage drives and services from the dashboard.

The first-run experience must be approachable for a user who is comfortable using a Raspberry Pi but does not know how to manually configure Linux mount points, Samba, Syncthing, Tailscale, or PiGallery2.

The installer and setup wizard must:
- Use safe defaults and plain-language explanations. Show the impact of each optional component before enabling it.
- Allow the user to install only the integrations they need. Explain required network access, accounts, credentials, and storage capacity.
- Detect an existing drive and its data. Never assume an extra drive is empty or offer destructive initialization as the default path.
- Explain when a drive is unsupported, encrypted, unhealthy, already in use, or needs manual attention.
- Complete without requiring the user to edit system files or run a sequence of privileged shell commands manually for the supported happy path.
- Provide a diagnostic report and clear next steps when preflight or setup cannot safely continue.

### Supported hardware and operating-system policy

The product must publish an explicit, tested compatibility matrix before claiming general Raspberry Pi support. The matrix must identify:
- Raspberry Pi models and minimum memory configurations that are supported, experimental, or unsupported.
- Supported Raspberry Pi OS/Debian releases and 32-bit/64-bit architectures.
- Required free system-disk space, memory headroom, USB power expectations, and network connectivity.
- Which integrations fit within the resource budget on each supported model, and which may be optional or unsuitable on low-memory devices.

The current Raspberry Pi 3 Model B is a development and resource-constrained test target, not proof that every Raspberry Pi model or OS release is supported. Do not silently promise compatibility beyond the tested matrix.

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
- No default password; login is disabled until the owner completes first-run administrator setup.
- First-run setup requires matching passwords of at least 12 characters, is protected by the session CSRF token, and can succeed only once. Store a salted PBKDF2-HMAC-SHA256 password hash in a service-owned 0600 file outside the repository; never persist the cleartext password.
- Configure a persistent random Flask secret key outside the repository.
- Intended for a trusted LAN only; no public-internet exposure.

### Production runtime
- Serve the compiled React frontend and API from one origin.
- Use Waitress, not Flask's development server.
- Default to loopback binding; allow explicit trusted-LAN binding through configuration.
- Store the persistent session secret and registration registry outside the repository.
- Run as an unprivileged service account selected from an existing Linux account (default `admin`); resolve its actual UID and primary GID rather than assuming 1000. The installer renders systemd `User=`/`Group=` values and writes the account name to root-owned host configuration consumed by privileged helpers.
- The systemd address-family sandbox must allow `AF_NETLINK`; Samba uses it to discover host interfaces during configuration validation and reload. Privileged helpers inherit this restriction.

### Privilege, authorization, and privileged operations

RBP-NAS is a commercial-quality NAS control plane. Privilege management is a core platform requirement, not an implementation detail that may be added independently by each feature.

The architecture must enforce separate layers:

- **Web authentication:** establish the identity of the signed-in NAS user. Authentication alone must not imply permission for every future operation.
- **Application authorization:** evaluate a named permission/capability for every protected read or state-changing operation. The UI may hide or disable unavailable actions for clarity, but the backend is authoritative and must reject unauthorized requests.
- **Operating-system authorization:** the web process remains unprivileged. Only fixed, root-owned helpers or a separately reviewed host-level installer may perform privileged host changes. No arbitrary command, executable, path, UID/GID, package name, shell fragment, or configuration content may be supplied by the browser.
- **Operation verification:** a zero exit status is not sufficient. Reconcile the actual resulting host state and report success only after verification.

The initial single-owner release may expose an administrator-only permission profile. The authorization model must be extensible to multiple NAS users and roles (at minimum administrator, operator, and read-only) without treating a Linux service account or a sudo grant as a human user identity. Do not claim multi-user RBAC exists until user lifecycle, role assignment, API enforcement, UI behavior, and tests are implemented.

Every privileged capability must have a documented contract containing: stable operation identifier; required application permission; allowed parameters and validation; exact helper operation; timeout; expected side effects; preconditions; postconditions; audit fields; backup/rollback behavior; and failure handling. The API must map requests to named capabilities, never construct arbitrary privileged commands.

Sensitive operations must require explicit confirmation that summarizes the exact target and impact. High-risk configuration changes must provide a preview and a separate confirmation step. Confirmation is not a substitute for authorization or helper-side validation.

Privileged operations must:
- Fail closed if identity, permissions, device identity, configuration ownership, or current system state is uncertain.
- Use fixed executable paths, argument arrays, bounded timeouts, and no shell.
- Validate all inputs independently inside the privileged helper; never trust frontend validation.
- Use root-controlled configuration and allowlists for service identity and permitted paths.
- Back up existing configuration, validate a candidate before activation, apply atomically where possible, and roll back safely on failure.
- Detect concurrent external edits and refuse to overwrite changes made after the preview/backup.
- Record actor, operation ID, target identity (UUID or stable service identifier), timestamp, outcome, and bounded non-secret diagnostics in an audit trail.
- Never record passwords, API keys, private keys, session cookies, or other secrets in audit logs or API responses. Never reflect raw privileged-helper stdout/stderr into browser responses; return a bounded failure category and keep only explicitly reviewed, secret-redacted diagnostics.
- Distinguish authorization denial, missing OS privilege, invalid configuration, device/service state conflicts, timeout, rollback failure, and postcondition verification failure in user-facing diagnostics.
- Expose operation status and recovery guidance when an operation is interrupted; never report a rollback as successful unless it is verified.

The installer must install and validate a fixed least-privilege sudoers policy. Sudo grants must be limited to named helper operations and must not grant general shell, editor, package-manager, systemctl, mount, or file-write access. Helpers must independently enforce exact argument counts, operation allowlists, trusted configuration, and target restrictions. Audit pre-existing broad sudo grants separately; do not silently assume the RBP-NAS policy removes other host privileges.

Persistent mount configuration (including an optional boot-time mount setting backed by UUID-based configuration such as a carefully managed /etc/fstab entry) is a distinct privileged capability; it is **not implemented** by current registration or mount APIs. Its future workflow must discover and display existing mount configuration, preview the exact proposed change, detect UUID/mountpoint/options conflicts, obtain explicit administrator confirmation, create a protected backup, validate the candidate, apply atomically, and verify both configuration and boot/runtime behavior. It must preserve unrelated entries and support verified rollback. Never edit /etc/fstab as a side effect of drive registration, ordinary mount/unmount, or device discovery. Do not enable boot-time mounting if safe failure behavior for a missing drive has not been verified.

The current implementation has password-based single-administrator authentication, CSRF protection, an unprivileged web service, restricted storage/Samba helpers, and an initial centralized capability policy enforced on protected API routes. Drive mount/unmount now re-discovers the requested filesystem by UUID after the helper returns and reports success only when the expected managed mountpoint state is verified; helper exit status alone is not treated as proof. The administrator role is assigned to the existing signed-in owner; operator and read-only permission profiles are defined for future account support but cannot yet be provisioned through the UI. A durable privileged-operation journal now records storage mount/unmount, logical-role mount/unmount, and Samba share enable/disable intent and outcome, exposes authenticated operation history, redacts helper output, and marks records left running after process restart as interrupted with an unknown outcome. These controllers fail closed when an audit record cannot be persisted. Role operations record the stable role ID; Samba operations record the filesystem UUID. Postcondition verification is performed for physical storage and logical-role mounts; Samba currently records helper completion but does not independently verify live share state. Preview-bound confirmations, a complete capability contract catalog, audit coverage for every privileged helper path, multi-user account/role management, and persistent mount configuration management remain unimplemented. Documentation and UI must preserve this distinction.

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
Formatting, partitioning, filesystem repair, RAID, LVM, ZFS, encryption management, a general-purpose file browser, media editing, arbitrary account administration, and direct public-internet exposure. PiGallery2 integration and platform configuration backup/restore are in scope; destructive disk initialization and unattended data deletion are not.

## 5. Mandatory safety guardrails
1. Never execute formatting, partitioning, wiping, or filesystem-repair tools (mkfs, fdisk, parted, wipefs, fsck, etc.).
2. Discovery is read-only. No automatic mount, unmount, fstab edit, or Samba change.
3. Never rely on /dev/sdX as persistent identity; use UUID and verify metadata.
4. Protect system, boot, application-data, and configured protected mount points.
5. Never overwrite existing files, shares, mount paths, or user data.
6. Restrict managed paths to a configured root; reject traversal and symlink escapes.
7. Validate friendly names and reject shell/Samba configuration injection.
8. Web process must not run as root. Future privileged actions require a narrowly scoped helper with fixed commands and validated arguments; no unrestricted sudo or arbitrary command execution. Privileged helpers must resolve the selected account from root-owned host configuration and the system account database; they must never trust account names or numeric UID/GID values from browser/API requests.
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
- `GET /api/roles`: authenticated logical role metadata, backing verification, and exact stable-target mount state.
- `POST /api/roles/<role-id>/mount` and `/unmount`: authenticated, CSRF-protected role mount lifecycle operations through the restricted storage helper. A successful mount proves only the mount itself; it does not enable dependent services.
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

The current implementation status and full phase sequence are maintained in [ROADMAP.md](ROADMAP.md). Logical storage roles now have metadata and read-only backing-mount verification; stable role-path activation, service gating, and safe adoption of existing system-managed drives remain ahead of service integrations, drive replacement, and lifecycle tooling.


## 10. Complete NAS platform requirements

These requirements describe the target product. They are not claims that all integrations are implemented today.

### Storage roles and drive replacement
- Separate physical filesystem UUID, logical storage role, user-facing display name, and dataset path. The metadata registry and authenticated read/create API are implemented. Authenticated, CSRF-protected role mount/unmount endpoints now call the restricted helper and reconcile the stable target against host mountinfo.
- Use stable service paths under `/mnt/rbp-nas/roles/<role-id>`. The root-owned helper creates an unmounted target as a root-owned mode-000 directory, refuses symlinks and non-empty targets, and bind-mounts only a UUID/filesystem/device-verified dataset. Normal unmount preserves the protected underlying directory; it remains possible to remove a stale role bind mount after the backing drive disappears.
- The API reports backing verification and exact stable-target mount verification separately. A mounted-and-verified role is not yet permission for services to consume it: `service_path_ready` and `service_consumption_enabled` remain false until dependency records and service gating are implemented. No service adapter may use role paths yet.
- Backing verification must compare the host mount namespace's `/proc/1/mountinfo` device major:minor and exact original backing mountpoint against read-only block inventory, then resolve the dataset path and ensure it remains beneath the mounted filesystem. Stable-target verification separately requires exactly one mount record at the role path with the same major:minor. A bare directory, wrong device, ambiguous mount, missing dataset, symlink escape, or unavailable mount information is unavailable (fail closed).
- Adopt existing mounted drives, including current `/etc/fstab` drives, only through an explicit previewed workflow with configuration backup and rollback.
- A replacement drive must be verified by UUID and filesystem and explicitly assigned to an existing role. Do not infer replacement from matching labels.
- Preserve stable service-facing paths, Syncthing device identities and folder IDs, Samba share names, and PiGallery2 library configuration through replacement.
- Any data copy must be non-destructive, conflict-aware, and verified before activation. Keep the old source untouched until the user accepts completion.
- Quiesce or safely gate dependent writers during cutover. If the selected role is missing, no dependent service may write to its bare mountpoint on the root filesystem.

### Syncthing
- Detect and report installation, version, service state, and folder health.
- Preserve upstream configuration, device identities/keys, folder IDs, folder settings, ignore rules, and peer relationships.
- Map folders to logical storage roles/datasets without automatically changing sync direction or trust.
- A missing or stale storage role must make its folder unavailable or safely gate the dependent service; it must never look like a valid empty destination.
- Never require phones to be re-paired solely because a physical drive was replaced.

#### Non-destructive photo/video archive
- Provide a separate archive dataset for selected Syncthing photo/video folders. The live Syncthing destination is a synchronization workspace, not the long-term gallery library.
- Keep the live sync and archive trees separate. For example, `Homelab/sync/familyphoto` is the source and `Homelab/archive/familyphoto` is the archive destination. Never place the archive inside a Syncthing-managed source folder.
- Reconcile explicitly mapped parent folders automatically every five minutes using a systemd timer/oneshot worker or an equivalent supervised scheduler. Discover immediate phone subdirectories beneath each mapped source; do not require a separate mapping for every phone.
- Each run copies only files whose relative paths do not already exist in the archive. Existing archived files are immutable and skipped, including when the source file at the same path later changes. Do not use rsync deletion behavior; never propagate source deletions to the archive.
- Use rsync's `--ignore-existing` behavior (or an equivalently tested implementation), with no `--delete`, `--remove-source-files`, or in-place writes. Use rsync's normal temporary-file-and-rename transfer behavior so interrupted copies do not appear as completed archive files.
- Exclude Syncthing metadata (`.stfolder`, `.stversions`, `.stignore`) and temporary/incomplete transfer files; do not follow symlinks or copy device/special files. Avoid archiving files while they are still changing. A failed or interrupted run must be safe to retry on the next interval.
- Run under the selected unprivileged NAS service account. Before rsync, verify source read/traverse and archive write/traverse access as that effective identity; never solve denial by recursively changing ownership or broadening permissions.
- Prevent overlapping runs. Bound resource use and report last run, duration, copied/skipped/failed counts, and errors without logging private media contents.
- Before reading or writing, verify that the source and archive resolve beneath the configured logical role and that the expected backing filesystem UUID is mounted. If the drive is absent, stale, or mismatched, fail closed; never write into the empty underlying mountpoint.
- Preserve source folder IDs, device identities, and existing sync behavior. A newly approved device/photo folder should be included through a validated mapping, not by guessing arbitrary paths.
- Configure PiGallery2 to read the archive dataset, not the live Syncthing tree. Preserve the current gallery configuration until the archive is populated and a separately confirmed library switch has been verified.
- Initial archive population must be explicit, resumable, and resource-aware on low-memory devices. The five-minute schedule applies after the archive mapping is enabled.
- First-copy retention protects against source deletion and same-path overwrites, but is not a version history or a second physical backup. Storage failure of the backing drive can still destroy both sync and archive copies.
- **Implementation status:** an initial unprivileged one-shot worker exists. It reads a private explicit mapping file, verifies the mounted logical role against the registered filesystem UUID and kernel major:minor, rejects path traversal/symlinks/nested filesystems, and invokes fixed-path rsync with first-copy/no-delete semantics. The worker now also holds a private, non-blocking process lock for the full run, discovers immediate phone subdirectories beneath each mapped parent, excludes Syncthing metadata and temporary files, refuses symlinked/special-file traversal, and checks effective service-account directory access before invoking rsync. The installer now requires rsync. The archive service and five-minute timer templates are rendered for the selected existing service account, included in verified installer staging, and installed as a pair through a separate write-ahead file transaction. Both are validated with `systemd-analyze verify`; partial pairs and modified existing candidates are refused. Installation deliberately does not reload systemd, enable/start the timer, or activate archive work. The administrator API now provides archive mapping read, preview, and confirmation endpoints. Mappings are limited to known logical role IDs and safe relative source/destination paths, and changes require a CSRF-protected preview followed by a matching five-minute confirmation. The preview performs a read-only backing UUID/mount and effective service-account permission check without creating destination directories. Mapping validation rejects source/destination overlap across different logical roles that share the same backing UUID, accounting for each role's dataset path. Confirmed mappings are stored atomically as a private service-owned `/var/lib/rbp-nas/archive.json` file; updates preserve the immediately previous configuration as a mode-0600 `.previous` backup. The scheduler remains disabled: there is no UI workflow yet, no installer/systemd activation gate, no archive dependency registration/unmount gating, no durable run history/status, and no PiGallery2 library switch. Do not enable scheduling until the owner-facing UI and separately confirmed activation gate are implemented and tested.

### Tailscale
- Detect installation, version, service state, and connection status.
- Enrollment and disconnect require explicit user action through a supported authorization flow.
- Never commit, log, expose, or unnecessarily persist reusable auth keys.
- Do not silently modify tailnet ACLs, routes, DNS, or device authorization. Tailscale presence never bypasses RBP-NAS authentication.

### PiGallery2
- Detect and report service/version and media-library health.
- Preserve existing configuration, thumbnails, metadata, and library identity.
- Map photo/video libraries to logical storage roles/datasets. Read-only media access is preferred.
- Do not index or write to a bare mountpoint when the media drive is absent.
- Initial full-library indexing must be user-controlled and resource-aware for low-memory Raspberry Pi devices.

### Installer and first-run setup
- Provide a documented, repeatable installer for a clean supported Raspberry Pi OS installation.
- Preflight OS release, architecture, systemd, package manager, memory, disk space, network, existing services, mounted block devices, and dashboard-port conflicts before making changes. Preflight must be read-only; existing services and data mounts are surfaced for review, never changed automatically.
- Install the core application and explicitly selected integrations using documented supported package/version sources.
- Detect existing services and offer preserve/adopt/skip choices; never overwrite their configuration by default.
- Installer reruns must be idempotent and must not duplicate units, reset credentials, or recreate configuration.
- Generate or collect secrets locally, keep them out of logs and Git, and install least-privilege service accounts, systemd units, and narrowly scoped helpers.
- Back up configuration before changes, validate candidates, and provide rollback and a final verification report.
- Never format or repartition a drive as part of installation.

### Updates, backup, restore, and uninstall
- Updates preserve the registry, secrets, service identities, folder IDs, Samba shares, integration configuration, and user data.
- Configuration migrations are versioned, backed up, validated, and recoverable.
- Backups clearly distinguish application metadata/configuration, secrets, and user data; secret-bearing backups must be protected.
- Restore previews conflicts and must not silently overwrite newer data or existing service identities.
- Uninstall leaves user data and existing service configuration untouched unless the user separately confirms removal.

### Installable product acceptance

- A user with a supported Raspberry Pi, network access, and a suitable extra drive can follow one documented install path and finish initial setup through a browser.
- The user does not need to manually install/configure each supported integration or edit privileged Linux configuration files for the tested standard installation path.
- The setup wizard clearly separates optional integrations and requires explicit authorization for network enrollment and service configuration.
- The installer detects pre-existing services and drives and preserves them unless the user explicitly chooses a reviewed adoption/migration workflow.
- The compatibility matrix is backed by repeatable tests on the listed Raspberry Pi models and OS images.

## 11. Current implementation boundary

The current `main` branch implements the web dashboard, authentication/CSRF, host metrics, read-only drive inventory, UUID-based metadata registration, explicit storage mount/unmount via a restricted helper, per-drive managed Samba share controls, automatic inventory refresh, and regression coverage for the storage/Samba safety cases.

The repository does not yet contain a complete installer or integrated Syncthing, Tailscale, or PiGallery2 adapters. It also does not yet provide logical storage-role replacement or full adoption of existing system-managed drives. Existing installations of those services must remain untouched while the storage-management foundation is used.


## Storage helper diagnostics

- Privileged storage helper failures must preserve and report the underlying command's stderr/stdout (with bounded output) or a clear timeout message. Never replace an actionable unmount failure such as a busy mount with a generic error; do not use force or lazy unmount as an automatic workaround.


- Regression coverage must simulate `errno.ENOTCONN` from stale FUSE mountpoint metadata access. Recovery must use a normal, UUID-verified unmount and explicit remount; never force/lazy-unmount or modify filesystem contents.


### Installer implementation status update
The repository now contains read-only preflight, account/path preparation, checksum-verified archive staging, durable write-ahead transactions, first-run administrator password setup, and separately confirmed service activation. Re-running the same verified release is a no-op only after archive staging, installed file hashes, runtime manifests/dependencies, inactive configuration candidates, and active service health are revalidated. Different releases, partial installs, modified files, and mismatched runtime/configuration state are refused rather than repaired or overwritten. `installer/recovery.py` lists transaction journals and rolls back one current-schema interrupted transaction after exact owner confirmation; service-activation recovery stops/disables the service first, and runtime recovery removes only the recorded installer-created virtual environment before file rollback. Legacy schema-2 journals remain visible but are not automatically recoverable because they lack a durable target allowlist. Version upgrades, broader post-install verification, and clean-host compatibility testing remain. All host operations are mocked in CI; no Raspberry Pi activation has been performed.


### Service activation implementation status

A separately confirmed root-only activation phase is now implemented in `installer/activation.py`. It publishes only the exact generated helper-only sudoers policy, checks the expected helper grants, sets the service bind address (loopback by default; optional specific private LAN or Tailscale address), reloads systemd, enables/starts the unit, and checks active state plus local API health. Activation changes use the durable transaction journal. On failure it attempts service stop/disable and systemd reload before reverting the runtime bind setting and newly published sudoers policy; if cleanup fails, it retains the journal and does not claim a successful rollback. The previously installed unit file is retained as an inactive artifact for retry. CI mocks all host commands; real Raspberry Pi/systemd/sudoers behavior remains unverified. Existing independent sudo privileges are not audited. Public/wildcard bind addresses are rejected.



### Service dependency registry and unmount guard

- RBP-NAS maintains a separate schema-versioned service dependency registry. Each record identifies a validated dependency ID, logical role ID, supported consumer type (`samba`, `syncthing`, or `pigallery2`), service-specific target identity (share name, Syncthing folder ID, or gallery library identity), and active/inactive state.
- Dependency records are adapter-owned metadata. The browser API is read-only for dependency records; clients cannot create, deactivate, or delete a dependency to bypass storage safety.
- Role listing reports active dependencies. A role unmount request must fail closed with HTTP 409 and identify the active dependencies before invoking the privileged helper.
- Registry corruption, unsafe file type, invalid identity, or unsupported schema blocks role operations rather than being interpreted as an empty dependency list.
- This registry and unmount guard do not themselves stop or gate services. No service adapter may consume a role path until its service-specific gating, missing-drive behavior, startup ordering, and failure recovery have regression coverage. Existing service configurations and mappings remain untouched.


### Syncthing discovery and lifecycle boundary

- Syncthing discovery is read-only. It may inspect only an explicitly configured, regular, non-symlink configuration file owned by the RBP-NAS service account; it must not guess a configuration location or read configuration from arbitrary browser-supplied paths.
- Folder inventory exposes only folder ID, label, path, folder type, paused flag, and a candidate logical-role match. API keys, device identities, private keys, and other configuration secrets must never be returned.
- A folder is only a role-mapping candidate when its absolute configured path is lexically contained beneath exactly one stable role service path. Existing folders outside role paths remain unmapped; no folder ID, path, folder type, device sharing, or ignore rule is changed.
- A configured `paused=true` flag is not proof that Syncthing has drained outstanding filesystem operations or released the folder. It must never alone authorize role unmount.
- Syncthing's REST API uses an API key for authenticated endpoints. Its system pause endpoint pauses devices (or all devices), not one folder. The granular config API supports per-folder configuration updates, but RBP-NAS must first verify exact installed-version behavior and runtime state before using it for lifecycle gating.
- No Syncthing folder lifecycle controls, config writes, service restarts, dependency activation, or role-path consumption are enabled by read-only discovery.
- Upstream references: [Syncthing configuration and config paths](https://docs.syncthing.net/users/config), [REST API](https://docs.syncthing.net/dev/rest.html), [REST config endpoints](https://docs.syncthing.net/rest/config), and [folder types](https://docs.syncthing.net/users/foldertypes.html).
