# RBP-NAS

Lightweight browser-based USB storage manager for Raspberry Pi.

## Stack
- Backend: Python 3 + Flask
- Frontend: React + TypeScript + Vite + Tailwind CSS
- Icons: Font Awesome Free
- Tests: pytest; Vitest + React Testing Library
- CI: GitHub Actions

## Local development
Backend: `cd backend && python -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt && flask --app run run --debug`

Frontend: `cd frontend && npm install && npm run dev`

The Vite server proxies `/api` to Flask on port 5000.

Tests: `cd backend && pytest`; then `cd frontend && npm test` and `npm run build`.

See [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md). The initial foundation only reads drive inventory with lsblk; it does not change disks or system configuration.
