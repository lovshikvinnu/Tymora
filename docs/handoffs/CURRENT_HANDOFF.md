# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-26  
**Current Development Phase:** Tymora — **Milestone 3 Stage 3.4 Implementation (PR A, PR B, and PR C merged; PR D implemented and open for review: backend-synchronized enforcement preferences)**  
**Latest Merged `main` Commit:** `bfcd979d8dfb368449a99be573c938995e808e0557800a96b286233fe3b650f9` (`PR #32` authenticated device heartbeat and health reporting).  
**Active Implementation Branch:** `feat/m3-stage-3-4-enforcement-preferences` (created from `main` at `bfcd979d8dfb368449a99be573c938995e808e0557800a96b286233fe3b650f9`). Current slice: PR D — `GET`/`PUT /api/v1/enforcement-preferences`, `GET /api/v1/agent/enforcement-preferences`, singleton `EnforcementPreferences`, and online-only Migration `0010_enforcement_preferences` (open for independent review, not merged).  
**Authorization Boundary:** Milestones 1–2 (`PR #9`), Stage 0 (`PR #11`), Stage 3.1 (`PR #12`), Stage 3.2 (`PRs #14`–`#19`), Stage 3.3 architecture baseline (`PR #20`), and **Stage 3.3 PR A–H (`PRs #21`–`#28`) are merged into `main`. PR H (#28) is merged as `948e5dd` and is part of `main`. Stage 3.4 architecture is accepted in ADR-019 and PR #29 is merged as `70bc581`. The owner explicitly authorized Stage 3.4 implementation on 2026-12-26. PR A (PR #30) is merged as `e016e4d`; PR B (PR #31) is merged as `a7627d1`; PR C (PR #32) is merged as `bfcd979`. PR D is implemented and open for independent review (not merged). PR E (temporary app exclusions), Windows runtime, and Stage 3.5 (Dashboard) remain separately gated.** No GitHub Actions CI is configured; all reported tests ran locally.

---

## 1. Completed & Merged Work Summary

- **Milestones 1–2 (`FEAT-001`–`FEAT-004` + partial `FEAT-005`):** Merged via `PR #9` (`dd6355f`), `245` backend tests.
- **Milestone 3 Stage 0:** Accepted `ADR-011`–`ADR-013` via `PR #11` (`0da86a59a0280d90790ca26d7e1322fedde0fd2c16523032416a3e474ea748c5`).
- **Milestone 3 Stage 3.1:** FIFO wallet spending, credit-lot reservations, trusted lease clock, `S + A + O_unreserved` cap headroom, durable `0s` settlement, `Migration 0005`, and `GET /api/v1/wallet` extensions merged via `PR #12` (`ebeda64d523b1c5700c0d8f4cf1680477d2cb8a5aebb6cacb9320f926e5c24b8`).
- **Milestone 3 Stage 3.2 Architecture Plan:** [MILESTONE_3_STAGE_2_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_2_ARCHITECTURE.md) merged via `PR #13` (`ca78609604bcc7125e525ee9931cbf9581adf694f409c98150cca7ffdbff3e44`).
- **Milestone 3 Stage 3.2 (`T1`–`T5` Merged; `T6` Closeout Merged):**

| Task | Scope | PR | Merge Commit (`main`) |
|---|---|---:|---|
| **T1** | `Migration 0006` + ORM foundation | `#14` | `e0dfeba8f1ccf6d6014d4f56f08c5781c7d7513fb8388714c346918dd99a1737` |
| **T2** | `entertainment_policy_service` + `_lifespan` bootstrap (`900/3600/30`) | `#15` | `c3f7cf3ddd3a4a8c5c06fdb3eca733fc777d356b0968ac63a20219684e408889` |
| **T3** | `debt_repository` + `debt_service` quotes, `{}` confirms, partial auths, trusted internal lease/report primitives | `#16` | `8ac3ccede7ffb0e222a3a2e931fbfb931e82a49e90c324f0fb00d75aaf428404` |
| **T4** | FIFO repayment planning, atomic focus settlement (`/complete` & `/review`), overflow `422` rollback, `Q5` fields | `#17` | `a0368786b993f805dbafcebdbdccd4a49784302c58e90884c59643a0077df1b5` |
| **T5** | `POST /api/v1/extension-requests`, `POST /api/v1/extension-requests/{id}/confirm`, `GET /api/v1/debt`, `GET /api/v1/debt/transactions` | `#18` | `7b3a471217df81b22e67087eb11a2961266ba28fd12d6393348e392dafcc1629` |
| **T6** | Final verification, T6 concurrency & HTTP E2E tests, documentation closeout | `#19` | `be07da535c1bbc86fed33269e0a13da887d94818367cc078676145546a7170ff` |

---

## 2. Stage 3.4 PR D Verification Snapshot (`2026-12-26`, Local)

- **Endpoints & contracts:**
  - Owner read: `GET /api/v1/enforcement-preferences` (strict browser-only, `Cache-Control: no-store`, `Pragma: no-cache`, read-only snapshot).
  - Owner update: `PUT /api/v1/enforcement-preferences` (strict browser-only + CSRF `X-Tymora-Request`, required `Idempotency-Key`, strict `extra="forbid"`, `schema_version == 1`, `BEGIN IMMEDIATE`, increments `revision` only on effective change, replays idempotently with `replayed: true`, conflicts on mismatched payload with `409 IDEMPOTENCY_KEY_CONFLICT`).
  - Agent read: `GET /api/v1/agent/enforcement-preferences` (HMAC via `require_authenticated_device`, read-only, `Cache-Control: no-store`, `Pragma: no-cache`, no `Idempotency-Key`, preserves `last_seen_at`, never updates `last_heartbeat_at`, rejects mutations with `405`).
- **Defaults & bounds:** `exhaustion_mode` (`close_and_lock` | `close_without_persistent_lock` | `keep_open_during_grace`, default `close_and_lock`), `save_warning_seconds` (`30`, `0..120`), `close_wait_seconds` (`30`, `0..120`), 7 strict-bool `notifications` flags (`low_balance`, `exhaustion`, `save_work`, `extension_debt`, `agent_health`, `connectivity`, `temporary_exclusion`, all default `true`), `default_extension_seconds` (`300`, `1..900`). UX/presentation only — never extend leases, mint credit, authorize debt, or disable enforcement.
- **Migration:** Added online-only Migration `0010_enforcement_preferences` (revises `0009_device_heartbeat_health`; Migrations `0007`–`0009` unchanged). Creates singleton `enforcement_preferences` (`id = 1`) with CHECK constraints and seeds exactly one default row; refuses offline mode and refuses downgrade when user-modified preference data exists.
- **Tests (Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`; no GitHub Actions CI configured):**
  - `pytest tests/test_enforcement_preferences.py -v` → **`5 passed, 16 warnings in 4.95s`** (exit `0`).
  - Full backend `pytest -q` → **`559 passed, 1234 warnings in 179.27s`** (exit `0`; up from `550`, `+9` new tests).
  - Temporary-DB Alembic lifecycle `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0` (`No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_check=[]`, `table_count=32` incl. `alembic_version`, `rev=0010_enforcement_preferences`, `prefs_rows=1`, `ALEMBIC_LIFECYCLE_OK`).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
- **Known limitations:** Python 3.12 sqlite3 default datetime adapter deprecation warnings increased due to passing an aware `datetime` to raw `bind.execute(...)` in Migration `0010`. PR E (temporary app exclusions) remains separately gated.

### Completed PR C Verification Snapshot (`2026-12-26`, Local)

- **Endpoints & contract:** Added HMAC-authenticated `POST /api/v1/agent/heartbeat` (`require_authenticated_device`, `extra="forbid"`, `health_state` in `healthy|recovering|needs_attention`, strict int `pending_report_count` `0..100000`, at most `256` unique enabled target UUIDs owned by the authenticated device, server UTC timestamp, `Cache-Control: no-store`, no `Idempotency-Key`) and extended `GET /api/v1/devices` with `last_heartbeat_at`, `is_online`, `is_stale`, `health_status`, `pending_report_count`, and `active_target_ids` (120-second offline threshold; `last_seen_at` preserved unchanged).
- **Migration:** Added online-only Migration `0009_device_heartbeat_health` (revises `0008_device_management_audits`, unchanged); adds 4 nullable columns with column-level CHECK constraints on `enforcement_devices`, refuses offline mode, and refuses downgrade when any heartbeat snapshot column is populated.
- **Tests (Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`; no GitHub Actions CI configured):**
  - Focused `pytest tests/test_migration_0008.py tests/test_migration_0009.py tests/test_device_heartbeat.py -v` → **`12 passed, 37 warnings in 6.85s`** (exit `0`).
  - `pytest tests/test_debt_api.py -v` → **`5 passed, 11 warnings in 4.12s`** (exit `0`).
  - Full backend `pytest -q` → **`550 passed, 822 warnings in 175.12s`** (exit `0`; up from `542`, `+8` new tests).
  - Temporary-DB Alembic lifecycle `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0` (`No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_check=[]`, `table_count=31` incl. `alembic_version`, `rev=0009_device_heartbeat_health`, `ALEMBIC_LIFECYCLE_OK`).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).

