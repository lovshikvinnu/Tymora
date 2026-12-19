# Tymora Coding Standards

---

## 1. Documentation-First Rule

- Every feature, schema change, API change, or architectural shift must update its corresponding documentation (`docs/api/`, `docs/database/`, `docs/architecture/`, `docs/implementation/`, `docs/testing/`, `docs/handoffs/CURRENT_HANDOFF.md`) in the same change set.
- Never silently change an accepted ADR (`docs/decisions/ADR/`). Supersede with a new ADR instead.

---

## 2. Python Backend Standards (`backend/`)

- **Python Baseline:** Write code compatible with **Python 3.12** (`from __future__ import annotations` optional; use standard modern typing `list[str]`, `dict[str, Any]`, `X | None`).
- **Layer Separation:**
  - `api/v1/` handles HTTP only.
  - `services/` owns business logic and atomic transaction boundaries.
  - `repositories/` owns SQLAlchemy 2.x queries (`select(...)`, `Session`).
  - `models/` defines ORM schema only; `schemas/` defines Pydantic v2 DTOs.
- **Time & Numeric Precision:**
  - Always use timezone-aware UTC (`datetime.now(timezone.utc)`). Never use naive `datetime.utcnow()`.
  - Always use `int` seconds for durations, balances, caps, and ratios. Never use `float` for wallet or reward calculations.
- **Transactions & Idempotency:**
  - Execute wallet/session state mutations atomically (`BEGIN IMMEDIATE` on SQLite).
  - Never mutate database rows inside `GET` endpoints.
- **Dependencies:** Keep dependencies minimal; never add packages without architectural justification.

---

## 3. Frontend Standards (`dashboard/`)

- **Stack:** Vite + React + TypeScript (strict mode) + Tailwind CSS.
- **No Authoritative Math in UI:** Format seconds into human-readable minutes/hours for display only; treat the backend as sole authority.
- **No Embedded Secrets:** Never place API secrets or permanent tokens in `VITE_*` variables or frontend source code.
- **Dependencies:** Avoid unnecessary UI libraries or state frameworks.

---

## 4. Git & Diff Hygiene

- Small, focused commits (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
- Never commit `.env`, `.venv/`, `node_modules/`, or `*.db*` files.
