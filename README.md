# Tymora

**Work → Earn → Enjoy**

Tymora is a personal time-intelligence and productivity reward system. Users earn entertainment credits by completing productive focus sessions, store those credits in a server-authoritative ledger wallet, and spend them via timed entertainment sessions.

---

## Current Development Status

**Stage:** Architecture Decisions Finalized in Documentation (Awaiting Final Approval to Begin v0.1 Implementation)

- Repository structure, ADRs (`docs/adr/`), and updated architecture/API/database/development docs are complete.
- **Not yet implemented:** Reward engine, wallet ledger, database models/migrations, and dashboard UI are deferred until final sign-off.

---

## Approved Technology Stack

- **Backend:** Python **3.12** baseline, FastAPI, **synchronous SQLAlchemy 2.x**, Alembic, SQLite (`WAL` mode, foreign keys enabled, busy timeout), REST API (`/api/v1`)
- **Frontend:** Vite, React, TypeScript, Tailwind CSS (with Vite development API proxy)
- **Security:** `127.0.0.1` loopback binding, Host/Origin validation, restricted CORS, CSRF protection without embedded frontend secrets
- **Deployment Context:** Independent service within **Lovshik Hub** (initially on the owner's laptop; host-independent so Lovshik Hub can relocate to a dedicated mini PC or server later)

---

## Repository Structure

```text
tymora/
├── backend/
│   ├── app/
│   │   ├── api/
│   │   │   └── v1/
│   │   ├── core/
│   │   ├── database/
│   │   ├── models/
│   │   ├── schemas/
│   │   ├── repositories/
│   │   ├── services/
│   │   └── main.py
│   ├── migrations/
│   ├── tests/
│   └── requirements.txt
├── dashboard/
├── docs/
│   ├── adr/
│   ├── ARCHITECTURE.md
│   ├── API_SPEC.md
│   ├── DATABASE.md
│   └── DEVELOPMENT.md
├── .env.example
├── .gitignore
└── README.md
```

---

## Documentation

- [Architecture Specification](docs/ARCHITECTURE.md) — System layers, Lovshik Hub server independence, security boundaries, and remaining open edge details
- [Architecture Decision Records](docs/adr/README.md) — Individual ADRs capturing approved v0.1 decisions
- [API Specification](docs/API_SPEC.md) — `/api/v1` endpoints for focus sessions, recovery review, timed entertainment sessions, read-only wallet, and policy config
- [Database Design](docs/DATABASE.md) — Synchronous SQLAlchemy 2.x + SQLite WAL schema (`focus_session_segments`, `entertainment_sessions`, `credit_lots`, `wallet_allocations`, `idempotency_records`)
- [Development Guide](docs/DEVELOPMENT.md) — Python 3.12 setup, Vite/React proxy workflow, testing, migrations, and Git conventions

---

## Roadmap

### Tymora v0.1 (Approved Initial Scope)
- Single non-terminal manual focus session (`start`, `pause`, `resume`, `complete`, `cancel`), `focus_session_segments` tracking, and recovery review for interrupted sessions
- Exact-second reward calculation above `60s` cumulative active threshold (`1:2` work-to-entertainment ratio, `10,800s` max wallet cap with excess forfeited)
- Ledger-backed wallet (`48h` credit expiry, earliest-expiring-first lot allocation, read-only `GET` endpoints, `409` on insufficient balance or idempotency payload mismatch)
- Manually controlled **timed entertainment sessions** (`start` / `stop`)
- Reward policy configuration & basic Vite + React + TypeScript + Tailwind dashboard

### Future Scope (Post-v0.1 — Do Not Implement Yet)
- Windows activity monitoring & application blocking agent (Python)
- Chrome/Edge activity tracking & website blocking extension (TypeScript, Manifest V3)
- Android companion app (Kotlin)
- Offline synchronization, automatic activity classification, and advanced analytics
