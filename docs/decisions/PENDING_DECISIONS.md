# Pending Architecture & Implementation Decisions

This document is the single source of truth for **unresolved** technical and product edge decisions awaiting architecture team review. Approved decisions live separately in [ADR/](ADR/README.md).

---

## Open Decisions (Tymora v0.1)

### PD-001: Timed Entertainment Session Overdraft Settlement on `stop`
- **Context:** A timed entertainment session can stay active longer than the user's remaining wallet balance (e.g., balance was `1,200s`, user stops after `1,800s`).
- **Options:**
  - *Option A:* Deduct up to the available balance (`1,200s`, leaving `0` balance), close the session as `completed`, and record `unrecovered_overdraft_seconds = 600` for audit visibility.
  - *Option B:* Strictly return `HTTP 409 Conflict` (`INSUFFICIENT_CREDITS`), requiring a separate force-stop or debt-recording flow so the session does not stay trapped in `active`.
- **Owner / Status:** Under Architecture Review.

### PD-002: Entertainment Session Controls & Single-Active Constraint
- **Context:** Focus sessions enforce a single non-terminal session and support `pause`/`resume`/`cancel`.
- **Questions:**
  - Should `entertainment_sessions` also enforce at most one `active` entertainment session at a time?
  - Should v0.1 entertainment sessions support `pause`/`resume`/`cancel` in addition to `start`/`stop`?
- **Owner / Status:** Under Architecture Review.

### PD-003: Focus Session Interruption Triggers & Recovery Review Actions
- **Context:** [ADR-004](ADR/ADR-004-focus-session-segments-and-recovery-review.md) requires interrupted sessions to enter recovery review (`needs_review`) rather than silently earning credits.
- **Questions:**
  - What exact triggers transition an `active` session to `needs_review` (e.g., backend startup detecting an unclosed active segment from a previous run, plus a configurable max open segment duration threshold)?
  - Which recovery actions are permitted (`adjust_and_complete` with user-supplied `approved_active_seconds`, `discard_session`)?
- **Owner / Status:** Under Architecture Review.

### PD-004: Specific CSRF Enforcement Mechanism
- **Context:** [ADR-006](ADR/ADR-006-localhost-security-and-csrf-protection.md) mandates CSRF protection on state-changing endpoints without embedding permanent secrets in frontend bundles.
- **Options:**
  - *Option A:* Strict `Origin` / `Sec-Fetch-Site` validation + required custom header (e.g., `X-Tymora-Client: dashboard`) triggering CORS preflight on cross-origin requests.
  - *Option B:* Double-submit CSRF cookie + header token issued on an initial `GET` endpoint.
- **Owner / Status:** Under Architecture Review.

### PD-005: Python Dependency Packaging & Pinning
- **Context:** [backend/requirements.txt](../../backend/requirements.txt) currently lists unpinned runtime and test dependencies together (`fastapi`, `uvicorn[standard]`, `sqlalchemy>=2.0,<3.0`, `alembic`, `pydantic-settings`, `pytest`, `httpx`).
- **Questions:**
  - Split into `requirements.txt` + `requirements-dev.txt` (or `pyproject.toml`)?
  - Replace `uvicorn[standard]` with plain `uvicorn` if WebSockets/watchfiles extras are unneeded?
  - Pin exact versions once verified inside a Python `3.12` virtual environment?
- **Owner / Status:** Under Architecture Review.
