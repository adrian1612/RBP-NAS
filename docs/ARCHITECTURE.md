# RBP-NAS — Architecture

**Status:** Target architecture for the complete platform. Existing implementation details are called out explicitly; proposed components are not claims that they already exist.

## 1. System overview

RBP-NAS is a control plane for a small single-host NAS. It does not replace the services that perform synchronization, file sharing, remote connectivity, or gallery rendering. It coordinates them around a safe and stable storage contract.

```mermaid
flowchart TB
    U[Browser / Administrator] --> UI[RBP-NAS Web UI]
    UI --> API[Flask API]
    API --> CORE[Core controllers and registry]
    CORE --> STORAGE[Storage controller]
    CORE --> ADAPTERS[Service adapters]
    STORAGE --> UUID[UUID-verified filesystem mount]
    UUID --> ROLE[Stable logical storage role / dataset]
    ADAPTERS --> SMB[Samba]
    ADAPTERS --> SYN[Syncthing]
    ADAPTERS --> TS[Tailscale]
    ADAPTERS --> GAL[PiGallery2]
    ROLE --> SMB
    ROLE --> SYN
    ROLE --> GAL
    INSTALL[Installer / updater / recovery CLI] --> CORE
    INSTALL --> ADAPTERS
```

Tailscale is a network integration and does not consume the storage role. Samba, Syncthing, and PiGallery2 may consume one or more role/dataset paths.

## 1.1. Product packaging and first-run journey

The target deliverable is an installable Raspberry Pi software package, not merely a web application repository. The installation entry point should orchestrate the host setup and then hand routine configuration to a browser-based setup wizard.

Target experience:

1. **Preflight:** installer checks the Pi model/architecture, OS release, available memory and disk space, network, existing mounts, installed services, and port conflicts. It presents a clear plan before changing the host.
2. **Install core:** installs the RBP-NAS web application, service account, persistent configuration directories, systemd unit, and narrowly scoped helpers.
3. **Choose services:** setup wizard explains Samba, Syncthing, Tailscale, and PiGallery2 and lets the user select which to install or adopt.
4. **Set up storage:** discover the user's extra drive, identify whether it contains data, and guide explicit registration/adoption and logical role assignment. Formatting is never part of the standard setup flow.
5. **Configure integrations:** map service folders/shares/libraries to selected storage roles, ask for credentials or network authorization only through safe local flows, and preserve detected existing configuration.
6. **Verify:** check mounts, service health, permissions, share reachability, Syncthing folder availability, Tailscale connection state, and gallery library access as relevant to the selected components.
7. **Operate:** show a dashboard with storage and integration health, warnings, and clear recovery actions.

The installer should be a separate host-level program/script with a versioned manifest of RBP-NAS-owned packages, files, units, helpers, and configuration changes. The browser application must not become a root package manager or arbitrary command runner. The exact packaging format and distribution channel remain decisions for the roadmap; the user-facing promise is one supported install path with a guided first run.

## 2. Component responsibilities

### RBP-NAS core

Owns the browser UI, API, authentication, CSRF protection, host metrics, read-only discovery, persistent metadata registry, audit events, and orchestration of approved operations.

The core should remain small. It asks an integration adapter for status or a defined operation; it must not contain arbitrary Samba, Syncthing, Tailscale, or PiGallery2 command construction throughout the API layer.

### Storage controller

Owns device discovery, UUID verification, registration, protected-path checks, mount lifecycle, logical role mapping, and replacement coordination.

The storage controller is the authority for whether a logical role is actually mounted from its expected UUID. A directory existing on the root filesystem is not proof that storage is available.

### Service adapters

Each adapter owns a small, testable contract:

- **Samba adapter:** inspect configuration and status; manage only RBP-NAS-owned shares; validate, back up, reload, and roll back configuration; release only the selected managed share's sessions.
- **Syncthing adapter:** inspect service/folder health and map configured folders to storage roles while preserving upstream configuration, device identities, and folder IDs.

