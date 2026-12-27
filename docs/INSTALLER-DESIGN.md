# RBP-NAS Installer Design

**Purpose:** Define the supported fresh-install path before adding host-mutating installer code. This document is based on the current `main` implementation and upstream project documentation.

## 1. Supported first-install journey

1. The owner writes **Raspberry Pi OS Lite** to the boot device with Raspberry Pi Imager.
2. In Imager, the owner sets a hostname, creates the initial Linux account, configures Ethernet/Wi-Fi, and enables SSH.
3. The owner connects to the Pi and runs one published RBP-NAS install entry point.
4. The installer performs a read-only preflight and displays the planned changes.
5. After confirmation, it installs the RBP-NAS core, creates protected configuration/state locations, installs the systemd unit and reviewed privileged helpers, and enables the dashboard.
6. The owner opens the dashboard from a browser and completes first-run setup.
7. Integrations are installed or adopted only when selected. Existing services/configuration must be detected and preserved.

Raspberry Pi Imager remains responsible for preparing the operating system and first-boot network/SSH access. RBP-NAS must not attempt to image or repartition the boot device.

## 2. Initial platform scope

- Initial target: Raspberry Pi OS Lite, 64-bit, Debian 13 (Trixie), on explicitly tested Raspberry Pi models.
- Debian 12 (Bookworm), 32-bit images, and other Debian derivatives are not supported until separately tested and listed in the compatibility matrix.
- Raspberry Pi 3 Model B is a resource-constrained development target. Installation must be lightweight; indexing and other high-memory work must remain optional and clearly disclosed.
- The installer must check OS identity/version, architecture, systemd, available disk space, memory, network access, required package manager, conflicting ports, active integration services, and existing data mounts before changing the host. The current read-only implementation is `python3 installer/preflight.py` (or add `--json` for machine-readable output). It performs no installation or configuration writes.
- A preflight warning is not an automatic permission to continue. Unsupported combinations must fail closed.

## 3. Required installer properties

- Idempotent: repeated runs converge on the desired RBP-NAS-owned state without duplicating units, users, sudoers entries, or managed configuration.
- Transaction-aware: back up files before replacement, validate generated configuration, and roll back failed changes where possible.
- Ownership-aware: maintain a manifest of RBP-NAS-owned packages, files, units, helpers, and configuration. Never overwrite an upstream service configuration simply because a package is present.
- Safe by default: no formatting, partitioning, filesystem repair, fstab rewrite, data migration, service enrollment, or tailnet-policy change during core installation.
- Secret-safe: generate persistent secrets locally with restrictive permissions; never print them or store them in the repository.
- Least privilege: web process remains unprivileged; privileged operations are fixed, validated helper operations, not arbitrary shell execution.
- Observable: provide a preflight report, install log with secrets redacted, post-install health checks, and actionable recovery instructions.
- Offline-aware: clearly distinguish required packages and optional integrations that cannot be installed without network access.

## 4. Blocking portability issues found in current code

The current implementation is not yet generic enough to install safely on an arbitrary new Pi:

- `deploy/rbp-nas.service` hardcodes `User=admin`, `Group=admin`, and paths under `/home/admin/apps/rbp-nas`.
- `backend/helpers/rbp-nas-storage` mounts NTFS/exFAT/FAT filesystems with hardcoded `uid=1000,gid=1000`.
- `backend/helpers/rbp-nas-samba` hardcodes Samba access as `valid users = admin`.
- `backend/app/services/drives.py` and the API default to fixed helper paths under `/usr/local/libexec`; the discovery helper is invoked through sudo.
- `docs/DEPLOYMENT.md` describes a manual installation tied to the existing `admin` account.

Before a public installer is considered safe, define and implement a consistent account and permission model. The default account name is `admin`, but the installer must let the owner replace it. Detect the selected account's real UID and primary GID; never assume they are 1000. Use the selected account consistently for the RBP-NAS systemd service and default Samba share access. Keep the web process unprivileged and grant it only the fixed helper operations it needs. Do not silently create a second service account or assume that the initial Imager account is always named `admin`. If the selected account does not exist, the installer must explain the prerequisite and stop safely rather than creating or modifying accounts without explicit owner approval.

## 5. Integration policy

