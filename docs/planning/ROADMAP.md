# Tymora Product Roadmap

> **Current Phase:** v0.1 Architecture & Documentation Setup (Implementation Pending Final Sign-Off)

---

## Phase 0 — Initialization & Architecture Foundation (Current)
- Repository skeleton (`backend/`, `dashboard/`, `docs/`)
- Approved v0.1 architecture decisions (`ADR-001`–`ADR-006`)
- Complete documentation & knowledge-management ecosystem (`docs/`)
- **Gate:** Architecture team approval of pending edge decisions (`PD-001`–`PD-005`)

## Phase 1 — Tymora v0.1 (Approved Initial Product Scope)
- Core backend infrastructure: Python `3.12`, settings, Host/Origin/CORS/CSRF security middleware, SQLite `WAL` + Alembic setup
- Manual focus sessions (`start`, `pause`, `resume`, `complete`, `cancel`), single non-terminal invariant, `focus_session_segments`, recovery review (`needs_review`)
- Reward engine (`60s` cumulative minimum, exact active integer seconds `× 2` above threshold, `10,800s` cap clamping)
- Ledger wallet (`wallet_transactions`, `credit_lots` with `48h` expiry, `wallet_allocations` FIFO spending, non-mutating `GET` reads, idempotency)
- Manually controlled timed entertainment sessions (`start`, `stop`)
- Transaction history & reward policy configuration
- Basic Vite + React + TypeScript + Tailwind CSS dashboard with dev API proxy
- Automated test suite & documentation gate verification

## Phase 2+ — Post-v0.1 Future Scope (Deferred — Do Not Implement in v0.1)
- Windows activity monitoring agent (Python)
- Chrome/Edge browser activity tracking & website blocking (TypeScript, Manifest V3)
- Windows application blocking enforcement
- Android companion application (Kotlin)
- Offline client synchronization & Lovshik Hub migration to dedicated always-on mini PC/server
- Automatic activity classification & advanced analytics
