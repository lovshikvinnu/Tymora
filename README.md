# Tymora

**Work → Earn → Enjoy**

Tymora is a personal time-intelligence and productivity reward system. Users earn entertainment credits by completing productive focus sessions, store those credits in a server-authoritative ledger wallet, and spend them through manually controlled timed entertainment sessions.

---

## Current Status

**Phase:** Tymora `v0.1` Architecture & Documentation Setup Complete (Awaiting Architecture Approval to Begin Implementation)

- Approved architecture decisions are locked in [docs/decisions/ADR/](docs/decisions/ADR/README.md).
- Active implementation status and current engineer handoff:
  - [Implementation Status](docs/implementation/IMPLEMENTATION_STATUS.md)
  - [Current Handoff](docs/handoffs/CURRENT_HANDOFF.md)
  - [Pending Architecture Decisions](docs/decisions/PENDING_DECISIONS.md)

---

## Approved Stack (`v0.1`)

- **Backend:** Python **3.12** baseline, FastAPI, synchronous SQLAlchemy 2.x, Alembic, SQLite (`WAL`, `foreign_keys=ON`, `busy_timeout`), REST `/api/v1`
- **Frontend:** Vite, React, TypeScript, Tailwind CSS (with Vite dev API proxy)
- **Deployment & Security:** Independent **Lovshik Hub** service bound strictly to `127.0.0.1:8000` with `Host`/`Origin` validation, restricted CORS, and secret-free CSRF protection

---

## Documentation Index

Start at **[docs/README.md](docs/README.md)** for the 5-minute onboarding guide, or jump directly to a section:

| Category | Key Documents |
| --- | --- |
| **Architecture** | [System Overview](docs/architecture/SYSTEM_OVERVIEW.md) · [Core Architecture](docs/architecture/ARCHITECTURE.md) · [Components](docs/architecture/COMPONENTS.md) · [Data Flow](docs/architecture/DATA_FLOW.md) · [Security](docs/architecture/SECURITY.md) |
| **Planning** | [Product Vision](docs/planning/PRODUCT_VISION.md) · [Roadmap](docs/planning/ROADMAP.md) · [Feature Backlog](docs/planning/FEATURE_BACKLOG.md) · [Release Plan](docs/planning/RELEASE_PLAN.md) · [Requirements](docs/planning/REQUIREMENTS.md) |
| **API & Database** | [API Specification](docs/api/API_SPEC.md) · [Database Design](docs/database/DATABASE.md) |
| **Decisions** | [ADR Index](docs/decisions/ADR/README.md) · [Pending Decisions](docs/decisions/PENDING_DECISIONS.md) |
| **Engineering** | [Development Setup](docs/engineering/DEVELOPMENT_SETUP.md) · [Coding Standards](docs/engineering/CODING_STANDARDS.md) · [Testing Strategy](docs/engineering/TESTING_STRATEGY.md) · [Deployment](docs/engineering/DEPLOYMENT.md) · [Troubleshooting](docs/engineering/TROUBLESHOOTING.md) |
| **Tracking & Testing** | [Implementation Status](docs/implementation/IMPLEMENTATION_STATUS.md) · [Feature Log](docs/implementation/FEATURE_LOG.md) · [Changelog](docs/implementation/CHANGELOG.md) · [Test Plan](docs/testing/TEST_PLAN.md) · [Test Results](docs/testing/TEST_RESULTS.md) · [Known Issues](docs/testing/KNOWN_ISSUES.md) |
| **Handoffs** | [Current Handoff](docs/handoffs/CURRENT_HANDOFF.md) |

---

## Quick Setup (Initialization Stage)

See [docs/engineering/DEVELOPMENT_SETUP.md](docs/engineering/DEVELOPMENT_SETUP.md) for full instructions:

```powershell
Copy-Item .env.example .env
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
cd backend
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```
