---
name: rbp-nas-product-engineering
description: Build, maintain, test, and release RBP-NAS as a safe, reusable Raspberry Pi NAS product. Use whenever working in the RBP-NAS repository, its installer, dashboard, storage management, Samba, Syncthing, Tailscale, PiGallery2, documentation, testing, upgrades, or recovery.
---

# RBP-NAS Product Engineering Skill

## Mission

Deliver RBP-NAS as a reusable product that another Raspberry Pi owner can install, configure, operate, upgrade, and recover—not merely as software that works on the original development Pi.

The product goal, scope, requirements, implementation boundaries, and acceptance criteria are defined in `docs/REQUIREMENTS.md`. Treat that document as the product source of truth.

## Required reading

Before planning or changing code, read the relevant current repository documents:

1. `docs/REQUIREMENTS.md` — product requirements, safety rules, current implementation boundary, and acceptance criteria.
2. `docs/ARCHITECTURE.md` — architecture and component responsibilities.
3. `docs/ROADMAP.md` — delivery priorities and implementation sequence.
4. The relevant specialist document, such as `docs/INSTALLER-DESIGN.md` or `docs/DEPLOYMENT.md`.

Do not assume that a planned feature is implemented. Check the current source, tests, and documentation. Keep claims about implemented, partially implemented, and planned behavior distinct.

## Product priorities

Prioritize work in this order:

1. Preserve user data, existing services, and system integrity.
2. Complete a repeatable, safe installation and first-run experience for a fresh supported Raspberry Pi.
3. Complete the reliable core: authentication, dashboard, storage discovery, adoption, mount/unmount, and Samba.
4. Implement stable logical storage roles and safe drive replacement.
5. Integrate Syncthing, Tailscale, and PiGallery2 while preserving existing installations.
6. Complete upgrades, backup, restore, recovery, diagnostics, and compatibility coverage.

Do not spend time polishing the current development Pi at the expense of reusable product requirements. Use the current Pi as a validation environment, not as the only supported target.

## Non-negotiable safety rules

- Never format, repartition, wipe, or automatically repair a filesystem.
- Never delete, overwrite, or silently migrate user data.
- Discovery and preflight must be read-only.
- Require explicit owner confirmation before adopting storage or changing existing service configuration.
- Never identify a persistent drive by `/dev/sdX`; verify stable filesystem identity such as UUID.
- Never let a dependent service write into an empty mountpoint on the Raspberry Pi root filesystem when its backing drive is missing.
- Stable logical role paths must remain unavailable to unprivileged services when unmounted: use a root-owned, mode-000 underlying target, verify the mounted target's UUID/filesystem/kernel major:minor before service use, and refuse symlinked or non-empty targets. Never enable a service adapter until role mount/unmount, missing-drive behavior, and service gating have regression coverage.
- Keep role mount verification separate from service readiness. The API may report an exact, device-verified role mount, but `service_path_ready` and `service_consumption_enabled` must remain false until dependency records and service-specific gating are implemented and tested. Mode-000 permissions do not protect against root-run services; enforce explicit service gating before role-path consumption.
- A role unmount operation must remain available after backing-drive loss so stale bind mounts can be cleaned up safely. Require the exact stable target to be a block-backed mountpoint and use normal `umount` only; never require force/lazy unmount.
- Preserve unrelated Samba shares, Syncthing configuration, device identities, folder IDs, PiGallery2 libraries, and Tailscale enrollment.
- Do not recursively chown existing user data to solve access problems.
- Never use force or lazy unmount as a routine workaround.
- The web application must not run as root. Use narrowly scoped privileged helpers with strict validation.
- Never trust usernames, UID/GID values, filesystem paths, or commands supplied by browser requests.
- Keep secrets out of source control, logs, test output, and frontend responses. Never reflect raw privileged-helper stdout/stderr into browser responses; return a bounded failure category and retain only explicitly reviewed, secret-redacted audit diagnostics.
- When state or device identity is uncertain, fail closed and explain why.

If a proposed change conflicts with a requirement or guardrail, stop and resolve the conflict before implementation. Do not weaken a safety rule just to make a test pass.

## Privilege and authorization engineering guardrails

RBP-NAS is intended to be a commercial-quality NAS product. Treat privilege management as a core cross-cutting requirement for every feature that changes host state.

