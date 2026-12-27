# RBP-NAS — Roadmap

This roadmap distinguishes the functioning foundation from the product work still required. A milestone is complete only after implementation, regression tests, documentation, CI, and relevant hardware checks are verified.

## Product outcome

A Raspberry Pi owner with a supported Pi, network access, and an extra suitable USB drive should be able to install RBP-NAS, complete a guided browser setup, and leave with a working personal NAS. The installation flow should hide routine Linux service configuration while remaining transparent about every privileged change and every existing drive/service it detects.

The first public-ready release must have a tested hardware/OS compatibility matrix and a documented path from a clean supported OS image to a verified NAS. “One install path” does not mean silently formatting a disk or overwriting existing services.

## Current baseline — Storage-management foundation

Implemented on `main`:

- Browser dashboard with login, session/CSRF protection, host metrics, read-only USB discovery, registration, and periodic inventory refresh.
- Restricted storage helper for explicit mount and normal unmount; the API re-discovers the UUID and verifies the exact post-operation mount state before reporting success.
- Restricted Samba helper for managed share enable/disable, candidate validation, backup/rollback, and scoped client disconnect before unmount.
- Existing Samba shares are preserved outside the RBP-NAS managed block.
- Regression tests cover helper failures, protected paths, stale FUSE `ENOTCONN`, SMB session release, and systemd network-family requirements.
- CI runs backend tests, frontend tests, and frontend production build.

This is a working storage-management foundation. It is not yet the complete NAS platform or an all-in-one installer.

## Immediate priority — Installer portability foundation

Before implementing the full service integrations, make the existing core installable on a clean supported Pi. The implementation contract and upstream references are recorded in [INSTALLER-DESIGN.md](INSTALLER-DESIGN.md).

Required sequence:

1. Installer identity building blocks implemented: `installer/identity.py` validates an existing non-root account and its actual primary group, renders the parameterized systemd template for a validated absolute application path, and prepares the username-only helper identity JSON. The storage and Samba helpers consume that trusted configuration. Implemented in part: the static payload is transactionally installed, the selected service account receives a private Python runtime, persistent secret and registry state are provisioned, and the service unit plus private sudoers candidate are installed and validated. Still required: versioned upgrade support, broader post-install verification, and clean-host compatibility testing. Same-release no-op reruns and explicit current-journal recovery are implemented.
2. Implemented foundation: `python3 installer/preflight.py` runs a read-only preflight for Raspberry Pi OS/Debian 13, 64-bit ARM, systemd, apt, memory, root free space, outbound HTTPS, dashboard port, active known services, and existing mounted block devices. It reports existing services/mounts as warnings and blocks unsupported or unsafe prerequisites. The model compatibility warning remains informational until the tested hardware matrix is published.
3. Packaging foundation implemented: CI builds the frontend away from the Raspberry Pi, assembles a minimal deployment archive with a manifest and SHA-256 checksum, and uploads it as a short-lived workflow artifact. Archive verification and bounded staging are now implemented in installer/archive.py, with checksum, manifest, path, link, duplicate-entry, and size-limit checks plus isolated extraction tests. Still required: publish immutable versioned release assets, implement explicit version upgrades, broaden post-install verification, and complete clean-host compatibility testing. Same-release reruns, current-schema recovery, Debian prerequisites, first-run credentials, and separately confirmed activation are implemented.
4. Add first-run state and a browser setup wizard.
5. Add integrations incrementally; installing the core must not require every optional service.

The installer must not automatically adopt, mount, format, or modify an attached drive. It must detect existing services and offer an explicit adoption path. PiGallery2 remains optional until its deployment model and resource budget are proven for each supported target.


## Phase 0 — Privilege and authorization foundation

**Goal:** establish a reusable commercial-NAS privilege boundary before expanding host-level controls or integrations.

Required sequence:

