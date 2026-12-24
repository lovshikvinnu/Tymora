# Tymora Requirements (v0.1 baseline + Milestone 3 accepted)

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
- **FR-08 (Timed Entertainment Sessions & Live Entitlement):**
  - Only one non-terminal entertainment session (`active` or `paused`) may exist at a time; ADR-010 mutual exclusion remains mandatory.
  - Start requires positive unexpired spendable wallet credit. Active configured Windows desktop-app use consumes authorized time FIFO from credit lots; paused time consumes none.
  - A separate local Windows agent enforces backend-issued, sequential leases of at most `30` seconds. Leases cannot cross the next credit-lot expiry boundary. Credit reservations are reconciled before expiry materialization; no credit is spendable after its original `expires_at`.
  - Each accepted normal-credit lease report settles one FIFO wallet spend transaction linked to the entertainment session and lease; lot allocations and report settlement are atomic. One session may have multiple spend transactions, but each lease may settle at most once.
  - At ordinary credit exhaustion, no further normal lease is issued and configured apps are blocked. Stop finalizes the session and lease accounting; late stop, agent delay, or enforcement failure must not create debt.
  - Preserve non-negative wallet balance, integer-second accounting, idempotent write operations, and strictly read-only GET APIs.
- **FR-09 (Focus & Entertainment Mutual Exclusion):** An `active` focus session and an `active` entertainment session must never overlap. Running one blocks `start` or `resume` of the other (`HTTP 409`), enforced in the backend service layer. Paused sessions do not count as actively running and may coexist with a running session of the other type, but cannot resume until the active conflict is resolved ([ADR-010](../adr/ADR-010-focus-entertainment-mutual-exclusion.md)).
- **FR-10 (Transaction History & Policy Config):** Read-only ledger history and versioned reward policy configuration.
- **FR-11 (Explicit Entertainment Extensions):**
  - Extensions are available only after ordinary spendable wallet credit reaches zero.
  - The dashboard must show an extension quote first and require a separate explicit confirmation of the exact duration before creating an authorization.
  - Maximum extension: `900` seconds per authorization. Maximum outstanding debt: `3,600` seconds. Both are versioned policy values; requests exceeding either limit are rejected, not silently truncated.
  - At most one extension authorization with unused approved seconds may exist for the single open entertainment session. Once fully consumed, another authorization may be confirmed in that session if outstanding debt plus unused exposure plus the new request remains within the debt cap; exposure reserves headroom but is not debt.
  - Unused extension authorization creates no debt. Debt is created only for actual authorized extension seconds reported against valid agent leases.
  - A late stop, missing lease report, agent/network failure, or time beyond the confirmed extension authorization never creates debt automatically.
- **FR-12 (Separate Debt Ledger & Productive Repayment):**
  - Debt is represented by immutable debt lots linked to the source extension authorization and accepted usage report; debt does not expire and is separate from `wallet_transactions`.
  - Each completed focus reward is calculated normally, then applied to the oldest outstanding debt first (FIFO). Only the remainder is eligible for wallet credit and is subject to the existing wallet cap.
  - Preserve `focus_sessions.reward_seconds_granted` as the actual amount credited to the wallet. Record gross reward, debt repayment, wallet-eligible remainder, actual wallet grant, and cap forfeiture in an append-only settlement record.
  - Debt repayment and wallet credit settlement occur atomically within the same `BEGIN IMMEDIATE` transaction.
- **FR-13 (Windows Enforcement Agent & Device Security):**
  - A separate least-privilege Windows user-space agent enforces only explicitly configured Windows desktop applications; web/browser blocking is deferred.
  - The agent uses per-device credentials, bounded leases, idempotent usage reports, local protected credential storage, and revocation. `X-Tymora-Request` alone is not agent authentication.
  - If the backend is unavailable, the agent may honor only the remaining part of its last valid lease, then must block configured apps. An agent restart must reconcile with the backend before allowing entertainment.
  - Unreconciled lease reports block new leases/sessions until an audited recovery action resolves the state.
- **FR-14 (Privacy Boundary):** The agent may inspect only configured application/process identities and running state. It must not collect screenshots, keystrokes, window titles, document/page contents, messages, or other private content.

---

## 2. Non-Functional Requirements

- **NFR-01 (Runtime & Dependencies):** Python `3.12` baseline; FastAPI, synchronous SQLAlchemy 2.x, Alembic, SQLite (`WAL`, `foreign_keys=ON`, `busy_timeout`); Vite + React + TypeScript + Tailwind CSS with dev API proxy; separate `requirements.txt` / `requirements-dev.txt` pinned under Python 3.12 and committed `package-lock.json`.
- **NFR-02 (Precision & Identifiers):** Integer seconds everywhere; UTC timestamps; UUIDv4 identifiers.
- **NFR-03 (Idempotency & HTTP Semantics):** Focus completion/review, entertainment pause/stop/recovery waiver, extension quote/confirmation, lease renewal/report, command completion, and device revocation mutations require `Idempotency-Key`; initial enrollment (`POST /api/v1/agent/enrollments`) does **not** require `Idempotency-Key` and is never cached in `idempotency_records` (**D7**); insufficient balance, extension/debt limit, device/lease, and idempotency conflicts return deterministic `HTTP 409` errors; `GET` endpoints never mutate wallet, debt, expiry, or lease state.
- **NFR-04 (Security):** Loopback-only (`127.0.0.1:8000`), `Host` + `Origin` + `Sec-Fetch-Site` + `X-Tymora-Request` validation, strict CORS allowlist, `403` CSRF rejections, no embedded frontend secrets, browser vs trusted local service distinction.
- **NFR-05 (Server Independence):** Backend remains independent of the monitored Windows laptop for future Lovshik Hub relocation.
- **NFR-06 (Agent Authorization & Fail-Closed Operation):** Authenticated agent routes require a unique revocable per-device 256-bit HMAC-SHA256 secret (AES-256-GCM encrypted at rest via `cryptography`, **D5**), replay protection (±60s skew, 10-minute persistent nonce), lease identity, and idempotency where specified; Ed25519 signed leases use RFC 8785 JCS and exact LF-terminated domain separators (`16`/`22`/`24` bytes); production and development fail closed on missing/corrupted/mismatched keys (**D6**); leases are backend-authoritative and limited to at most `30` seconds in the initial release. No new authorization is available offline.