- **Media archive worker:** consume only explicitly mapped Syncthing photo/video folders and copy into a separate archive dataset. Run as an unprivileged service-account process on a five-minute systemd timer; use a non-overlapping oneshot service so a slow run is not duplicated. Use rsync-compatible first-copy semantics (`--ignore-existing`, no deletion flags, no in-place writes), exclude Syncthing metadata and temporary files, discover immediate phone subdirectories under the configured source, verify effective service-account read/write access, and retry safely on later runs. Verify the configured role's backing UUID and exact source/destination containment before each run. Never write through a missing role's underlying mountpoint.
- The archive is append-only by relative path: existing destination files are skipped even if a source file with that name changes. This intentionally preserves the first archived copy, not every later version. A separate version-history feature would need an explicit retention policy.
- PiGallery2 should consume the archive dataset rather than the live Syncthing workspace. Switching an existing library is a separate previewed and verified configuration change; do not rewrite the current library automatically.
- Archive status should expose last/next run, duration, copied/skipped/failed counts, and bounded diagnostics. Do not log media contents or filenames unnecessarily.
- **Current implementation boundary:** `backend/app/services/archive.py` provides an unprivileged one-shot worker. It reads a private schema-versioned mapping file, verifies the exact logical-role mount against the role UUID using block inventory and mountinfo, constrains paths to the same filesystem, rejects symlinks and overlapping trees, and checks source read/traverse and destination write/traverse access as the effective service identity, discovers immediate real child directories (one rsync invocation per phone folder), and calls fixed-path rsync with `--ignore-existing`, `--no-links`, `--no-devices`, `--no-specials`, Syncthing metadata/temp exclusions, a dedicated partial directory, and no deletion/in-place flags. It intentionally avoids `--delay-updates` to limit extra memory and disk pressure on low-memory Raspberry Pi hardware. A private non-blocking process lock prevents overlapping invocations, including manual runs. Proposed unit templates (`deploy/rbp-nas-archive.service.in` and `.timer.in`) now encode the selected service identity, worker invocation, systemd hardening, and five-minute cadence. They are now rendered for the selected service identity, included in verified installer staging, and installed as a pair in a separate durable file transaction. `systemd-analyze verify` validates both candidates. They remain inactive: installation does not reload systemd or enable/start the timer. Trusted mapping configuration now has authenticated read, preview, and confirmation API endpoints. Preview validates known logical roles, relative path boundaries, cross-mapping overlap on shared backing UUIDs (including dataset-relative roots), exact mounted UUID/filesystem identity, source read/traverse access, and destination-parent write/traverse access without creating directories. Confirmation rechecks the same conditions and atomically writes a private service-owned config under `/var/lib/rbp-nas`, preserving the immediately previous mapping file as a mode-0600 backup. A frontend workflow, durable run history/status, archive dependency registration/unmount gating, and a separately confirmed timer activation gate remain unimplemented. The archive service must register its active role dependency and block unmount while copying; the worker's process lock alone does not protect the role from unmount. `ProtectSystem=full` leaves the external `/mnt` dataset governed by filesystem permissions; it is not a substitute for per-mapping permission checks or a path-specific sandbox. Do not enable the timer before the owner-facing UI and separately confirmed activation gate exist.
- **Tailscale adapter:** inspect installation and connection state and expose explicit user-authorized enrollment/disconnect flows. It must not silently change tailnet policy.
- **PiGallery2 adapter:** inspect service/library health and map configured media roots to storage roles. Read-only media access is preferred.

Adapters must not needlessly restart unrelated services. A failure in one adapter must not make storage discovery unavailable.

### Installer and lifecycle tools

A host-level installer/updater is responsible for preflight, package installation, systemd units, service accounts, helper installation, configuration backup, migration, verification, and recovery.

The installer must be separable from the web process. The web API must not become a root shell or general-purpose package manager.

## 3. Storage identity model

Three identities must not be conflated:

| Identity | Example | Purpose |
|---|---|---|
| Physical filesystem | UUID of a partition | Proves which filesystem is mounted |
| Logical storage role | `family-photos` | Stable purpose that can be reassigned to a replacement drive |
| Display name | `Seagate Family Drive` | User-facing label; safe to change |

A service should refer to a logical dataset, for example `family-photos/library`, rather than a USB device node, drive label, or registered display name.

### Mount contract

The selected stable role path convention is `/mnt/rbp-nas/roles/<role-id>`. The authenticated API now exposes CSRF-protected mount and unmount operations that invoke the fixed root-owned storage helper. Existing drive registration and mount behavior remains at `/mnt/rbp-nas/<registered-name>`; moving existing data or mounts to role paths still requires an explicit, backed-up migration.