1. **Capability catalog:** define stable operation IDs, required permissions, parameter schemas, target identity resolution, preconditions, postconditions, timeouts, and exact helper operation mappings.
2. **Backend authorization:** introduce a centralized permission-checking layer. Initially map the existing single administrator to the administrator capability set; do not imply multi-user RBAC until account management and role assignment exist. Every state-changing endpoint must declare its required capability.
3. **Least-privilege OS policy:** audit the current sudoers grants and helpers. Replace broad wildcard grants with exact, reviewable operation boundaries where practical; helper-side validation remains mandatory. Keep the web service unprivileged.
4. **Operation lifecycle and audit:** add durable operation records for pending/running/succeeded/failed/rollback-required states, with actor, operation ID, stable target, timestamps, outcome, and secret-redacted diagnostics. Handle interrupted operations and concurrent changes safely.
5. **Preview and confirmation:** sensitive configuration operations must show the exact target and proposed change, then require a separate confirmation bound to that preview.
6. **Persistent mount configuration:** design and implement boot-time mount management as its own capability. Discover existing fstab state, preview UUID-based changes, back up, validate, atomically apply, verify, and recover. Do not modify fstab through ordinary drive registration or mount actions.
7. **UI permissions and diagnostics:** display only actions the signed-in user may request, but always enforce authorization server-side. Explain permission denial separately from missing sudo grants, helper validation, device conflicts, and failed verification.

Release gate:
- No privileged API path can invoke an unregistered helper operation.
- Browser-supplied commands, arbitrary paths, account IDs, or raw configuration are never passed to root.
- Unauthorized requests are rejected before helper invocation.
- Helper argument tampering and stale previews are rejected.
- Audit records contain no secrets and survive process restart.
- Configuration failure and rollback failure are visible and recoverable.
- CI covers authorization, helper allowlists, audit redaction, interrupted operations, and failure injection.
- Hardware validation of boot-time mounting uses disposable configuration and spare media; never the existing Seagate data drive.

Implemented foundation: a centralized named-capability policy now protects authenticated read and state-changing API routes. The signed session exposes the current administrator role and its capabilities; unknown/malformed roles fail closed; read-only permissions are tested to block registration and helper invocation. Operator/read-only profiles are defined but cannot yet be assigned through account management. The current single-admin authentication, CSRF protection, restricted storage/Samba helpers, and installer-generated helper-only sudoers policy are useful foundations, not completion of this phase.

Implemented foundation: storage mount/unmount, logical-role mount/unmount, and Samba share enable/disable now write durable intent and outcome records, exposed through authenticated `GET /api/operations`. Helper output is not reflected into browser responses; interrupted records are marked outcome-unknown after restart. Journal failure prevents these audited helper calls. Physical storage and role mount controllers verify postconditions; Samba live-state verification remains outstanding. Still required: audit every remaining privileged helper path, add preview-bound confirmations, review/tighten exact sudoers command grants, implement multi-user account and role management, and add boot-time mount configuration. Interrupted records deliberately report unknown host outcome; they do not trigger automatic retries or rollback.

## Phase 1 — Logical storage roles

**Goal:** decouple service paths from physical drive names and UUIDs.

Implemented foundation (metadata-only):

- Added a separate schema-versioned logical role registry; existing drive registration records are not rewritten.
- Added validated role IDs, display names, filesystem UUID references, and relative dataset paths. A drive may back multiple roles.
- Selected the stable service path convention `/mnt/rbp-nas/roles/<role-id>`; existing registered-drive paths remain unchanged.
- Added authenticated `GET /api/roles` and CSRF-protected `POST /api/roles`; creation requires an existing registered drive.
- Added authenticated, CSRF-protected `POST /api/roles/<role-id>/mount` and `/unmount` endpoints backed by the fixed privileged helper.
- Role listing reconciles original backing mount and stable role target independently using host mountinfo and block inventory. It reports the target mounted only when exactly one mount record exists at the exact role path with the expected major:minor identity.
- Added safe handling for active bind targets in block inventory so the role bind mount does not make the original backing mount ambiguous.
- Normal role unmount does not require the backing drive to remain discoverable; it requires an exact block-backed mountpoint and uses normal `umount` only. This allows cleanup after drive loss without force/lazy unmount.
- Added API/helper regression coverage for authentication, CSRF, verified activation, idempotency, wrong-target refusal, missing backing, and cleanup after backing-drive disappearance.
- Role mount verification is deliberately not service enablement: `service_path_ready` and `service_consumption_enabled` remain false.

Still required:

- Durable service dependency records and verified service gating around the mounted role paths; no service adapter may consume them yet.
- Role remapping/replacement with explicit preview, backup, and rollback.
- Service-specific missing/stale-drive write protection and dependency-aware unmount blocking.
- Service dependency records and missing/stale-drive write protection.
- Versioned registry migration and backup/restore integration.
- Hardware validation using spare media before any existing live drive is adopted.

Release gate: existing drive registrations and mount behavior remain compatible; no service integration may write to an unverified role.

