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
- Session cookies are HttpOnly and SameSite=Strict. CSRF tokens are required for login, logout, and registration.
- `NAS_COOKIE_SECURE=1` enables Secure cookies and should be used when serving the app over HTTPS. Leave it unset for a trusted local HTTP-only LAN during development; do not expose this app to the public internet.
- The backend binds to loopback in the development command above. A production deployment should put the frontend and backend behind a trusted LAN-only reverse proxy or same-origin server, use HTTPS where practical, and run Flask behind a production WSGI server (not Flask's debug server).

## Tests
```sh
cd backend && pytest -q
cd frontend && npm test -- --run && npm run build
```

See [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md). The app currently discovers drives and stores registration metadata only. It does not mount, format, partition, edit fstab, or change Samba.