The read-only backing verifier compares the registered UUID/filesystem and block inventory major:minor with the original backing mount in the host mount namespace's `/proc/1/mountinfo`, then verifies dataset containment and directory existence. The root-owned helper binds that verified dataset to the stable target, refuses symlinks and non-empty targets, and verifies the target mount's major:minor. The underlying unmounted target remains root-owned mode 000. The API reconciles backing and target state separately, and normal unmount remains available to clean up a stale role mount after the backing drive disappears. This milestone does not create service dependency records or enable service consumption: `service_path_ready` and `service_consumption_enabled` remain false until the dependent-service gating work is implemented and tested.

The storage controller must be able to answer:

- Is the role assigned?
- Is the expected UUID connected?
- Is the expected filesystem mounted at a discovered backing target with matching kernel device identity? (Implemented for backing verification; exact stable role-target activation remains planned.)
- Is the mount stale or disconnected?
- Is the role safe for reads, writes, and service startup?
- Which services depend on the role?

A mountpoint directory existing without the expected mounted UUID must be reported as unavailable.

### Missing-drive behavior

When a drive is absent or stale:

- Samba must refuse new connections to the dependent share.
- Syncthing must not write to the underlying empty directory on the Pi root filesystem. Its folder must be held unavailable or the dependent service safely gated until the correct mount is verified.
- PiGallery2 must not index or write against an empty fallback path; it should report the library unavailable.
- The dashboard remains available and reports the missing dependency.
- No service should silently create a new empty library or synchronization folder on the system disk.

## 4. Drive adoption and replacement

Existing system-managed storage must be treated as an adoption candidate, not as a new empty device. This includes an existing drive mounted by `/etc/fstab`.

Adoption should:

1. Inventory the current mount, UUID, filesystem, mount options, and dependent services/shares.
2. Explain which settings RBP-NAS would manage and which it will leave untouched.
3. Create a backup of relevant configuration before any approved migration.
4. Keep the existing mount and services working until the proposed role is validated.
5. Make the ownership transition explicit and reversible.

Replacement changes the UUID assigned to a role, not the role itself. The cutover should quiesce dependent writers, verify the candidate, update the role mapping, validate every dependent service, and keep the old source untouched until the user accepts completion. Data copy, if required, is explicit, non-destructive, and verified.

## 5. Service dependency model

A role has an explicit dependency list. Before an unmount or replacement, RBP-NAS displays all dependent services and requires a safe transition.

| Service | Uses storage? | Required behavior when role is unavailable |
|---|---:|---|
| Samba | Yes | Deny new connections; disable selected managed share before unmount |
| Syncthing | Yes, for mapped folders | Do not sync into bare mountpoint; report folder unavailable or gate dependent service |
| Tailscale | No | Remain independent of removable-drive state |
| PiGallery2 | Yes, for media libraries | Do not scan or write to bare mountpoint; report library unavailable |
| RBP-NAS dashboard | Registry/metadata only | Remain available and show degraded storage/service state |

The exact Syncthing and PiGallery2 service-gating mechanisms must be proven with integration tests before being enabled by the installer. Avoid broad service restarts when only one dataset changes. A mode-000 underlying directory blocks ordinary unprivileged writers but is not a sufficient guard for root-run services; service-specific systemd/API gating is mandatory before any adapter may consume a role path.

## 6. Configuration and data ownership

RBP-NAS metadata and service configuration are not the same as user files.

- RBP-NAS secrets and host configuration live outside the repository in protected system locations.
- RBP-NAS registry and operational metadata live outside the application checkout.
- Each integration retains its upstream configuration directory and identity data.
- User files, photos, and synchronization data stay on the assigned storage role.
- The installer records which files, packages, units, shares, and helper binaries it owns.
- No upgrade should replace an upstream config directory with a newly generated default.
- Backups containing credentials or private keys must be protected and must not be logged or exposed through the UI.

## 7. Privilege and process boundaries

