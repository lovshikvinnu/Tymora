# Tymora

**Work → Earn → Enjoy**

Tymora is a personal time-intelligence and productivity reward system. Users earn entertainment credits by completing productive focus sessions, store those credits in a server-authoritative wallet, and spend them on entertainment activities.

---

## Current Development Status

**Stage:** Project Initialization & Architecture Setup (Complete — Awaiting Architecture Review)

- Repository structure, baseline configuration templates, and architecture specifications are complete.
- **Not yet implemented:** Reward engine, wallet/ledger logic, database models/migrations, and dashboard UI are intentionally deferred until the architecture team reviews and approves the specifications and pending decisions.

---

## Approved Technology Stack

- **Backend:** Python, FastAPI, SQLAlchemy 2.x, Alembic, SQLite (initially), REST API (`/api/v1`)
- **Frontend:** React, TypeScript, Tailwind CSS
- **Deployment Context:** Independent service within **Lovshik Hub** on the owner's laptop, bound strictly to `127.0.0.1:8000` (not publicly exposed)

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

- [Architecture Specification](docs/ARCHITECTURE.md) — System layers, Lovshik Hub isolation, security boundaries, and pending decisions
- [API Specification](docs/API_SPEC.md) — Proposed `/api/v1` endpoints, schemas, validation, idempotency, and error format
- [Database Design](docs/DATABASE.md) — Proposed SQLite/SQLAlchemy schema, wallet ledger, credit lots, and expiry rules
- [Development Guide](docs/DEVELOPMENT.md) — Local environment setup, backend execution, testing, migrations, and Git workflow

---

## Quick Setup (Initialization Stage)

1. Copy `.env.example` to `.env`.
2. Create a Python virtual environment and install `backend/requirements.txt`:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
```

3. Run the minimal API skeleton:

```powershell
cd backend
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

See [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) for full details.

---

## Roadmap

### Tymora v0.1 (Approved Initial Scope)
- Manual focus sessions (`start`, `pause`, `resume`, `complete`, `cancel`), explicitly tagged as self-reported
- Reward calculation (`1 min work = 2 min entertainment`, `60s` minimum earning interval, integer seconds)
- Entertainment wallet (`180 min` max balance, `48h` credit expiry, earliest-expiring-first spending, ledger-derived balance)
- Transaction history & reward policy configuration
- Basic React + TypeScript + Tailwind dashboard

### Future Scope (Post-v0.1 — Do Not Implement Yet)
- Windows activity monitoring & application blocking agent (Python)
- Chrome/Edge activity tracking & website blocking extension (TypeScript, Manifest V3)
- Android companion app (Kotlin)
- Cross-device synchronization, automatic activity classification, and advanced analytics
