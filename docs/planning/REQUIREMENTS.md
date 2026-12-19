# Tymora Requirements (v0.1)

---

## 1. Functional Requirements

- **FR-01 (Manual Focus Sessions):** Support `start`, `pause`, `resume`, `complete`, and `cancel` operations for manual focus sessions.
- **FR-02 (Single Open Focus Session):** At most one non-terminal focus session (`active`, `paused`, `needs_review`) may exist at any time.
- **FR-03 (Focus Segment Tracking):** Track active intervals in `focus_session_segments`; paused periods never earn rewards.
- **FR-04 (Interrupted Session Recovery):** Focus sessions enter `needs_review` if the server restarts with an open segment or if an active segment remains open beyond `4` hours (`14,400`s). `paused` sessions remain `paused` across restarts. Recovery supports `adjust_and_complete` (explicit confirmed active duration + mandatory review note) and `discard_session` (with mandatory review note), producing an immutable record in `focus_session_review_audits`.
- **FR-05 (Self-Reported Provenance):** Manual focus sessions are always marked `self_reported` and never represented as independently verified.
- **FR-06 (Reward Calculation):**
  - Default exchange rate: `1` productive minute = `2` entertainment minutes (`2:1`).
  - Minimum earning threshold: `60` cumulative active seconds (`< 60s` yields `0`).
  - Above threshold: exact active integer seconds × policy ratio.
  - Maximum wallet balance: `10,800` seconds (`180` minutes); excess credits forfeited at grant time.
- **FR-07 (Credit Ledger & Expiry):**
  - Ledger-derived wallet balance using `wallet_transactions`, `credit_lots`, and `wallet_allocations`.
  - Transaction sign invariant (to be enforced in DB `CHECK` constraint and service validation in `FEAT-005`): `earn` transactions always carry positive `amount_seconds`, while `spend` and `expire` transactions always carry negative `amount_seconds`.
  - `48`-hour (`172,800`s) credit expiry; earliest-expiring-first spending; expired lots cannot be consumed.
- **FR-08 (Timed Entertainment Sessions & Overdraft):**
  - Only one non-terminal entertainment session (`active` or `paused`) may exist at a time.
  - Support `start` (requires unexpired balance `> 0`), `pause`, `resume`, and `stop` using `entertainment_session_segments` (no `cancel` in v0.1; previous consumption never erased).
  - Paused entertainment sessions do not consume credits.
  - On `stop`, deduct only available unexpired balance, close session `completed`, record elapsed duration, deducted amount, and `overdraft_seconds`; never allow negative balance or trap session open.
- **FR-09 (Focus & Entertainment Mutual Exclusion):** An `active` focus session and an `active` entertainment session must never overlap. Running one blocks `start` or `resume` of the other (`HTTP 409`), enforced in the backend service layer. Paused sessions do not count as actively running and may coexist with a running session of the other type, but cannot resume until the active conflict is resolved ([ADR-010](../adr/ADR-010-focus-entertainment-mutual-exclusion.md)).
- **FR-10 (Transaction History & Policy Config):** Read-only ledger history and versioned reward policy configuration.

---

## 2. Non-Functional Requirements

- **NFR-01 (Runtime & Dependencies):** Python `3.12` baseline; FastAPI, synchronous SQLAlchemy 2.x, Alembic, SQLite (`WAL`, `foreign_keys=ON`, `busy_timeout`); Vite + React + TypeScript + Tailwind CSS with dev API proxy; separate `requirements.txt` / `requirements-dev.txt` pinned under Python 3.12 and committed `package-lock.json`.
- **NFR-02 (Precision & Identifiers):** Integer seconds everywhere; UTC timestamps; UUIDv4 identifiers.
- **NFR-03 (Idempotency & HTTP Semantics):** Completion/review/stop operations require `Idempotency-Key`; insufficient balance on start and idempotency payload mismatches return `HTTP 409`; `GET` endpoints never mutate wallet state.
- **NFR-04 (Security):** Loopback-only (`127.0.0.1:8000`), `Host` + `Origin` + `Sec-Fetch-Site` + `X-Tymora-Request` validation, strict CORS allowlist, `403` CSRF rejections, no embedded frontend secrets, browser vs trusted local service distinction.
- **NFR-05 (Server Independence):** Backend remains independent of the monitored Windows laptop for future Lovshik Hub relocation.