## Phase 2 — Adopt existing system-managed drives

**Goal:** bring existing drives such as the current Seagate into RBP-NAS without losing their current behavior.

Deliverables:

- Discover mounted partitions and existing `/etc/fstab` relationships.
- Show current mount options, UUID, Samba shares, and application dependencies.
- Add an explicit adoption workflow with preview, backup, and rollback.
- Support monitoring and share management before offering mount-lifecycle ownership.
- Define a safe, reversible migration from existing static mount configuration to role-managed mounts.
- Preserve data, existing share names, and Syncthing/PiGallery2 paths.

Release gate: test on a spare device and a disposable configuration first. Do not use the live Seagate as a development or test disk.

## Phase 3 — Service integrations

**Goal:** make the intended services visible and safely manageable from the dashboard.

### Samba

Build on the existing managed-share helper, add service health and role-based share mapping, and preserve unmanaged shares.

### Syncthing

Detect and monitor the service; preserve configuration, device identity, folder IDs, and peer relationships; map folders to logical datasets; prove missing-drive protection.

Add the non-destructive photo/video archive workflow:
- Configure explicit Syncthing-folder-to-archive-dataset mappings, preserving all existing folder IDs and device relationships.
- Run a supervised, non-overlapping archive job every five minutes.
- Copy only files absent from the archive (rsync `--ignore-existing` semantics); never propagate deletions, overwrite archived paths, or use in-place writes.
- Exclude Syncthing temporary files, verify stable role UUID/mount identity, safely retry interrupted runs, and expose run status/diagnostics.
- Point PiGallery2 at the archive dataset only after initial population and a separately confirmed, reversible library switch.
- Test source deletion, same-path source modification, duplicate runs, interrupted transfers, missing/wrong drive, temporary files, and low-resource scheduling.

Initial implementation: `backend/app/services/archive.py` contains a one-shot, unprivileged archive worker with private explicit parent-folder mappings, UUID/major:minor mount verification, same-filesystem path checks, symlink/path-overlap refusal, automatic immediate phone-subdirectory discovery, effective service-account access checks, Syncthing metadata/temp exclusions, rsync first-copy semantics, and a private process lock. The installer renders, stages, transactionally installs, and validates the archive service/timer pair as inactive units. Automated tests cover worker behavior, permission denial, retention, mapping preflight, and transactional unit install/rollback. The administrator API supports mapping read, preview, and confirmation; preview verifies role UUID/mount identity and effective service-account access without creating directories, while confirmation atomically saves private service-owned configuration. The service/timer pair is rendered, staged, transactionally installed, and validated but remains inactive. Still required before release: the owner-facing archive mapping UI, archive dependency registration and unmount/service gating, a separately confirmed timer activation gate, persistent run status/metrics, Syncthing quiescence/stability policy, PiGallery2 archive-library migration, and hardware validation on spare media.

### Tailscale

Detect and monitor installation and connection state; add explicit enrollment and disconnect flows without storing auth keys or changing tailnet policy.

### PiGallery2

Detect and monitor the service; map media libraries to logical datasets; preserve gallery configuration and thumbnails; make initial indexing explicit and resource-aware.

Release gate: each adapter has isolated tests, failure handling, secret redaction, and at least one spare-drive hardware test for storage-dependent behavior.

## Phase 4 — Fresh installation package

**Goal:** install the complete platform on a clean supported Raspberry Pi OS host.

Deliverables:

- Read-only preflight report.
- Idempotent installer with optional integrations.
- Supported OS/architecture and package-version matrix.
- Service account, systemd units, configuration directories, restricted helpers, and permissions.
- Local secret generation/input without logging secrets.
- Integration setup and optional-service skips.
- Post-install verification report and recovery instructions.
- Safe handling of already-installed components.

Release gate: repeat installation on a clean disposable Pi image; rerun installer and verify it does not duplicate services or overwrite configuration.

## Phase 5 — Safe drive replacement

**Goal:** replace physical media without re-pairing clients or rebuilding service configuration.

Deliverables:

- Explicit role replacement wizard with old and new UUID preview.
- Non-destructive copy plan and verification where data migration is required.
- Service quiescence and storage guard during cutover.
- Stable Syncthing folder IDs and device identities.
- Stable Samba share names and permissions.
- Stable PiGallery2 library roots.
- Rollback to the previous drive if validation fails.

Release gate: exercise missing-drive, wrong-drive, stale-mount, incomplete-copy, failed-service-start, and rollback scenarios using spare media.