- **Samba:** use distribution packages and systemd; preserve existing `smb.conf` content and shares. Validate candidate configuration with `testparm` before applying it. Only RBP-NAS-managed share sections may be changed.
- **Syncthing:** detect and adopt an existing instance without replacing its configuration, device ID, folder IDs, or peer relationships. Its upstream documentation distinguishes system and user systemd services; server deployments need a deliberate service model.
- **Tailscale:** install only when selected and require the owner to authorize enrollment through the official login flow. Never embed auth keys in the installer or silently change tailnet policy.
- **PiGallery2:** keep optional until its supported deployment model and resource profile are verified for each target. Its official installation documentation recommends Docker and documents ARM64 images; 32-bit ARM images are no longer built. Do not silently introduce Docker into the default platform, which is designed to remain lightweight.

A service already installed on the host is an adoption candidate, not permission to overwrite or restart it.

## 6. Implementation sequence

1. Complete installer-side account selection and path portability: validate an existing non-root account, resolve its primary group, render `deploy/rbp-nas.service.in`, and prepare the root-owned identity configuration. Add regression tests for renamed accounts, non-1000 UID/GID, missing accounts, root rejection, and unsafe paths.
2. Implemented foundation: read-only preflight is available as `python3 installer/preflight.py` (`--json` emits a structured report). It checks OS/version, architecture, systemd, memory, free space, network, apt, dashboard port, active integration services, and existing block-device mounts. Existing services and mounts are surfaced as adoption/review warnings, never modified.
3. Implement the idempotent core installer and uninstall/recovery safeguards.
4. Implement first-run state and browser setup wizard.
5. Add one integration adapter at a time, with documentation-derived contracts and tests.
6. Validate the full journey on clean disposable OS images and spare drives before publishing a compatibility claim.

## 7. Upstream documentation