- Read the privilege, authorization, and privileged-operation requirements in `docs/REQUIREMENTS.md` and the request flow in `docs/ARCHITECTURE.md` before adding a privileged action.
- Keep the web service unprivileged. Never solve a permission error by running Flask/Waitress as root or granting unrestricted sudo.
- Authentication is not authorization. Every protected operation must declare a stable capability and the backend must enforce it. Hiding a button in React is usability only, never a security control.
- Keep application-user permissions separate from Linux service-account identity and OS-level helper authorization. Do not claim multi-user RBAC until user lifecycle and role enforcement are implemented.
- Privileged operations must be named, allowlisted, strictly parameterized, bounded by timeouts, and independently validated inside root-owned helpers. Never accept browser-provided commands, executable paths, arbitrary filesystem paths, UID/GID values, package lists, or raw configuration.
- Use fixed executable paths and argument arrays; no shell interpolation. Root-controlled configuration is authoritative for service identity and allowed locations.
- Sensitive changes require a target-specific preview and explicit confirmation. Revalidate the target and detect concurrent edits immediately before applying.
- Back up configuration, validate candidates before activation, apply atomically where possible, and verify postconditions. Roll back safely on failure; retain recovery state and report incomplete rollback honestly.
- Audit actor, capability, stable target identity, timestamps, outcome, and bounded diagnostics. Never log secrets or credential material. Every controller that invokes a privileged helper must persist an operation intent before invocation, finalize the outcome after execution/postcondition checks, fail closed if the journal cannot be written, and avoid reflecting raw helper output into browser responses. Treat interrupted records as outcome-unknown; never auto-retry or claim rollback without host verification.
- Distinguish application authorization denial, sudo/helper authorization failure, helper validation refusal, host operation failure, rollback failure, and postcondition mismatch.
- Persistent boot-mount configuration is separate from transient mount/unmount. Never edit `/etc/fstab` during discovery, registration, or ordinary mount operations. Any future boot-mount feature needs a preview, conflict detection, backup, validation, atomic application, verification, and recovery tests.
- Never expand a helper's sudoers wildcard or allowlist merely to make a feature work; review the threat boundary and add focused helper tests first.

## OpenMediaVault reference use

OpenMediaVault is an approved open-source reference project because it solves a similar Debian NAS administration problem. Consult its current official documentation and source when designing storage identity, shared folders, service integration, permissions, configuration management, diagnostics, and plugin boundaries.

- Treat OMV as a design reference, not as RBP-NAS's specification. The RBP-NAS DR, safety rules, and architecture remain authoritative.
- Prefer transferable principles: stable filesystem/shared-folder identities, shared datasets consumed by multiple services, dependency-aware unmount protection, separate service-level and filesystem-level permissions, managed configuration, modular integrations, and actionable diagnostics.
- Explicitly inspect OMV's documented limitations and migration assumptions before adopting a pattern.
- Never copy OMV's recommendation to remove existing non-root filesystem entries from `/etc/fstab` as an adoption strategy for RBP-NAS. Preserve existing drive mounts and service configurations; migration must be explicit, previewed, reversible, and validated on spare media.
- RBP-NAS should not inherit OMV's documented inability to identify which service holds a shared-folder reference; use the existing dependency registry and verified service adapters.
- Do not copy generated configuration-file edits without implementing equivalent candidate validation, backups, atomic application, drift/conflict detection, postcondition verification, and recovery.
- Record the relevant upstream documentation URLs and version assumptions in the architecture/integration documentation when an external behavior informs an implementation.

## Working method

### 1. Establish the actual state

- Inspect the relevant repository files, tests, history, and CI before asking the user to run diagnostic commands.
- Prefer existing documentation and official upstream documentation over speculative inspection.
- Inspect only the code paths needed to answer the current question.
- Reuse existing abstractions and helper interfaces where practical.
- Do not repeat diagnostics that the repository or previous verified results already answer.
- For external integration behavior, consult the upstream project's current official documentation and record relevant version or compatibility assumptions.

### 2. Define the change

Before editing, identify:

- The requirement IDs affected.
- Current behavior and implementation location.
- Expected behavior.
- Safety and compatibility impact.
- Failure modes.
- Required regression tests.
- Documentation that must change.

