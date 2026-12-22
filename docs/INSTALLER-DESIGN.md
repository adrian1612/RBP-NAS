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

The CI workflow now builds the React frontend on GitHub Actions and packages a minimal deployment archive with the backend application, runtime Python requirements, reviewed privileged helpers, parameterized systemd unit, installer tools, documentation, and prebuilt `frontend/dist`. The Raspberry Pi therefore does not need Node.js/npm or a memory-intensive Vite build during installation.

The package builder is `installer/package.py`. It requires the CI-built frontend, rejects missing required inputs and symbolic links, excludes Git metadata, virtual environments, Node modules, caches, and tests, and writes a manifest containing the product version and exact source commit. It also emits a SHA-256 checksum file. CI uploads the deployment archive as a short-lived workflow artifact for verification; this is not yet a versioned GitHub Release or a public installer download URL. The release pipeline must publish immutable versioned archives and their checksums before the one-command install entry point is announced.


## 11. Archive verification and staging boundary

installer/archive.py provides a non-privileged package verification and staging layer. It checks the detached SHA-256 file, manifest product/schema/version/commit, expected commit when supplied, normalized paths confined to rbp-nas/, duplicate paths, regular-file/directory-only members, and compressed/unpacked/member-count limits. Extraction uses exclusive file creation into a newly created staging directory; it does not use tarfile.extract() and does not modify host service configuration.

This is not yet the transactional host installer. The staging layer deliberately does not install packages, write /etc, alter ownership outside staging, create sudoers rules, enable services, or adopt existing services/drives. Those actions remain blocked until the separate transaction/rollback layer and its failure-path tests are implemented.


## 12. Durable rollback-capable file and directory transactions

`installer/transaction.py` provides a narrowly scoped transaction primitive for installer-owned regular files and newly created directories. Before each mutation, it persists a write-ahead action in a private journal. Existing files are backed up and fsynced with their original owner/group/mode and SHA-256 recorded; file replacement uses an atomic same-directory rename and fsyncs the parent. Directory creation requires an existing, validated parent and records intent before `mkdir`.

`recover_transaction()` validates the complete journal and every referenced backup before changing targets. It checks a strict transaction ID, symlink-free absolute transaction paths, private directory/journal/backup ownership and permissions, target allowlists, action schemas and metadata types, backup names, and checksums. Backup directories are created one level at a time only beneath an existing trusted parent. It restores actions in reverse order, removes files created by an interrupted transaction, and removes newly created directories only with non-recursive `rmdir`. If a created directory now contains data, rollback fails closed and retains a retryable journal rather than deleting that content. Recovery is idempotent after success; committed transactions are not rolled back.

This remains a transaction building block, not the complete installer coordinator. It does not yet provide package-manager rollback, systemd/sudoers validation and activation, owner-confirmation UI/CLI, or post-install service verification. File-level operations do not eliminate all privileged filesystem race conditions; the eventual host installer must serialize transactions and use a tightly controlled execution environment. No host changes are made by importing or testing this module. Do not deploy it to a live Pi until the remaining coordinator and recovery paths are implemented and reviewed.


## 13. Candidate configuration validation

`installer/validators.py` provides read-only validation entry points for staged systemd service units and sudoers drop-ins. It requires regular files in the designated configuration directories, checks directory and file ownership/permissions, rejects oversized candidates, invokes fixed validator executables with argument arrays and bounded timeouts, and returns bounded diagnostics. Sudoers candidates may not include additional policy files. The validators do not reload systemd, run `systemctl enable`, alter sudoers, or activate a candidate.

The eventual coordinator must write candidates through the transaction layer, validate them before activation, and roll back if validation or subsequent activation fails. The systemd validator must be run only after referenced application paths exist in the candidate installation layout. The sudoers validator is syntax validation only; it does not prove that the policy grants only the intended helper operations. A reviewed generator and policy-specific tests are still required.


## 14. Restricted sudoers policy generation

`installer/sudoers.py` renders a deterministic drop-in for the selected existing non-root service account. It grants passwordless root execution only to the root-owned storage and Samba helper paths and only their documented operation names. It does not grant shell access, arbitrary systemctl, package-manager, or general root commands. The helpers remain responsible for validating every argument and rechecking host state; sudoers argument wildcards do not replace helper-side validation.

The generated drop-in must be written transactionally with root ownership and restrictive permissions, then passed to `validate_sudoers_candidate()` before any helper invocation is enabled. Policy generation and syntax validation are implemented; installation, activation, and end-to-end authorization tests against a real sudo installation are not yet implemented.


## 15. Initial installer coordinator — verified staging only

`installer/install.py` now coordinates the read-only preflight, existing-account resolution, application-path validation, package checksum/manifest verification, and rendering of the service-unit, trusted identity, and restricted sudoers candidates. It emits an explicit plan listing every intended host path. The default account remains `admin`; another existing non-root account can be selected.

The coordinator requires the exact owner phrase `INSTALL RBP-NAS` before extracting the verified archive and writing candidate files into a new staging directory. This is staging consent only—not consent to install or activate services. Staging is isolated from live host paths and reports `host_modified: false`.

**Deliberate boundary:** the coordinator does not yet copy application files into `/opt`, create `/etc` directories, start a file transaction, run live-path systemd/visudo validators, install packages, reload systemd, activate sudoers, enable/start the service, or perform health checks. Candidate validators currently enforce live configuration-directory ownership/path requirements, so they must be integrated only after a separately reviewed transaction creates candidates at their final paths. Do not interpret a successful staging run as an installed system. Package installation and all service activation remain disabled pending failure-injection/recovery tests and explicit owner approval.

Usage (from a source checkout with a built frontend archive):

    python3 installer/install.py --archive ./rbp-nas.tar.gz --username admin
    python3 installer/install.py --archive ./rbp-nas.tar.gz --username admin --stage-dir /var/tmp/rbp-nas-staging/review --confirm 'INSTALL RBP-NAS'

The first command prints a read-only plan. The second creates only the isolated staging tree and candidate files.


## 13. Transactional static core payload phase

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

This step is **not a runnable NAS installation**. It does not install Python runtime dependencies or create a virtual environment; it does not write the systemd unit or sudoers policy; it does not run systemd/visudo validation; it does not reload systemd, grant helper permissions, enable/start services, or run post-install health checks. The application directory and helper/config files are installed transactionally, but the dashboard remains inactive. Existing destination collisions stop the operation before the transaction begins. The current implementation also does not claim race-free protection against a hostile process concurrently changing filesystem paths; installation must run in a controlled root environment with serialized installer execution.