- The web server runs as an unprivileged service user.
- Privileged storage/Samba operations use fixed root-owned helpers with narrowly scoped authorization.
- Future privileged adapters must expose named, validated operations—not arbitrary command strings, package names, file paths, or shell fragments.
- All subprocess calls use argument arrays, bounded timeouts, and captured/filtered diagnostics.
- systemd units use least privilege and resource limits appropriate for the target Pi.
- The current Samba helper requires `AF_NETLINK` to be allowed by the RBP-NAS service sandbox for Samba interface discovery.
- Service secrets are never passed through browser-visible API fields or written to logs.

## 7.2. OpenMediaVault reference principles

OpenMediaVault (OMV) is an open-source Debian NAS project with a similar browser-managed storage and service objective. Its official documentation and source are useful design references, but RBP-NAS requirements and safety rules remain authoritative. Reference the upstream documentation when designing storage, user/share permissions, service configuration, diagnostics, and extension points.

Patterns worth adapting:

- **Central storage identity:** OMV gives filesystems and shared folders stable internal identities; services refer to shared-folder UUIDs rather than reconstructing paths independently. RBP-NAS follows the same principle with filesystem UUIDs and stable logical role IDs. Service adapters should resolve trusted server-side role references to paths.
- **Shared-folder abstraction:** one logical dataset can be selected by multiple services. RBP-NAS should preserve this model while keeping physical drive identity, logical role identity, and service-specific target identity distinct.
- **Dependency-aware lifecycle:** OMV prevents unmount/removal when a shared folder is still referenced by a configured service. RBP-NAS should go further with explicit durable dependency records and verified service quiescence/release before unmount.
- **Layered permissions:** OMV distinguishes service-level user/share privileges from underlying POSIX filesystem permissions and ACLs. RBP-NAS must likewise avoid conflating NAS UI authorization, Samba share access, and Linux filesystem ownership/ACLs.
- **Managed configuration:** OMV treats several host configuration files as generated/managed state and warns against hand-editing them. RBP-NAS should use explicit desired configuration, previews, backups, validation, transactional application, and drift detection rather than ad-hoc text edits.
- **Modular service integration:** OMV exposes optional capabilities through plugins. RBP-NAS should keep integrations behind narrow adapters and optional feature boundaries, without adding heavyweight dependencies to the core Raspberry Pi runtime.
- **Operational diagnostics:** expose service health, logs, and actionable failures in the UI, while keeping secret material out of diagnostics.

Important differences and cautions:

- OMV's filesystem adoption documentation recommends removing existing non-root filesystem entries from `/etc/fstab` and remounting through OMV for its own database to own those volumes. RBP-NAS must **not** adopt this migration policy for existing installations. Existing drives and mount entries must be discovered and preserved; migration is explicit, optional, reversible, and tested on spare media.
- OMV's shared-folder documentation notes limitations in identifying which configured service holds a folder reference. RBP-NAS's dependency registry and service-specific adapters are intended to provide explicit consumer identity instead.
- OMV's user/share privileges do not replace POSIX permissions or ACLs. RBP-NAS must explain and enforce each layer separately.
- OMV's configuration-generation model should not be copied as direct file replacement without its full validation and recovery semantics.