Keep the change focused. Do not bundle unrelated refactors.

### 3. Implement safely

- Work directly on the repository's `main` branch; do not create a branch unless the owner explicitly asks.
- Preserve public API and helper interfaces unless a documented change is necessary.
- Make operations idempotent where possible.
- Validate input at every trust boundary.
- Use fixed executable paths or argument arrays, bounded timeouts, and no shell interpolation for privileged operations.
- Back up existing configuration, validate candidate configuration, apply atomically where possible, and roll back on failure.
- Keep installer, upgrade, and recovery paths safe to rerun.
- Do not deploy experimental or partially verified changes to the user's Raspberry Pi.

### 4. Test every change

Every bug or failure must lead to a root-cause explanation and a regression test or documented prevention rule.

Run the relevant checks, then the complete available suite:

- Backend pytest suite.
- Frontend unit tests.
- Frontend TypeScript and production build.
- Installer and privileged-helper tests.
- GitHub Actions CI.

Mock operating-system commands and hardware in CI. Tests must not require root, physical disks, credentials, or a Raspberry Pi unless a separate hardware test is explicitly intended. Do not assume CI can chown files or alter ownership; simulate foreign ownership through injected metadata/identity seams instead of privileged filesystem operations.

For hardware-dependent behavior, distinguish automated test evidence from actual Pi validation.

### 5. Verify before claiming completion

Do not say a fix or feature is complete merely because code was edited or a command returned success.

Verify:
- Tests cover the intended behavior and failure paths.
- Existing safety behavior remains intact.
- Documentation matches actual implementation.
- CI is green for the exact commit.
- Deployment is verified separately when deployment was part of the task.

Report any unverified hardware behavior, incomplete acceptance criteria, or remaining limitations explicitly.

## Account and installation identity rules

- Default Linux account is `admin`.
- The installer may allow selection of another existing account.
- Detect the selected account's actual UID and primary GID; never assume 1000.
- Do not silently create or substitute a missing account.
- The selected account is the default Samba identity unless a separately supported configuration explicitly says otherwise.
- Privileged helpers must consume trusted root-controlled configuration, not identity values from HTTP requests.
- Keep application files, configuration, runtime state, and user storage appropriately separated.
- systemd `User=` and `Group=` values must be rendered and validated during installation; do not assume systemd expands arbitrary environment variables in those fields.
- Respect filesystem-specific permission behavior. NTFS/exFAT/FAT mount ownership options do not apply to ext4's on-disk ownership model.

## Integration rules

### Samba
Only manage RBP-NAS-owned shares and clearly marked configuration. Validate candidate configuration before applying it. Preserve unrelated shares and sessions. Verify the expected UUID and mountpoint before allowing access.

### Syncthing
Detect the actual service mode and configuration location. Preserve device identities, keys, folder IDs, folder types, ignore rules, paths, and peer relationships.

### Non-destructive media archive
- Treat Syncthing's live tree as a synchronization workspace; archive selected photo/video folders into a separate dataset and point PiGallery2 at the archive only after explicit verification.
- The default archive schedule is every five minutes using a supervised non-overlapping oneshot job, and the worker must hold its own private non-blocking process lock so manual or alternate invocations cannot overlap it.
- Use first-copy semantics: copy only destination-missing relative paths (`rsync --ignore-existing` or a tested equivalent). Never use `--delete`, `--remove-source-files`, or in-place writes. Existing archive files are skipped even if the source changes at the same path.
- Exclude Syncthing metadata (`.stfolder`, `.stversions`, `.stignore`) and temporary/incomplete files. Discover only immediate real phone subdirectories beneath an explicitly mapped source parent; do not follow symlinks or copy special files. Check effective service-account read/traverse access on each source and write/traverse access on each destination before invoking rsync. Use safe retry semantics and do not mark a partial transfer as complete.
- Verify the expected role UUID and mount before every run; never traverse or write through an absent drive's bare mountpoint. Keep archive outside all Syncthing source folders.
- The archive systemd service/timer templates are rendered and installed as a pair through a durable installer file transaction, and both must pass `systemd-analyze verify`. This inactive unit installation is not permission to enable scheduling. The authenticated archive mapping API now requires a CSRF-protected preview and a matching confirmation, validates known logical roles and safe relative paths, and rechecks mounted UUID/filesystem identity plus effective service-account source/destination access before atomically writing private service-owned configuration with a private previous-version backup. The frontend workflow and separately confirmed timer activation gate remain incomplete. Archive service dependency registration and unmount/service gating must also be implemented so an active archive run blocks role unmount and cannot write through a missing role path. Do not reload systemd or enable/start the timer until the UI, dependency lifecycle, and activation gate are implemented and tested. `ProtectSystem=full` does not make arbitrary `/mnt` paths read-only; filesystem permissions and mapping validation remain mandatory.
- Keep mappings explicit and stable; never infer arbitrary paths from untrusted service configuration. Reject overlapping source/destination trees across all mappings that share a backing filesystem UUID, accounting for each role's dataset-relative root. Test deletion propagation, same-name modifications, cross-mapping overlap, interruption, and missing-drive behavior.
- Explain that same-drive archive protects against sync deletions, not physical drive failure or historical versions. Never silently change sync direction or trust.

