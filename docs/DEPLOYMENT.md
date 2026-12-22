# Production deployment

This document describes the runtime layout. It does not install anything on the Raspberry Pi.

## Runtime

- Waitress runs Flask as an unprivileged Linux user.
- Flask serves the compiled React app and the API from the same origin.
- The frontend must be built before the service starts.
- The default listen address is 127.0.0.1. Use 0.0.0.0 only for trusted-LAN access.
- No Docker, reverse proxy, root process, or storage permissions are required for the current read-only/metadata-only phase.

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

This runtime phase adds no mount, unmount, format, partition, filesystem repair, fstab, or Samba actions. The app only performs read-only discovery and metadata registration. Storage mutation remains blocked until the dedicated privileged helper and its tests are designed.