Primary upstream references:
- [OMV architecture and configuration flow](https://docs.openmediavault.org/en/stable/development/howitworks.html)
- [OMV filesystem management](https://docs.openmediavault.org/en/stable/administration/storage/filesystems.html)
- [OMV shared folders, permissions, and service references](https://docs.openmediavault.org/en/stable/administration/storage/sharedfolders.html)
- [OMV configuration files and generated-state warning](https://docs.openmediavault.org/en/latest/various/files.html)
- [OMV user and group management](https://docs.openmediavault.org/en/stable/administration/users.html)
- [OMV feature and plugin model](https://docs.openmediavault.org/en/stable/features.html)

## 7.1. Privileged-operation and authorization architecture

The privileged-operation boundary is a first-class subsystem shared by storage and integration controllers.

Target request flow:

1. The browser submits a named action with only user-selectable business parameters.
2. Authentication identifies the NAS user; application authorization checks the required capability on the backend. Frontend visibility is never an authorization boundary.
3. A controller loads trusted server-side metadata, resolves the target by stable identity, validates current preconditions, and creates an operation/audit record.
4. For sensitive configuration changes, the API provides a preview bound to the exact target and proposed change. A separate confirmation must refer to that preview and be invalidated if the underlying configuration changes.
5. The controller invokes one fixed root-owned helper operation through the installed least-privilege policy. The helper independently validates its exact arguments, trusted root-controlled configuration, target identity, and allowed operation.
6. The helper backs up and validates configuration, applies the change transactionally where possible, and returns a bounded structured result.
7. The controller independently verifies postconditions, finalizes the audit record, and reports success only when the host state matches the requested outcome.

The application permission engine and OS privilege boundary solve different problems: a permitted NAS user may request an operation, but only a fixed helper may perform the corresponding host mutation. Neither layer replaces the other.

A capability definition should bind:
- Stable operation/capability ID and required application permission.
- Controller handler and exact helper operation.
- Strict parameter schema and server-side target resolution.
- Preconditions, postconditions, timeout, and expected impact.
- Preview/confirmation policy and expiry where applicable.
- Backup, transaction, rollback, and interrupted-operation recovery behavior.
- Structured, secret-redacted audit metadata and user-facing error classification.

The web service must never accept a command string, executable, arbitrary filesystem path, UID/GID, package list, or raw configuration payload as a privileged request. Root helpers must not trust the web process to have validated arguments correctly. The installer owns publication and validation of the fixed sudoers allowlist; helper source and installed binaries remain root-owned and unwritable by the service account.

The initial deployment supports one administrator identity. The architecture reserves an application-level role model for future administrator/operator/read-only accounts, but Linux service identity is not an application user and current authentication must not be described as multi-user RBAC.

Persistent mount configuration is a separate capability from transient mount/unmount. A future boot-mount operation must preview the exact UUID-based configuration change, preserve unrelated fstab entries, detect conflicts and concurrent edits, back up and validate the candidate, apply atomically, and verify resulting mount behavior. No registration, discovery, or ordinary mount endpoint may edit fstab.

Audit records should include actor, operation ID, stable target identity, start/end time, outcome, and bounded non-secret diagnostics. Secrets and credential material are excluded. Raw helper stdout/stderr is not reflected into browser responses; controllers return bounded failure categories and retain only reviewed, secret-redacted audit diagnostics. The system must distinguish authorization, sudo/helper, validation, execution, rollback, and postcondition failures.

**Current implementation boundary:** password-based single-administrator authentication and CSRF protection exist; protected API routes use a centralized named-capability policy, and storage/Samba use restricted helpers. Drive mount/unmount re-discovers the filesystem by UUID and verifies the exact expected managed mountpoint after helper execution before reporting success. The current administrator receives the full operational capability set; operator and read-only profiles are defined but are not assignable through account management. The durable operation journal now covers storage mount/unmount, logical-role mount/unmount, and Samba share enable/disable. It records actor, capability, operation, stable target identity, timestamps, status, outcome, and bounded non-secret diagnostics; `/api/operations` exposes authenticated history. Records are atomically replaced with private permissions. Startup recovery changes leftover `running` records to `interrupted` with outcome `unknown`; it does not assume whether the host mutation occurred. Journal failure blocks these audited helper calls. Physical and role mount controllers verify their postconditions; Samba records helper completion but still lacks independent live-state verification. Other privileged helper paths, preview-bound confirmations, multi-user account/role management, and fstab management remain unimplemented.

## 8. Installer and update model

The installer is a separate host-level entry point. It should have four modes of work:

1. **Preflight:** report OS, architecture, available memory/disk, package/service state, mounts, and conflicts without changing the host.
2. **Install or adopt:** install missing components or explicitly adopt existing ones, backing up candidate configuration first.
3. **Verify:** check versions, enabled services, permissions, API health, storage guards, and integration health.
4. **Recover or update:** apply versioned changes with backups, validation, and rollback.

Installation must be idempotent and support optional integrations. Existing installations must be detected before configuration is written. Updates must preserve secrets, service identities, folder IDs, shares, registry metadata, and user data.

## 9. Current versus target deployment

Current repository deployment remains partially manual. The repository now includes read-only preflight, explicit Debian prerequisite handling, verified archive staging, transactional static payload/runtime/configuration phases, one-time first-run administrator setup, and a separately confirmed activation phase. Activation publishes the exact helper-only sudoers policy, checks the expected helper grants, reloads systemd, enables/starts the unit, and verifies local API health. It defaults to loopback and allows an explicit private LAN/Tailscale interface address. Failure cleanup is journaled; incomplete cleanup leaves the transaction available for recovery. The installer is still not a complete all-in-one lifecycle tool:

- One systemd unit runs the Flask/Waitress application.
- The frontend is built separately.
- The storage and Samba helpers are manually installed and separately authorized.
- The repository does not currently contain an all-in-one installer or integrated Syncthing, Tailscale, and PiGallery2 adapters.

A metadata-only logical storage role registry now separates role ID, display name, physical UUID, filesystem, and relative dataset path. Authenticated read/create endpoints report whether the referenced drive is connected and registered; they explicitly label the role as metadata-only. Role path activation and service integration remain unimplemented. The remaining target deployment work includes versioned upgrade/update flows, immutable release assets, broader verification, and selected service adapters. Same-release idempotent reruns and explicit rollback for current-schema transaction journals are implemented. Documentation must continue to label these as planned until code, tests, and hardware verification exist.

## 10. Decisions required before a generic installer

Do not silently decide these while coding the installer:

- Supported Raspberry Pi OS releases and CPU architectures.
- Whether the installer creates a dedicated `rbp-nas` system account or supports the existing `admin` account model. The current deployed unit uses `admin`.
- The canonical stable mountpoint convention and migration of current name-based paths.
- Supported installation/version strategy for PiGallery2 and Syncthing.
- Exact Syncthing folder-unavailable behavior when a role is missing.
- PiGallery2 service deployment model and resource limits for a 1 GB Pi.
- How Tailscale enrollment is initiated and how the user sees the authorization URL.
- Which configuration and secrets are included in backup, and how backup encryption/restore is handled.



## 5.1. Durable dependency records and unmount guard

The backend has a separate schema-versioned dependency registry. A record binds a logical role to one service consumer and its service-specific target identity: Samba share name, Syncthing folder ID, or PiGallery2 library identity. Records have explicit active/inactive state and are owned by service adapters, not by browser requests.

Role listing exposes active dependency metadata. Before invoking the privileged role-unmount helper, the API reads the registry and returns HTTP 409 if any active dependency remains. A missing, malformed, symlinked, or unsupported registry is an error and fails closed; it is never treated as an empty dependency list.

This is a metadata and unmount-safety foundation only. It does not stop, pause, or gate a service and does not prove that a service has released open files or stopped writing. Service-specific lifecycle adapters, verified process/service state, and missing-drive write protection remain mandatory before any consumer may use a role path. Existing Samba, Syncthing, and PiGallery2 configuration is not changed by this milestone.


## 5.2. Syncthing read-only discovery foundation

The initial Syncthing adapter is deliberately read-only. The backend accepts only an administrator-configured config file path, verifies that the file is regular, non-symlinked, bounded in size, and owned by the RBP-NAS service account, then parses folder ID, label, path, type, and the configured paused flag. The API never returns the GUI API key or other configuration secrets.

A candidate role mapping is reported only when the folder path is an absolute, lexically safe descendant of exactly one stable role path. Existing folders on legacy paths remain unmapped. Discovery does not create dependency records, modify config, pause folders, restart Syncthing, or enable role consumption.

Syncthing's documented REST API key protects authenticated endpoints. The documented system pause operation pauses a device or all devices, not a single folder. The granular config API exposes per-folder configuration operations; however, setting a folder's `paused` flag is not treated as proof that outstanding writes have drained or that filesystem handles are released. The lifecycle adapter remains disabled until exact-version behavior, runtime status, write quiescence, service startup gating, and missing-drive failure behavior are independently verified.

Configuration paths must be discovered using the running service account and its actual command-line options. Syncthing changed its default Unix configuration directory in version 1.27, so hard-coded legacy paths are not acceptable. See [Syncthing configuration paths](https://docs.syncthing.net/users/config) and [REST API documentation](https://docs.syncthing.net/dev/rest.html).
- Upstream behavior assumptions: Syncthing writes received files to temporary names such as `.syncthing.<name>.tmp` and renames them into place after completion; the worker excludes Syncthing temporary-name patterns. Rsync `--ignore-existing` skips receiver files already present, and `--partial-dir` keeps interrupted transfers separate from final archive filenames. References: [Syncthing synchronization behavior](https://docs.syncthing.net/users/syncing.html), [rsync manual](https://rsync.samba.org/ftp/rsync/rsync.html).
