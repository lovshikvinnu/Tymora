# Tymora Requirements (v0.1)

---

## 1. Functional Requirements

- **FR-01 (Manual Focus Sessions):** Support `start`, `pause`, `resume`, `complete`, and `cancel` operations for manual focus sessions.
- **FR-02 (Single Open Session):** At most one non-terminal focus session (`active`, `paused`, `needs_review`) may exist at any time.
- **FR-03 (Segment Tracking):** Track active work intervals in `focus_session_segments`; paused periods never earn rewards.
- **FR-04 (Recovery Review):** Interrupted sessions enter `needs_review` and require explicit recovery review rather than silently earning credits.
- **FR-05 (Self-Reported Provenance):** Manual focus sessions (including offline activities like reading/exercise) are always marked `self_reported` and never represented as independently verified.
- **FR-06 (Reward Calculation):**
  - Default exchange rate: `1` productive minute = `2` entertainment minutes (`2:1`).
  - Minimum earning threshold: `60` cumulative active seconds (`< 60s` yields `0`).
  - Above threshold: exact active integer seconds × policy ratio.
  - Maximum wallet balance: `10,800` seconds (`180` minutes); excess credits forfeited at grant time.
- **FR-07 (Credit Ledger & Expiry):**
  - Ledger-derived wallet balance using `credit_lots` and `wallet_allocations`.
  - `48`-hour (`172,800`s) credit expiry from earn time.
  - Earliest-expiring-first spending; expired lots cannot be consumed.
- **FR-08 (Timed Entertainment Sessions):** Users can manually `start` and `stop` timed entertainment sessions; stopping records actual duration and deducts credits atomically.
- **FR-09 (Transaction History & Policy Config):** View immutable ledger history and view/update reward policy parameters.

---

## 2. Non-Functional Requirements

- **NFR-01 (Runtime & Stack):** Python `3.12` baseline, FastAPI, synchronous SQLAlchemy 2.x, Alembic, SQLite (`WAL`, `foreign_keys=ON`, `busy_timeout`); Vite + React + TypeScript + Tailwind CSS.
- **NFR-02 (Precision & Identifiers):** All internal time math uses integer seconds; timestamps are UTC; primary keys and idempotency keys are UUIDv4.
- **NFR-03 (Idempotency & HTTP Semantics):** Completion/review/stop operations are idempotent; insufficient balance and idempotency payload mismatches return `HTTP 409`; `GET` endpoints never mutate wallet state.
- **NFR-04 (Security):** Loopback-only (`127.0.0.1:8000`), `Host` & `Origin` validation, restricted CORS, CSRF protection without embedded frontend secrets, `.env` secrets never committed.
- **NFR-05 (Server Independence):** Backend architecture remains independent of the monitored Windows laptop for future Lovshik Hub relocation.