### Tailscale
Use supported installation and authorization flows. Require explicit owner authorization. Never log, commit, or expose reusable auth keys. Tailscale does not bypass RBP-NAS authentication.

### PiGallery2
Preserve existing configuration, library identity, thumbnails, and metadata. Map libraries to logical storage roles. Prevent indexing or writing to a missing drive's bare mountpoint. Make indexing resource-aware and user-controlled.

## Documentation discipline

- Update `docs/REQUIREMENTS.md` when product requirements, acceptance criteria, safety rules, or implementation boundaries change.
- Update architecture, installer, deployment, integration, testing, and roadmap documents when affected.
- Clearly label implemented, partially implemented, and planned functionality.
- Record compatibility assumptions and upstream documentation links.
- Avoid duplicating the full requirements in this skill; link back to the canonical document.

## Response and collaboration style

- Be direct and practical. Explain the reason for a proposed change briefly.
- Prefer repository inspection and automated verification over asking the user to run repeated diagnostic commands.
- When a Pi command is genuinely required, give a safe, copyable command and explain what it verifies. Avoid combining unrelated actions into one opaque command.
- Never ask the user to paste passwords, secret keys, Tailscale auth keys, or other credentials.
- State exactly what changed, what tests ran, whether CI passed, and what remains unverified.
- Do not claim success before verification.
- Ask only for a decision that is genuinely needed to proceed; do not ask the user to reconfirm documented requirements.

## Definition of product completion

RBP-NAS is not complete merely because the dashboard runs on the development Pi. It is complete when another owner with a supported Raspberry Pi can follow the documented installation path, complete guided setup, safely adopt storage, use selected integrations, manage the NAS from the browser, upgrade it without losing configuration, and recover from common failures—while all documented acceptance criteria pass.


### Service dependency guardrail

- Service adapters, not browser clients, own dependency records. Each record must bind a logical role to a validated service type and its exact service-specific target identity.
- Active dependency records block role unmount before any privileged helper is invoked. Registry errors fail closed.
- Dependency metadata is not proof that a service has stopped or released storage. Never enable role-path consumption until service-specific gating, process release verification, missing-drive protection, and failure-injection regression tests exist.
- Do not infer or migrate existing Samba shares, Syncthing folder IDs/paths, or PiGallery2 library roots without explicit discovery and owner-approved mapping.


### Syncthing adapter guardrails

- Begin with read-only inspection of an explicitly configured service-owned config file. Do not guess the path; Syncthing changed its default Unix config location in version 1.27.
- Never return Syncthing API keys, device private keys, or unrelated configuration secrets.
- Do not infer role mapping for legacy folder paths. Only report a candidate when an absolute safe path is beneath exactly one stable role path.
- A folder's paused flag is not proof of drained writes or released handles. Do not unmount based on pause state alone.
- Syncthing system pause is device/all-device scoped; do not use it to pause one storage folder or disrupt unrelated sync folders. Per-folder config mutation remains disabled until installed-version behavior and safe quiescence are proven.
- Keep existing folder IDs, paths, folder types, devices, ignore rules, and peer relationships unchanged unless the owner explicitly approves a backed-up migration.
