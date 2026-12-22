# RBP-NAS

Lightweight browser-based USB storage manager for Raspberry Pi.

## Stack
- Backend: Python 3 + Flask + Waitress
- Frontend: React + TypeScript + Vite + Tailwind CSS
- Icons: Font Awesome Free
- Tests: pytest; Vitest + React Testing Library
- CI: GitHub Actions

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

## Security configuration
- Set `NAS_ADMIN_PASSWORD` to a long, unique password before starting the backend. If it is missing, login is disabled.
- Set `NAS_SECRET_KEY` to a persistent random secret (at least 32 random bytes, represented as hex). Keep it private and do not commit it.
- Session cookies are HttpOnly and SameSite=Strict. CSRF tokens are required for login, logout, registration, mount/unmount, and enabling/disabling shares.
- `NAS_COOKIE_SECURE=1` enables Secure cookies and should be used when serving the app over HTTPS. Leave it unset for a trusted local HTTP-only LAN during development; do not expose this app to the public internet.
- The production runtime serves the built frontend and API from one origin using Waitress. It binds to loopback by default; configure a trusted-LAN address only when needed. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) before deployment.

## Tests
```sh
cd backend && pytest -q
cd frontend && npm test -- --run && npm run build
```

See [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md). The app includes confirmation-protected mount/unmount and per-drive Samba share controls backed by separate restricted root-owned helpers. Installing the web application does not automatically install either helper or configure sudoers; follow the staged instructions in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) and verify the installed helper versions before enabling privileged actions. Samba changes are limited to a marked managed block; existing shares are preserved. The app does not format, partition, repair filesystems, or edit fstab.