- [Raspberry Pi OS documentation](https://www.raspberrypi.com/documentation/computers/os.html)
- [Raspberry Pi headless setup](https://www.raspberrypi.com/documentation/computers/getting-started.html)
- [Raspberry Pi Imager and OS customisation](https://www.raspberrypi.com/documentation/computers/imager.html)
- [Syncthing configuration locations](https://docs.syncthing.net/users/config.html)
- [Syncthing automatic startup and systemd](https://docs.syncthing.net/users/autostart.html)
- [Tailscale Linux installation](https://tailscale.com/docs/install/linux)
- [PiGallery2 installation and architecture support](https://bpatrik.github.io/pigallery2/setup/docker/)
- [Samba testparm reference](https://www.samba.org/samba/samba/docs/man/manpages/testparm.1.html)

These references describe upstream behavior. RBP-NAS must still test the exact package versions, service units, architectures, and resource use that it ships.


## Account identity portability foundation

The privileged storage and Samba helpers now read the optional root-owned `/etc/rbp-nas/identity.json` file. It contains exactly one field, `username`; the helpers resolve the account through the operating system account database and derive its real primary UID/GID. The file must be owned by root and must not be group- or world-writable. If it is absent, the existing manual deployment remains compatible with the `admin` default. A selected account that is missing or invalid fails closed.

NTFS, exFAT, and FAT mount ownership uses the resolved UID/GID. Managed Samba shares use the same selected username. `deploy/rbp-nas.service.in` is the parameterized systemd template for the installer; the current `deploy/rbp-nas.service` remains the manual deployment unit until the installer renders and installs the template. The installer must validate the selected account and its primary group, render `User=`, `Group=`, and application paths, and create the trusted identity file. It must not accept numeric IDs from API requests or silently create/substitute accounts.


## 8. Read-only preflight implementation

Run from a checkout with Python 3:

    python3 installer/preflight.py

For automation, use:

    python3 installer/preflight.py --json

The preflight does not invoke sudo and does not write files, install packages, stop services, mount drives, or edit configuration. It checks Raspberry Pi OS on Debian 13 (Trixie), 64-bit ARM, systemd, apt, total memory, root-filesystem free space, DNS/outbound HTTPS to the Debian package host, TCP port 5000, active Samba/Syncthing/Tailscale/PiGallery2 units, and mounted block devices. Existing services and data mounts are warnings and adoption candidates, not permission to change them. Unsupported OS/architecture, missing systemd/apt, inadequate resources, unavailable required network access, or an unrelated process occupying port 5000 block installation.

The initial resource gates are deliberately provisional: 512 MiB total RAM and 1 GiB free root-filesystem space. These are conservative preflight thresholds, not a published hardware compatibility guarantee; the release matrix must be validated on clean images before general support is claimed. Raspberry Pi model detection is informational until the supported model matrix is tested.


## 9. Installer identity preparation

The side-effect-free account and unit-rendering functions live in `installer/identity.py`:

- `resolve_service_identity(username="admin")` validates an existing non-root Linux account and resolves its actual primary group, UID, and GID. It never creates an account or substitutes another one.
- `render_systemd_unit(template, identity, app_dir="/opt/rbp-nas")` validates the install path and renders the reviewed `deploy/rbp-nas.service.in` placeholders. The application path is substituted in every unit path field.
- `render_identity_config(identity)` serializes only the validated username. Privileged helpers resolve numeric IDs from the host account database; numeric IDs are not persisted or accepted from HTTP.

These are pure preparation functions, not an installer: they do not write `/etc`, create directories, change ownership, install packages, reload systemd, or enable services. The host-mutating installer must call them only after a successful preflight and explicit owner confirmation, then apply the resulting files transactionally with backup and rollback.


## 10. Deployment bundle and build boundary

The CI workflow now builds the React frontend on GitHub Actions and packages a minimal deployment archive with the backend application, runtime Python requirements, reviewed privileged helpers, parameterized dashboard systemd unit, archive service/timer templates, installer tools, documentation, and prebuilt `frontend/dist`. The archive templates are rendered for the selected service identity, included in verified staging, and installed as a pair through a separate durable file transaction. Both are checked with `systemd-analyze verify`; the timer remains disabled and no systemd reload is performed. The authenticated administrator API now supports mapping read, preview, and confirmation. It stores schema-v1 mappings in a private service-owned `/var/lib/rbp-nas/archive.json`; preview checks the mounted role UUID/filesystem and effective service-account access without creating destination directories, and confirmation repeats preflight before an atomic write. The frontend mapping workflow and separately confirmed timer activation gate remain pending. The Raspberry Pi therefore does not need Node.js/npm or a memory-intensive Vite build during installation.

The package builder is `installer/package.py`. It requires the CI-built frontend, rejects missing required inputs and symbolic links, excludes Git metadata, virtual environments, Node modules, caches, and tests, and writes a manifest containing the product version and exact source commit. It also emits a SHA-256 checksum file. CI uploads the deployment archive as a short-lived workflow artifact for verification; this is not yet a versioned GitHub Release or a public installer download URL. The release pipeline must publish immutable versioned archives and their checksums before the one-command install entry point is announced.


## 11. Archive verification and staging boundary

installer/archive.py provides a non-privileged package verification and staging layer. It checks the detached SHA-256 file, manifest product/schema/version/commit, expected commit when supplied, normalized paths confined to rbp-nas/, duplicate paths, regular-file/directory-only members, and compressed/unpacked/member-count limits. Extraction uses exclusive file creation into a newly created staging directory; it does not use tarfile.extract() and does not modify host service configuration.

This is not yet the transactional host installer. The staging layer deliberately does not install packages, write /etc, alter ownership outside staging, create sudoers rules, enable services, or adopt existing services/drives. Those actions remain blocked until the separate transaction/rollback layer and its failure-path tests are implemented.


## 12. Durable rollback-capable file and directory transactions

`installer/transaction.py` provides a narrowly scoped transaction primitive for installer-owned regular files and newly created directories. Before each mutation, it persists a write-ahead action in a private journal. Existing files are backed up and fsynced with their original owner/group/mode and SHA-256 recorded; file replacement uses an atomic same-directory rename and fsyncs the parent. Directory creation requires an existing, validated parent and records intent before `mkdir`.

`recover_transaction()` validates the complete journal and every referenced backup before changing targets. It checks a strict transaction ID, symlink-free absolute transaction paths, private directory/journal/backup ownership and permissions, target allowlists, action schemas and metadata types, backup names, and checksums. Backup directories are created one level at a time only beneath an existing trusted parent. Current-schema file actions record both the prior backup checksum and intended replacement checksum; recovery accepts only the original or intended file content and refuses to overwrite post-interruption user edits. It restores actions in reverse order, removes files created by an interrupted transaction only when their content still matches the installer write, and removes newly created directories only with non-recursive `rmdir`. If a created directory now contains data, rollback fails closed and retains a retryable journal rather than deleting that content. Recovery is idempotent after success; committed transactions are not rolled back.

This remains a transaction building block, not the complete installer coordinator. It does not yet provide package-manager rollback, systemd/sudoers validation and activation, owner-confirmation UI/CLI, or post-install service verification. File-level operations do not eliminate all privileged filesystem race conditions; the eventual host installer must serialize transactions and use a tightly controlled execution environment. No host changes are made by importing or testing this module. Do not deploy it to a live Pi until the remaining coordinator and recovery paths are implemented and reviewed.


## 13. Candidate configuration validation

`installer/validators.py` provides read-only validation entry points for staged systemd service units and sudoers drop-ins. It requires regular files in the designated configuration directories, checks directory and file ownership/permissions, rejects oversized candidates, invokes fixed validator executables with argument arrays and bounded timeouts, and returns bounded diagnostics. Sudoers candidates may not include additional policy files. The validators do not reload systemd, run `systemctl enable`, alter sudoers, or activate a candidate.

The eventual coordinator must write candidates through the transaction layer, validate them before activation, and roll back if validation or subsequent activation fails. The systemd validator must be run only after referenced application paths exist in the candidate installation layout. The sudoers validator is syntax validation only; it does not prove that the policy grants only the intended helper operations. A reviewed generator and policy-specific tests are still required.


## 14. Restricted sudoers policy generation

`installer/sudoers.py` renders a deterministic drop-in for the selected existing non-root service account. It grants passwordless root execution only to the root-owned storage and Samba helper paths and only their documented operation names. It does not grant shell access, arbitrary systemctl, package-manager, or general root commands. The helpers remain responsible for validating every argument and rechecking host state; sudoers argument wildcards do not replace helper-side validation.

The generated drop-in must be written transactionally with root ownership and restrictive permissions, then passed to `validate_sudoers_candidate()` before any helper invocation is enabled. Policy generation, inactive candidate installation, separately confirmed publication, and mocked authorization checks are implemented. End-to-end authorization behavior against a real sudo installation remains unverified.


## 15. Initial installer coordinator and verified staging

`installer/install.py` now coordinates the read-only preflight, existing-account resolution, application-path validation, package checksum/manifest verification, and rendering of the service-unit, trusted identity, and restricted sudoers candidates. It emits an explicit plan listing every intended host path. The default account remains `admin`; another existing non-root account can be selected.

The coordinator requires the exact owner phrase `INSTALL RBP-NAS` before extracting the verified archive and writing candidate files into a new staging directory. This is staging consent only—not consent to install or activate services. Staging is isolated from live host paths and reports `host_modified: false`.

**Deliberate boundary:** the coordinator can now optionally hand verified staging to the separately confirmed static payload installer described in section 16. It now also supports a separate unprivileged Python runtime phase and transactionally installs a systemd unit plus a private, inactive sudoers candidate after read-only validation. It still does not install OS packages, configure an administrator password, activate sudoers, reload systemd, enable/start the service, or perform post-install health checks. Do not interpret successful staging, payload, runtime, or candidate validation as a runnable NAS.

Usage (from a source checkout with a built frontend archive):

    python3 installer/install.py --archive ./rbp-nas.tar.gz --username admin
    python3 installer/install.py --archive ./rbp-nas.tar.gz --username admin --stage-dir /var/tmp/rbp-nas-staging/review --confirm 'INSTALL RBP-NAS'

The first command prints a read-only plan. The second creates only the isolated staging tree and candidate files.


## 16. Transactional static core payload phase

`installer/payload.py` adds a deliberately limited host-mutation phase after verified archive staging:

- Requires a validated existing non-root service identity and the exact separate owner phrase `INSTALL RBP-NAS CORE FILES`.
- Re-checks the staged package manifest and tree, rejects symlinks/special files, requires the core backend/frontend/helper inputs, and compiles both privileged Python helpers before mutation.
- Refuses an existing application destination, existing helper destinations, or existing identity/installer-manifest files. It never merges into or overwrites an existing application or helper installation.
- Creates a new application tree, installs source/assets as root-readable non-writable files, installs only the two fixed helpers as mode 0755, and writes the username-only trusted identity config plus a root-private ownership manifest.
- Uses the durable transaction journal for every directory/file operation. A failed operation triggers reverse-order rollback; the transaction journal and backups remain available for recovery.
- Records exact installed paths, modes, hashes, package version/commit, and selected service username.

Example (the static payload step is intentionally separate from staging):

    sudo python3 installer/install.py --archive ./rbp-nas.tar.gz \
      --username admin --stage-dir /var/tmp/rbp-nas-staging/release \
      --confirm 'INSTALL RBP-NAS' --install-core \
      --install-core-confirm 'INSTALL RBP-NAS CORE FILES'

This step is **not a runnable NAS installation**. It does not install Python runtime dependencies or create a virtual environment; it does not write the systemd unit or sudoers policy; it does not run systemd/visudo validation; it does not reload systemd, grant helper permissions, enable/start services, or run post-install health checks. The application directory and helper/config files are installed transactionally, but the dashboard remains inactive. Existing destination collisions stop the operation before the transaction begins. This section describes only the static payload sub-phase; runtime provisioning and inactive configuration validation are specified in sections 17 and 18. The current implementation also does not claim race-free protection against a hostile process concurrently changing filesystem paths; installation must run in a controlled root environment with serialized installer execution.


## 17. Python runtime provisioning

`installer/runtime.py` creates the backend virtual environment without running pip as root:

- Uses fixed `/usr/sbin/runuser` and `/usr/bin/python3` paths and argument arrays; all commands have a bounded 15-minute timeout.
- Validates the requirements file as bounded UTF-8 package specifiers only. Requirements options, nested includes, and direct URLs are rejected.
- Creates a private temporary virtual environment under the installed backend directory, transfers ownership of only that newly-created staging directory to the selected existing service account, and runs venv/pip as that account.
- Installs the repository's backend requirements, runs `pip check`, verifies the interpreter version, and atomically renames the completed environment to `backend/.venv`.
- Refuses to overwrite an existing virtual environment, environment file, runtime manifest, or persistent state directory.
- Generates a persistent random Flask secret in `/etc/rbp-nas/rbp-nas.env`, sets the registration registry to `/var/lib/rbp-nas/registrations.json`, and creates that state directory owned by the selected service account. The environment file is root-owned, group-readable by the selected primary group, and mode 0640; the runtime manifest is mode 0600.
- Keeps the administrator password unset. The runtime exports `NAS_AUTH_FILE=/var/lib/rbp-nas/auth.json`; the first-run browser setup stores a salted PBKDF2-HMAC-SHA256 hash there with mode 0600, owned by the selected service account. The plaintext password is never written to disk or logged.

The runtime phase installs Python packages from the configured package index but does not install Debian packages such as `python3-venv`, `sudo`, `rsync`, Samba, or filesystem drivers. The host must already provide `python3-venv`, `runuser`, Python 3, and network access to the configured Python package index. Package versions are constrained by the current requirements ranges, not fully lockfile-pinned. A failed pip or manifest operation cleans only the temporary runtime created by that invocation; a process crash can leave a clearly named staging directory for manual review.

## 18. Final configuration candidates (validated, inactive)

`installer/configuration.py` transactionally installs and validates the rendered dashboard service unit and restricted sudoers policy. The installer separately installs the archive service/timer pair through its own durable transaction; both units are validated but neither is activated:

- Requires the separate exact confirmation phrase `INSTALL RBP-NAS CONFIGURATION`.
- Refuses existing `/etc/systemd/system/rbp-nas.service` or existing candidate policy paths rather than overwriting them.
- Writes the rendered service unit to `/etc/systemd/system/rbp-nas.service` (0644) and validates it with the fixed `systemd-analyze verify` command after the application and virtual environment exist.
- Writes the sudoers policy to the private candidate directory `/var/lib/rbp-nas-installer-candidates/sudoers/rbp-nas` (0440), outside `/etc/sudoers.d`, and validates it with fixed `visudo -cf`.
- Separately writes `rbp-nas-archive.service` and `rbp-nas-archive.timer` as a pair under `/etc/systemd/system` through a write-ahead file transaction. Both candidates are checked with `systemd-analyze verify`; a partial pair or modified existing unit is refused. The exact confirmation phrase is `INSTALL RBP-NAS ARCHIVE UNITS`.
- This archive-unit transaction does not call `systemctl daemon-reload`, `enable`, or `start`. The timer is not enabled by the normal dashboard activation phase. The archive mapping API and read-only access preflight exist, but the frontend workflow and activation gate are not implemented, so the scheduler must remain disabled.
- Uses one durable transaction for both candidate files and the private candidate directories. If either validator fails, the unit, policy candidate, and newly-created empty candidate directories are rolled back.
- Does not place the policy in the live sudoers include directory. This is deliberate: a file placed in `/etc/sudoers.d` may become effective immediately, without a separate activation command.
- Does not run `systemctl daemon-reload`, copy the sudoers candidate into `/etc/sudoers.d`, run `systemctl enable`, or start/restart the service.

A validated unit and private sudoers candidate remain inactive until the separately confirmed activation phase documented in section 21. That phase publishes the policy and bind setting transactionally, verifies expected helper grants, reloads systemd, starts the service, checks active state and local health, and attempts rollback on failure. No live Pi installation has been performed or authorized by these implementation tests.


## 19. First-run administrator setup

The browser obtains a CSRF token from `GET /api/session`. When no administrator credential exists, the response includes `setupRequired: true` and the UI presents a one-time password creation form.

- The owner must enter and confirm a password at least 12 characters long (maximum 256 UTF-8 bytes).
- `POST /api/setup` requires the session CSRF token, rejects mismatched or weak passwords, and refuses setup if a credential already exists.
- Password hashing uses PBKDF2-HMAC-SHA256 with a fresh 16-byte random salt and 600,000 iterations. Only the algorithm metadata, salt, and digest are stored.
- Credential creation uses exclusive file creation (no overwrite), mode 0600, a service-owned state directory, file fsync, and directory fsync. Concurrent setup requests cannot replace the first credential.
- Successful setup rotates the session and signs the owner in. Later requests use the stored hash. Existing deployments with a legacy `NAS_ADMIN_PASSWORD` environment value remain compatible, but new installations do not generate or set a default password.
- If the credential file is malformed or has unsafe ownership/permissions, login and setup fail closed; an operator recovery procedure is still required.

## 20. Debian core prerequisites

`installer/packages.py` checks and can explicitly install only these base packages:

- `python3`
- `python3-venv`
- `sudo`
- `util-linux` (including `runuser`, `nsenter`, `findmnt`, and block-device tools)
- `systemd` (including `systemd-analyze`)
- `rsync` (required by the non-destructive media archive worker)

Run the checker from the repository root:

```sh
python3 installer/packages.py
```

If packages are missing, review the exact list, then explicitly authorize installation:

```sh
sudo python3 installer/packages.py --install --confirm 'INSTALL RBP-NAS OS PREREQUISITES'
```

The command installs only missing packages using `apt-get install --no-upgrade --no-remove --no-install-recommends`. It never runs `apt-get upgrade`, removes packages, installs optional integrations, or edits Samba/Syncthing/Tailscale/PiGallery2 configuration. It does not automatically refresh apt indexes; if package metadata is stale, it stops and the owner can separately decide whether to run `sudo apt-get update`. Read-only preflight checks package state and blocks the installation plan while any prerequisite is missing.


## 21. Explicit service activation

Service activation is a separate, root-only phase gated by the exact confirmation phrase `ACTIVATE RBP-NAS SERVICES`. The CLI requires the verified archive staging, core payload, runtime, and inactive configuration phases in the same invocation before it accepts `--activate`.

- Re-checks the installed systemd unit and private sudoers candidate, verifies file type/owner/mode, validates the unit and policy again, and requires the candidate text to exactly match the fixed helper-only policy rendered for the selected account.
- Refuses an existing `/etc/sudoers.d/rbp-nas` rather than overwriting it. Publishes the policy and updates only `NAS_HOST` in the root-controlled runtime environment using one durable transaction. Existing secrets and unrelated environment entries are preserved.
- Validates the live sudoers file with `visudo -cf`, then checks the nine documented helper command forms using `sudo -l -U`; this verifies the expected grants but does not audit unrelated sudo rules that may already exist for the account.
- Runs `systemctl daemon-reload`, `systemctl enable --now rbp-nas.service`, verifies `is-active`, and checks the local `/api/health` endpoint with a bounded timeout.
- On failure, attempts `systemctl disable --now` and daemon reload before rolling back the environment and newly published sudoers policy. If service cleanup fails, the transaction is deliberately left unrolled-back with its journal for operator recovery; it does not falsely report a clean rollback.
- The service remains loopback-only by default (`127.0.0.1`). An owner may explicitly select a specific private LAN or Tailscale interface IP with `--listen-address`; wildcard and public addresses are rejected. Health verification targets the selected bind address. This is plain HTTP and is intended only for a trusted LAN; do not expose it to the public internet.
- The already installed systemd unit is retained as an inactive installation artifact if activation fails. This allows a corrected activation attempt without deleting installer-owned files. The service is stopped/disabled and the sudoers/environment transaction is rolled back when cleanup succeeds.

Example final phase flags (only after reviewing the installation plan and choosing the intended LAN address):

```sh
sudo python3 installer/install.py --archive ./rbp-nas.tar.gz --confirm 'INSTALL RBP-NAS' --install-core --install-core-confirm 'INSTALL RBP-NAS CORE FILES' --provision-runtime --runtime-confirm 'PROVISION RBP-NAS PYTHON RUNTIME' --install-config --config-confirm 'INSTALL RBP-NAS CONFIGURATION' --archive-units-confirm 'INSTALL RBP-NAS ARCHIVE UNITS' --activate --activation-confirm 'ACTIVATE RBP-NAS SERVICES' --listen-address 192.168.1.20
```

The command above is documentation only; no live host activation has been run by CI. The private LAN or Tailscale address must actually be assigned to the target host. The default `--listen-address 127.0.0.1` intentionally keeps the service inaccessible from other machines until the owner explicitly opts in.


## 22. Same-release reruns and operator recovery

The installer now supports safe no-op reruns for the exact same verified release. This is deliberately not an upgrade mechanism.

- **Staging:** if the private staging directory already exists, the installer extracts the supplied archive into a separate temporary verification directory and compares every staged path, file byte, mode, and rendered candidate against the current plan. A match returns `staging-already-current`; a mismatch or partial staging tree is refused and left untouched.
- **Core payload:** an existing installation is considered current only when its install manifest, selected service identity, expected directory modes, every installer-owned file hash/mode, and helper files match the exact requested release. A match returns `core-files-already-current`. Missing, changed, or mixed files fail closed. Extra user-created files are not deleted.
- **Runtime:** a matching runtime manifest, account UID/GID, requirements hash/list, private state directory, environment paths, persistent secret format, Python interpreter, and `pip check` are verified. A match returns `runtime-already-current` without rotating secrets or touching registration/auth state. A different dependency set or partial runtime is refused.
- **Configuration:** both inactive candidates must exist, match the exact rendered bytes and modes, and pass validators again. A match returns `configuration-already-current`; partial or modified candidates are refused.
- **Activation:** an existing policy is accepted only if its owner, mode, exact bytes, environment bind setting, sudo grants, systemd enabled/active state, and health endpoint all verify. A healthy match returns `service-already-active-and-healthy` without reloading or restarting anything. Existing but unhealthy activation state is not automatically repaired.
- A different package commit/version is **not** an upgrade. Existing installed files, secrets, user data, and upstream service configuration are never overwritten by these rerun checks.

### Recovery CLI

List transaction history without changing host state:

```sh
sudo python3 installer/recovery.py --list
```

The inventory shows transaction IDs, state, purpose, and affected target paths. To roll back one supported interrupted transaction, review that inventory and type the exact transaction-specific phrase:

```sh
sudo python3 installer/recovery.py --rollback TRANSACTION_ID --confirm 'ROLL BACK RBP-NAS TRANSACTION TRANSACTION_ID'
```

Replace both occurrences of `TRANSACTION_ID` with the selected 32-character ID. Recovery is root-only and accepts only current-schema journals whose durable target allowlist is within the fixed RBP-NAS installer paths. It prevalidates the journal and all backups before restoring any file, restores in reverse order, and removes only empty installer-created directories.

Recovery is phase-aware:
- A service-activation transaction must successfully run `systemctl disable --now rbp-nas.service` and `systemctl daemon-reload` before its files are rolled back. If service cleanup fails, no transaction files are restored and the journal remains retryable.
- A runtime-provision transaction removes only the recorded default `/opt/rbp-nas/backend/.venv`, after checking its ownership, directory type, symlink-free parents, root and nested mount status; it then rolls back the environment and state-directory journal actions. Other paths are not recursively deleted.
- Core-payload and inactive-configuration transactions use journaled file restoration and non-recursive removal of empty created directories.
- Committed and already rolled-back transactions cannot be rolled back. Schema-2 legacy journals are listed but automatic recovery is disabled because they do not persist the target allowlist. Preserve these journals and seek manual review rather than guessing paths.
- Transaction history and backups are retained; recovery does not delete the journal directory.

All recovery commands and filesystem/service effects are mocked in CI. No Raspberry Pi recovery has been performed.
