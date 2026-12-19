# Tymora Deployment Guide

> **Current Stage:** Initialization & Documentation Only — No production v0.1 artifacts deployed yet.

---

## 1. Lovshik Hub Local Deployment (v0.1 Target)

Tymora deploys as an independent service inside **Lovshik Hub** on the owner's laptop:

- **Backend Process:** `uvicorn app.main:app --host 127.0.0.1 --port 8000`
- **Database:** Local SQLite file under `backend/data/tymora.db` (plus `-wal` and `-shm` sidecar files in WAL mode), managed via Alembic migrations.
- **Dashboard:** Static Vite production build (`dashboard/dist/`) or local Vite dev server (`127.0.0.1:5173`) proxying `/api` to `127.0.0.1:8000`.
- **Network Rule:** Never bind `0.0.0.0` or expose port `8000` publicly.

---

## 2. Database Backup & Migration Hygiene

- Before running `alembic upgrade head` against an existing database, back up `tymora.db` safely (e.g., SQLite `.backup` command while WAL is active rather than copying only `tymora.db` without `-wal`).
- Always keep `.env` outside version control with restrictive local file permissions.

---

## 3. Future Migration to Dedicated Mini PC / Server

Because Tymora's backend is host-independent ([ADR-001](../decisions/ADR/ADR-001-modular-monolith-and-server-independence.md)):
- Moving Lovshik Hub to an always-on mini PC or Linux/Windows server requires relocating the service process, `.env`, and SQLite DB (or upgrading `TYMORA_DATABASE_URL` to PostgreSQL), plus adding an authenticated encrypted tunnel for remote clients in a future milestone.
- No core domain or API redesign is required.