## Phase 6 — Update, backup, restore, and release

**Goal:** make the NAS package maintainable after installation.

Deliverables:

- Versioned release artifacts and supported upgrade path.
- Configuration and registry backups before migrations.
- Explicit selection of user data included in backups.
- Protected handling of secrets and private keys.
- Restore preview and conflict protection.
- Health verification and rollback after failed updates.
- Uninstall behavior that preserves user data and service configuration by default.

Release gate: restore a backup onto a clean test host and verify storage roles, service identities, and integrations without overwriting newer data.

## First customer-ready release gate

Before describing RBP-NAS as ready for other Raspberry Pi owners, verify the full journey on clean test images for every model/OS combination listed as supported:

- Install from the documented single entry point and complete preflight without manual configuration-file edits.
- Finish browser-based first-run setup and choose optional services.
- Attach and register a spare drive containing either test data or no data; no drive is automatically formatted.
- Access files through the configured Samba share.
- Verify a mapped Syncthing folder without changing device or folder identity during storage-role changes.
- Verify Tailscale enrollment only after explicit user authorization.
- Verify PiGallery2 reads the selected library and does not scan an absent drive's bare mountpoint.
- Reboot and verify selected services, mount guards, and dashboard health recover correctly.
- Rerun the installer and verify idempotency and preservation of all user configuration/data.
- Test at least one absent-drive, stale-mount, and failed-service recovery scenario.

## Working rules for every phase

- Work directly on `main` as the project currently does; do not introduce branches unless the project owner changes that workflow.
- Inspect the complete affected flow before changing it.
- Every production bug gets a regression test or a documented prevention rule.
- Investigate and fix every CI failure before moving on.
- Run backend tests, frontend tests, and production build after relevant changes.
- Use the spare Ultra drive for hardware tests. Preserve the Seagate data drive.
- Never claim completion from a code change alone; report test, CI, and hardware verification separately.


Installer progress: read-only preflight, explicit Debian prerequisites, verified archive staging, transactional payload/runtime/configuration phases, first-run password setup, separately confirmed activation, same-release no-op reruns, and an operator-facing current-journal recovery CLI are implemented with mocked failure/rollback tests. This is still a partial installer: version upgrades, broader post-install verification, and clean-host hardware/OS compatibility testing remain.


### Installer coordinator progress

- Implemented: `installer/install.py` performs read-only preflight, resolves the selected existing account, verifies the deployment archive, renders the systemd/identity/sudoers candidates, and prints a host-change plan.
- Implemented: exact owner confirmation gates isolated package extraction and candidate rendering. This creates staging files only; it does not alter live host paths or activate services.
- Implemented in subsequent milestones: transaction-backed static payload installation, runtime provisioning, and inactive final configuration candidate validation. The later activation milestone implements sudoers publication, systemd reload/enable/start, local health checks, and activation rollback. Same-release reruns and phase-aware recovery are also implemented in subsequent milestones. A staged package alone is not an installation.


### Transactional static core payload milestone

- Implemented: `installer/payload.py` installs the verified static application tree, fixed storage/Samba helpers, username-only trusted identity file, and an ownership/hash manifest using the durable file/directory transaction journal.
- Implemented: the payload phase requires root execution and a separate exact owner confirmation, rejects existing app/helper/config destinations instead of merging or overwriting, syntax-checks privileged helpers before mutation, and rolls back injected failures.
- Implemented in the subsequent runtime/configuration milestone: service-account virtualenv provisioning, persistent secret/registry configuration, and inactive systemd/private sudoers candidate installation and validation. At the time this runtime/configuration milestone was first delivered, activation and prerequisites were still pending. Those phases are now implemented in the later milestones below; full rerun/idempotency and recovery behavior remain pending.


### Runtime and inactive configuration milestone

- Implemented: `installer/runtime.py` builds the backend virtual environment as the selected existing service account, installs only the repository's Python requirements, runs `pip check`, and records a runtime manifest.
- Implemented: creates a persistent random Flask secret, a root-controlled environment file, and service-owned `/var/lib/rbp-nas` registration state. No administrator password is generated or defaulted; login remains disabled until first-run credential setup exists.
- Implemented: `installer/configuration.py` installs the rendered systemd unit and validates it with `systemd-analyze verify`. The sudoers policy is stored and validated in a private candidate directory outside `/etc/sudoers.d`, avoiding accidental immediate authorization.
- Implemented: both candidate writes share a durable transaction and roll back when either validator rejects the configuration.
- Implemented in the subsequent first-run milestone: explicit installation of a fixed Debian prerequisite allowlist without package upgrades/removals, preflight package enforcement, and one-time browser administrator password setup using a salted PBKDF2 hash. The later activation milestone implements sudoers publication, systemd daemon reload/enable/start, and post-install health checks. Same-release reruns and current-schema transaction recovery are now implemented; version upgrades remain planned.
- No Pi deployment or live service activation was performed.


