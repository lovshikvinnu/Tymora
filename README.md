# Tymora

**Work → Earn → Enjoy**

Tymora is a personal time-intelligence and productivity reward system. Users earn entertainment credits by completing productive focus sessions, store those credits in a server-authoritative ledger wallet, and spend them through backend-authorized entertainment leases with explicit extensions and debt repayment under Milestone 3's accepted architecture (`ADR-011`–`ADR-013`).

---

## Current Status

**Phase:** Tymora `v0.1` — **Milestones 1–2 (`PR #9`), Milestone 3 Stage 0 (`PR #11`), Stage 3.1 (`PR #12`), Stage 3.2 `T1`–`T6` (`PRs #14`–`#19` @ `be07da5`), Stage 3.3 Architecture Baseline (`PR #20` @ `11798bc`), and Stage 3.3 PR A–H (`PRs #21`–`#28`, merge `948e5dd`) Merged**; Stage 3.3 **PR H (#28, T8 — Integration & Release Gate)** merged (`502` local backend tests; **no GitHub Actions CI configured**); **Stage 3.4 architecture is accepted (ADR-019) but implementation is separately gated; Stage 3.5 remains gated**

- Approved architecture decisions: [docs/adr/README.md](docs/adr/README.md) (`ADR-001`–`ADR-004`, `ADR-006`, `ADR-008`–`ADR-019` accepted; `ADR-005` and `ADR-007` superseded by `ADR-011`/`ADR-012`)
- Implementation status & active handoff:
  - [Implementation Status](docs/implementation/IMPLEMENTATION_STATUS.md)
  - [Current Handoff](docs/handoffs/CURRENT_HANDOFF.md)

---

## Approved Stack (`v0.1`)

- **Backend:** Python **3.12** baseline, FastAPI, synchronous SQLAlchemy 2.x, Alembic, SQLite (`WAL`, `foreign_keys=ON`, `busy_timeout`), REST `/api/v1`
- **Frontend:** Vite, React, TypeScript, Tailwind CSS (Vite dev API proxy, committed `package-lock.json`)
- **Deployment & Security:** Independent **Lovshik Hub** service bound strictly to `127.0.0.1:8000` with `Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request` CSRF protection, and strict CORS allowlisting

---

## Documentation Index

New contributors should start at **[docs/README.md](docs/README.md)** for the 5-minute onboarding path, or jump directly to a section:

| Category | Key Documents |
| --- | --- |
| **Architecture** | [System Overview](docs/architecture/SYSTEM_OVERVIEW.md) · [Core Architecture](docs/architecture/ARCHITECTURE.md) · [Components](docs/architecture/COMPONENTS.md) · [Data Flow](docs/architecture/DATA_FLOW.md) · [Security](docs/architecture/SECURITY.md) |
| **Planning** | [Stage 3.3 Architecture Proposal](docs/planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE.md) · [Stage 3.3 Resolution](docs/planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md) · [Stage 3.4 Windows Agent Architecture](docs/planning/MILESTONE_3_STAGE_3_4_ARCHITECTURE.md) · [Antigravity Handoff](docs/handoffs/STAGE_3_4_ANTIGRAVITY_HANDOFF.md) · [Product Vision](docs/planning/PRODUCT_VISION.md) · [Roadmap (v0.1–v1.0)](docs/planning/ROADMAP.md) · [Feature Backlog](docs/planning/FEATURE_BACKLOG.md) · [Release Plan](docs/planning/RELEASE_PLAN.md) · [Requirements](docs/planning/REQUIREMENTS.md) |
| **API & Database** | [API Specification](docs/api/API_SPEC.md) · [Database Design](docs/database/DATABASE.md) |
| **ADRs** | [ADR Index](docs/adr/README.md) (`ADR-001` through `ADR-018`; `ADR-005` & `ADR-007` superseded; `ADR-014`–`ADR-018` accepted & implemented in Stage 3.3 backend) |
| **Engineering** | [Development Setup](docs/engineering/DEVELOPMENT_SETUP.md) · [Coding Standards & Doc Rules](docs/engineering/CODING_STANDARDS.md) · [Testing Strategy](docs/engineering/TESTING_STRATEGY.md) · [Deployment](docs/engineering/DEPLOYMENT.md) · [Troubleshooting](docs/engineering/TROUBLESHOOTING.md) |
| **Implementation & Testing** | [Implementation Status](docs/implementation/IMPLEMENTATION_STATUS.md) · [Feature Log](docs/implementation/FEATURE_LOG.md) · [Changelog](docs/implementation/CHANGELOG.md) · [Test Plan](docs/testing/TEST_PLAN.md) · [Test Results](docs/testing/TEST_RESULTS.md) · [Known Issues](docs/testing/KNOWN_ISSUES.md) |
| **Handoffs** | [Current Handoff](docs/handoffs/CURRENT_HANDOFF.md) |

---

## Quick Setup (Backend Development)

See [docs/engineering/DEVELOPMENT_SETUP.md](docs/engineering/DEVELOPMENT_SETUP.md) for full details (including `uv`-managed Python `3.12` setup on Windows):

```powershell
Copy-Item .env.example .env
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements-dev.txt
cd backend
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```