### Completed PR B Verification Snapshot (`2026-12-26`, Local)

- **Endpoint & contract:** `PATCH /api/v1/devices/{device_id}/display-name` (strict owner/browser + CSRF, required `Idempotency-Key`, trimmed 1–120 char `display_name`, `extra="forbid"`, returns `{device_id, display_name, replayed}`). Updates only `display_name` atomically under `BEGIN IMMEDIATE` without modifying `device_id`, `status`, credential material/version, enrollment/replacement provenance, targets, or session/lease bindings.
- **Audit & migration:** Separate append-only `DeviceManagementAudit` (`device_management_audits`) table recording `action='display_name_changed'`, `previous_display_name`, `new_display_name`, `actor_reference`, `idempotency_key` (unique), and `created_at`. Added online-only Migration `0008_device_management_audits` (revises `0007_stage_3_3_agent_commands_and_recovery`, which is unchanged); refuses offline mode and refuses downgrade when audit rows exist.
- **Tests (Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`; no GitHub Actions CI configured):**
  - Focused `pytest tests/test_migration_0007.py tests/test_migration_0008.py tests/test_device_friendly_name.py -v` → **`23 passed, 55 warnings in 20.44s`** (exit `0`).
  - `pytest tests/test_migration_0006.py -v` → **`19 passed, 48 warnings in 7.37s`** (exit `0`).
  - Full backend `pytest -q` → **`542 passed, 802 warnings in 288.60s`** (exit `0`; up from `531`, `+11` new tests).
  - Temporary-DB Alembic lifecycle `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0` (`No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_check=[]`, `table_count=31` incl. `alembic_version`, `rev=0008_device_management_audits`, `ALEMBIC_LIFECYCLE_OK`).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).

### Previous PR H T8 Integration & Release Gate Snapshot (`2026-12-26`, Local)

- **Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). **No GitHub Actions CI is configured.**
- **Integration suite:** `tests/test_stage_3_3_integration.py` passed **`4 passed, 0 failed`** (`3.19s`, `exit 0`).
- **Full backend regression:** Single-process `pytest -q` passed **`502 passed, 0 failed`** (`754 warnings`, `139.24s`, `exit 0`). See [TEST_RESULTS.md](../testing/TEST_RESULTS.md), Run #26.
- **Migration & dependencies:** Zero production code, migration, or dependency changes (reuses Migration `0007` verbatim). Alembic `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0` (`No new upgrade operations detected.`), `PRAGMA foreign_key_check == []`, `table_count=29`, `python -m pip check` clean (`exit 0`).
- **Security & release audit:** Checked zero tracked `.pem`/`.key`/`.db`/`.sqlite`/`.env`/`.pfx`/`.p12` files, checked `logger.*` call sites for secret material, confirmed exact 33 OpenAPI paths matching frozen contracts, verified route isolation across the 12 strict Stage 3.3 owner operations (10 paths) and 6 HMAC agent operations even with `TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES=true`, and checked that `FORBIDDEN_SECRET_KEYS` (`hmac_secret`, `credential_ciphertext`, `credential_key_id`, `token_verifier`, `signing_private_key`, `enrollment_token`) are absent from `GET /api/v1/agent/state` and the 5 owner-facing read responses tested (not an exhaustive proof over untested payloads/values).

### Previous PR G T7 Verification Snapshot (`2026-12-25`, Local)

- **Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). **No GitHub Actions CI is configured.**
- **Backend regression:** Single-process `pytest -q` passed **`498 passed, 0 failed`** (`746 warnings`, `134.03s`, `exit 0`), including `74` T7 tests in `test_recovery_and_reconciler.py` (with all PR #27 review, claim-linkage, and scan #13 format regressions). See [TEST_RESULTS.md](../testing/TEST_RESULTS.md), Run #25.
- **Migration & dependencies:** No new migration (reuses Migration `0007` verbatim) and no new dependencies. Alembic `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0` (`No new upgrade operations detected.`), `PRAGMA foreign_key_check == []`, `table_count=29`, `python -m pip check` clean (`exit 0`).

### Previous PR F T6 Verification Snapshot (`2026-12-24`, Local)

- **Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). **No GitHub Actions CI is configured.**
- **Backend regression:** Single-process `pytest -q` passed **`424 passed, 0 failed`** (`598 warnings`, `139.16s`, `exit 0`), including PR #26 review fix rejecting new Pause/Stop commands for revoked devices while preserving valid pre-revocation replays. See [TEST_RESULTS.md](../testing/TEST_RESULTS.md), Run #24.
- **Migration & dependencies:** No new migration (reuses Migration `0007` verbatim) and no new dependencies. Alembic `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0` (`No new upgrade operations detected.`), `PRAGMA foreign_key_check == []`, `table_count=29`, `python -m pip check` clean (`exit 0`).

### Previous PR E T5 Verification Snapshot (`2026-12-24`, Local)

- **Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). **No GitHub Actions CI is configured.**
- **Backend regression:** Single-process `pytest -q` passed **`415 passed, 0 failed`** (`580 warnings`, `234.93s`, `exit 0`), including PR #25 review corrections (single trusted wallet issuance clock eliminating TOCTOU + lot-expiry boundary and extension release/revoke lifecycle regressions). See [TEST_RESULTS.md](../testing/TEST_RESULTS.md), Run #23.
- **Migration & dependencies:** No new migration (reuses Migration `0007` verbatim) and no new dependencies. Alembic `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0` (`No new upgrade operations detected.`), `PRAGMA foreign_key_check == []`, `table_count=29`, `python -m pip check` clean (`exit 0`).

### Previous PR D T4 Verification Snapshot (`2026-12-24`, Local)

- **Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). **No GitHub Actions CI is configured.**
- **Backend regression:** Single-process `pytest -q` passed **`392 passed, 0 failed`** (`536 warnings`, `109.67s`, `exit 0`). See [TEST_RESULTS.md](../testing/TEST_RESULTS.md), Run #22.
- **Migration & dependencies:** No new migration (reuses Migration `0007` verbatim). Alembic `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0` (`No new upgrade operations detected.`), `PRAGMA foreign_key_check == []`, `python -m pip check` clean (`exit 0`).

### Previous PR C T2 + T3 Verification Snapshot (`2026-12-24`, Local)

- **Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). **No GitHub Actions CI is configured.**
- **Backend regression:** Single-process `pytest -q` passed **`371 passed, 0 failed`** (`494 warnings`, `98.28s`, `exit 0`). See [TEST_RESULTS.md](../testing/TEST_RESULTS.md), Run #21, for exact commands and details.
- **Migration & dependencies:** Alembic `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0` (`No new upgrade operations detected.`). `python -m pip check` reported `No broken requirements found.` (`exit 0`). Added pinned `cryptography==51.0.1` only (no separate JCS dependency per **D5**).

### Previous PR B T1 Verification Snapshot (`2026-12-24`, Local)

- **Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). **No GitHub Actions CI is configured.**
- **Backend regression:** Single-process `pytest -q` passed **`336 passed, 0 failed`** (`472 warnings`, `128.77s`, `exit 0`). See [TEST_RESULTS.md](../testing/TEST_RESULTS.md), Run #20, for exact commands and details.
- **Migration:** Fresh online lifecycle `upgrade head -> check -> downgrade -1 -> upgrade head -> check` exited `0`; `alembic check` reported `No new upgrade operations detected.` `PRAGMA foreign_key_check == []`, `29` tables, all checked Stage 3.3 FKs use `NO ACTION`. Lowercase 64-char hex CHECK constraints enforced on all 5 SHA-256 hex columns (including nullable `entertainment_session_leases.target_snapshot_hash`); entity-existence FK boundary explicitly documented on `session_commands` and `lease_recovery_audits` (cross-row consistency deferred to T4–T7 transactional checks + T7 startup integrity scan).
- **Dependency integrity:** `python -m pip check` reported `No broken requirements found.` (`exit 0`). PR B adds no dependencies.

### Previous Stage 3.2 Verification Snapshot (`2026-12-22`, Local)

- **Python / SQLite Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). **No GitHub Actions CI is configured.**
- **Focused Stage 3.2 Suite (`62` tests):** **62 passed, 0 failed** in `23.40s` (`test_migration_0006`: 19, `test_entertainment_policy`: 10, `test_debt_extensions`: 16, `test_focus_debt_settlement`: 12, `test_debt_api`: 5).
- **Complete Backend Regression Suite (`324` tests):** **324 passed, 0 failed** in `71.74s`.
- **Dependency Integrity (`pip check`):** `No broken requirements found.` (`exit 0`).
- **Temporary-DB Alembic Lifecycle:** `upgrade head -> check -> downgrade -1 -> upgrade head -> check -> downgrade base -> upgrade head -> check` exited `0` (`0006_debt_accounting_and_extensions (head)`, `No new upgrade operations detected.`, `PRAGMA foreign_key_check == []`).

---

## 3. Current authorized slice — PR C: Device Heartbeat and Health Reporting

Implement only the backend heartbeat/status reporting foundation for the Stage 3.4 Windows agent, plus owner-facing device health metadata. This is not the Windows agent runtime and not the dashboard.

- Add POST /api/v1/agent/heartbeat using the existing require_authenticated_device dependency and exact Stage 3.3 HMAC-SHA256 canonical request/replay protection. No second authentication scheme and no D1–D7 changes.
- No Idempotency-Key: each heartbeat uses a unique persisted HMAC nonce. No plaintext credential or replay cache.
- Strict extra-forbid request: health state healthy | recovering | needs_attention; pending_report_count as strict integer 0–100000; active_target_ids as a bounded list of at most 256 UUIDs. Reject duplicates and malformed values.
- Validate each active target belongs to this device and is currently enabled/configured. Accept no arbitrary process names, executable paths, or free-form app metadata.
- Server owns timestamp. Persist heartbeat snapshot atomically under BEGIN IMMEDIATE.
- Add Migration 0009_device_heartbeat_health after inspecting the actual chain. Do not modify migration 0008. Store separate last_heartbeat_at, reported health state, pending report count, and active target IDs (or a justified normalized representation).
- Preserve last_seen_at: it already means most recent successful authenticated agent request, not heartbeat-only time.
- Extend GET /api/v1/devices with last_heartbeat_at, computed is_online/is_stale, health_status, pending_report_count, and active_target_ids. Heartbeat cadence ~60 seconds; offline threshold 120 seconds. No heartbeat or age >120 seconds means derived offline; otherwise expose reported state. Use trusted server UTC.
- Never expose credentials, ciphertext, key IDs, nonce values, or arbitrary process inventory.
- Accept heartbeat only for active authenticated devices. Update only health snapshot fields; do not mutate identity, credentials, targets/snapshots, sessions, leases, wallet, debt, commands, or recovery.
- pending_report_count is informational only; it is not usage proof and must never trigger settlement.
- Keep heartbeat agent-HMAC-only; owner reads remain behind existing strict browser/CSRF policy. Return no-store responses.

**Required tests:** exact HMAC body signing; nonce replay and timestamp skew; unknown/revoked/compromised devices; strict schema and bounds; duplicate/unknown/disabled/cross-device targets; atomic rollback; concurrency; server timestamp; owner-list health states and exact 120-second boundary; never-online and stale devices; secret non-disclosure; regression of enrollment, rename, revocation, target snapshots, agent state and D1–D7; Migration 0009 upgrade/downgrade/re-upgrade; full suite, pip check, diff check.

**Out of scope:** enforcement preferences, temporary exclusions, Windows runtime/process monitoring, DPAPI, Named Pipe IPC, installer/updater, React dashboard, simultaneous multi-device sessions, device switching, and any D1–D7 changes.

Open PR titled "feat(m3): add authenticated device heartbeat and health reporting". Report exact head/commit SHA, changed files, tests, migration evidence and limitations. Do not merge.

## 4. Architectural Boundaries Now Active in Code

1. **Wallet vs Debt Separation:** Debt lives exclusively in `debt_lots` and `debt_repayment_allocations`; it never expires and never creates `wallet_transactions` rows or negative wallet balances.
2. **Authoritative Consent & Exposure:** Extension quotes (`300s` TTL) create no debt or exposure; empty `{}` confirmations create immutable `ExtensionAuthorization` exposure (`<= 900s`, global `debt + active_exposure + new <= 3600s`); only positive accepted extension lease usage creates a `DebtLot`; `unsettled_missing` and unused released/revoked seconds create zero debt; every authorization mutation reconciles `consumed_seconds == SUM(debt_lots.amount_seconds)` fail-closed inside `BEGIN IMMEDIATE`.
3. **Atomic Focus Settlement:** Both `/complete` and `/review` (`adjust_and_complete`) share `_settle_completion_reward_in_tx()`: durable settlement guard -> `raw_reward_seconds <= POSTGRES_INT32_MAX` overflow check -> FIFO `(created_at ASC, id ASC)` repayment planning -> `wallet_service.earn_credits_in_tx(wallet_requested_seconds)` -> `FocusRewardSettlement` + append-only `DebtRepaymentAllocation` persistence -> `FocusSession.reward_seconds_granted = wallet_granted_seconds`.
4. **Deferred Beyond Stage 3.2:**
   - Controlled entertainment session HTTP lifecycle (`/api/v1/entertainment-sessions*`) and agent lease HTTP routes (`/api/v1/agent/leases/*`, `unsettled_missing` recovery endpoints) belong to **Stage 3.3**.
   - Device enrollment/revocation and Windows desktop-app enforcement agent belong to **Stages 3.3–3.4** (`FEAT-103`, `ADR-013`).
   - Web dashboard UI (`dashboard/`) belongs to **Stage 3.5** (`FEAT-007`).

---

## 5. Current Authorized Gate

1. **Completed:** Stage 3.2 T6 closeout (`PR #19`), Stage 3.3 architecture baseline (`PR #20`), and Stage 3.3 PR A–H (`PR #21`–`#28`, latest merge `948e5dd`).
2. **Completed (PR H):** T8 — Integration and release gate merged as PR #28 (`948e5dd`), including four end-to-end cross-component tests and the release/security audit.
3. **Current stage:** Stage 3.4 Windows desktop enforcement agent (`FEAT-103`, `ADR-013`) is in progress. Stage 3.5 Web dashboard UI (`FEAT-007`) remains separately gated.
4. **Authorization:** Stage 3.4 implementation is authorized. PR A (#30 @ `e016e4d`), PR B (#31 @ `a7627d1`), and PR C (#32 @ `bfcd979`) are merged. PR D (`GET`/`PUT /api/v1/enforcement-preferences`, `GET /api/v1/agent/enforcement-preferences`, Migration `0010_enforcement_preferences`) is implemented and open for independent review (not merged). PR E (temporary app exclusions), Windows runtime, Stage 3.5, and production release remain separately gated.
5. **Current PR C contract:** 60-second heartbeat cadence; 120-second online threshold; server-owned timestamps; HMAC + persistent nonce replay protection; privacy-minimal health state, pending report count, and active configured target IDs only. `last_seen_at` retains its existing all-authenticated-request meaning; heartbeat freshness uses a separate timestamp.
6. **Workspace Hygiene:** Preserve pre-existing untracked `graphify-out/` and `scripts/` directories.