### First-run security and OS prerequisite milestone

- Implemented: `installer/packages.py` checks the fixed core package set (`python3`, `python3-venv`, `sudo`, `util-linux`, `systemd`, `rsync`) and installs only missing packages after an exact owner confirmation. Apt is invoked with `--no-upgrade` and `--no-install-recommends`; no package removals or optional integration installs are performed.
- Implemented: read-only preflight checks the installed package state and blocks installation while prerequisites are missing.
- Implemented: `GET /api/session` reports whether first-run setup is required. The frontend now presents a create-password screen when no administrator credential exists.
- Implemented: `POST /api/setup` is CSRF-protected and one-time, enforces matching passwords of at least 12 characters, stores only a salted PBKDF2-HMAC-SHA256 digest (600,000 iterations) in service-owned `/var/lib/rbp-nas/auth.json` with mode 0600, and signs the owner in after success.
- Implemented: existing deployments using the legacy `NAS_ADMIN_PASSWORD` environment setting remain compatible.
- Still not implemented: login throttling/account lockout, a supported credential reset/recovery flow, version upgrades and broader post-install verification.
- No Pi deployment or live service activation was performed.


### Transactional service activation milestone

- Implemented: `installer/activation.py` adds a root-only activation phase gated by `ACTIVATE RBP-NAS SERVICES`. It revalidates the systemd unit and private sudoers candidate, verifies the sudoers content is exactly the fixed helper-only policy for the selected account, refuses an existing live RBP-NAS sudoers file, and publishes the policy plus `NAS_HOST` setting in one durable transaction.
- Implemented: activation validates the live policy with `visudo`, checks all seven documented helper command forms with `sudo -l -U`, reloads systemd, enables/starts the service, checks active state, and verifies the local health endpoint.
- Implemented: default bind remains loopback. Explicit binding to one private LAN IP is supported; wildcard/public addresses are rejected. Health probing uses the configured bind address.
- Implemented: injected activation failures exercise rollback of the environment and sudoers policy. If service stop/disable cleanup fails, the transaction journal and partially activated policy/configuration are retained rather than claiming rollback succeeded.
- Limitation: an installed systemd unit is retained as an inactive artifact after failed activation; independent pre-existing sudo rules for the selected account are not audited by this phase. No real-host systemd/sudo authorization or Raspberry Pi activation test has been run.
- No Pi deployment or live service activation was performed.



### Service dependency foundation update

- Implemented: a separate schema-versioned dependency registry with validated consumer type, role ID, service-specific target identity, and active/inactive state.
- Implemented: role listing reports active dependency records; role unmount refuses with HTTP 409 before helper invocation when any active dependency exists.
- Implemented: regression coverage for registry validation/corruption and dependency-aware unmount refusal.
- Not implemented: adapters that discover and record the existing Samba shares, Syncthing folders, or PiGallery2 libraries; safe stop/pause/release verification; service startup gating; missing-drive write protection; or role-path consumption.
- Existing service configuration and data remain untouched. Do not enable service consumption until each adapter's lifecycle and failure-injection tests pass.


### Syncthing adapter — read-only discovery foundation

- Implemented: authenticated read-only folder inventory from an explicitly configured Syncthing XML config path.
- Implemented: strict file ownership/type/size checks; secret omission; folder identity/path/type/paused-state parsing; exact lexical candidate mapping to stable role paths; tests for malformed config, symlinks, legacy unmapped paths, and API secrecy.
- Not implemented: automatic config-path discovery, REST API client/authentication, pause/resume operations, proof of write quiescence, dependency activation, systemd gating, missing-drive protection, or service startup ordering.
- The installed service's real config path and command-line options must be established before enabling the adapter. Do not assume the pre-1.27 `~/.config/syncthing` default.
- A paused folder flag is not a storage-release guarantee. Do not permit role unmount or enable role consumption based on that flag alone.
