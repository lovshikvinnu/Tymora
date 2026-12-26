# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-26  
**Current Development Phase:** Tymora — **Milestone 3 Stage 3.4 Implementation (Backend PR A–E and Batches 01–04 `PRs #36`–`#39` merged; Implementation Batch 05 — Slices N + O implemented and open for review)**
**Latest Merged `main` Commit:** `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb` (`PR #39` Batch 04: Slices L + M — installed app discovery, Authenticode identity, Win32 process monitoring).
**Active Implementation Branch:** `feat/m3-stage-3-4-clock-accounting-pair-no` (created from `main` at `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`). Current batch: **Batch 05 (Slices N + O)** — shared entertainment clock, lease-bound usage accounting, durable report delivery, and graceful exhaustion cutoff (open for independent review, not merged).
**Authorization Boundary:** Milestones 1–2 (`PR #9`), Stage 0 (`PR #11`), Stage 3.1 (`PR #12`), Stage 3.2 (`PRs #14`–`#19`), Stage 3.3 architecture baseline (`PR #20`), **Stage 3.3 PR A–H (`PRs #21`–`#28`, merge `948e5dd`)**, Stage 3.4 architecture (`PR #29`, `70bc581`), **Stage 3.4 backend PR A–E (`PRs #30`–`#34`, merge `b0252d3`)**, **Stage 3.4 Batch 01 (`PR #36`, merge `decd08df`)**, **Stage 3.4 Batch 02 (`PR #37`, merge `f59edd8f`)**, **Stage 3.4 Batch 03 (`PR #38`, merge `4bf72238`)**, and **Stage 3.4 Batch 04 (`PR #39`, merge `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`) are merged into `main`. PR #35 is a separate docs-only reconciliation PR (not modified or merged here). Batch 05 (Slices N + O) is implemented and open for independent review (not merged). Batch 06+ (Named Pipe IPC, installer/updater/Task Scheduler) and Stage 3.5 (Dashboard) remain separately gated.** No GitHub Actions CI is configured; all reported tests ran locally.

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

## 2. Stage 3.4 Implementation Batch 02 — Slices H + I Snapshot (`2026-12-26`, Merged PR #37 at `f59edd8`)

- **Merge:** PR #37 merged into `main` at `f59edd8f8e3721bbf659bc242e5e26b9513e93e3a9cb7fab3d37192d07193d79`.
- **Slice H (DPAPI Credential Custody):** `windows_agent/tymora_agent/security/{dpapi,credential_store}.py` — current-user `CryptProtectData`/`CryptUnprotectData` (`CRYPTPROTECT_UI_FORBIDDEN`, no machine scope, `LocalFree` cleanup, 64 KiB bounds), versioned atomic envelope (`device_credential.bin`, magic `TYMORA-CRED\x00`, outer version `1`, inner 49-byte payload `[version(1) | uuidv4(16) | hmac_secret(32)]`), restrictive NTFS owner-only ACLs, backup-and-rollback transactional replacement preserving the previous credential on post-replace failure, `CredentialRollbackFailedError` preserving `.bak-*` recovery copies when rollback itself fails (with non-secret diagnostic logging, `list_backup_files()`, `leftover_backup_files` metadata, `load_credential()` fail-closed refusal whenever **any** leftover backup exists — whether the primary file is present or missing — and `python -m tymora_agent` startup warning detection), non-secret metadata inspection, explicit owner-authorized deletion, secret-redacted `repr`, and documented Python immutable-`bytes` zeroization limitation.
- **Slice I (Authenticated Backend Client & Heartbeat):** `windows_agent/tymora_agent/network/{errors,hmac_auth,heartbeat,http_client}.py` — stdlib HTTP/HTTPS client (`http.client` + `ssl.create_default_context()`), HTTPS enforced for non-loopback hosts, origin-only base URLs (no path prefix), zero redirects, bounded timeout/response size (1 MiB), strict JSON/content-type validation, exact ADR-018 HMAC-SHA256 signing, D7 single-use enrollment redemption (no `Idempotency-Key`, no HMAC, no retries; unusable HTTP 201 and HTTP 5xx treated as `AmbiguousEnrollmentError`; immediate DPAPI persistence), and privacy-minimal `HeartbeatWorker` component (default `recovering`, 60s cadence, bounded backoff, non-overlapping lock, fail-closed `needs_attention` on auth/revocation errors, `stop(timeout)` returns `bool`). **Note:** `HeartbeatWorker` is a tested standalone component and is **not yet active** in the default `python -m tymora_agent` entrypoint (pending startup reconciliation and enrollment configuration).
- **Merged Baseline Tests (Run #33):** `windows_agent/` `pytest -v` -> **`39 passed in 5.46s`**; `backend/tests` `pytest -q` -> **`577 passed, 1288 warnings in 404.32s (0:06:44)`**; `pip check` clean; `git diff --check` clean.
- **Batch 03 (PR #38, Slices J + K) — Merged at `4bf72238af2b60aac6b5365324855da74eb1da6449e784ff610c82ad6f292b69`:** Ed25519/JCS/cert/KRL/lease verification + `GET /api/v1/agent/state` reconciliation, incl. review fixes (`issued_at`/`expires_at` UTC-instant binding, duplicate-key-rejecting `loads_json_strict()`, and frozen Stage 3.3 command/session/lease cross-field validation). Run #35: `windows_agent/` **`49 passed in 7.41s`**, compat test **`2 passed in 7.22s`**, full `backend/tests` **`579 passed, 1291 warnings in 376.75s (0:06:16)`**, `pip check` clean.
- **Batch 04 (PR #39, Slices L + M) — Merged at `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`:** Installed app discovery/Authenticode identity + Win32 process monitoring foundation, incl. review fixes (`62 passed`, `579 passed` backend, `pip check` clean). Note: post-hash re-stat narrows the TOCTOU race but is not atomic across hashing, signature verification, and process classification.
- **Active Next Batch:** **Batch 05 — Slices N + O** (shared entertainment clock, lease usage accounting, durable report delivery, graceful exhaustion cutoff) implemented on `feat/m3-stage-3-4-clock-accounting-pair-no` (`PR #40`, open for independent re-review, not merged). Run #43 (defensive `OverflowError` guard on `float(max_reconciliation_age_seconds)` for arbitrarily large integers + `10**400`/`-(10**400)` tests): Windows agent suite **`78 passed in 5.11s`**, compat test **`1 passed, 4 warnings in 2.58s`**, `pip check` clean, `git diff --check` clean (last full backend suite Run #39: **`580 passed, 1294 warnings in 219.58s`**; zero backend files changed). Bounded freshness (default `30s`) limits staleness rather than providing instantaneous synchronization — a Pause/Stop command created immediately after reconciliation may remain unseen until the next poll/reconciliation. Automatic Win32 force termination is intentionally fail-closed (`supports_safe_force_termination = False`). No IPC/UI/installer/Task Scheduler/Stage 3.5 added; Batch 06 remains separately gated.
- **Backend changes:** Zero backend production code, API, migration, or contract changes. `ADR-020` remains `proposed`.

### Completed Batch 01 — Slices F + G Snapshot (`2026-12-26`, Local — PR #36 merged at `decd08d`)

- **Slice F (Bootstrap & Lifecycle):** Standalone `windows_agent/tymora_agent/` package (zero imports from `backend.app`, zero third-party runtime dependencies; dev pin `pytest==9.2.0`), explicit `LifecycleMachine` (`NEW -> STARTING -> RUNNING -> STOPPING -> STOPPED | FAILED`), Win32 `ctypes` current-session named mutex (`Local\TymoraEnforcementAgent`) failing closed on errors, secret-free `AgentConfig` (`%LOCALAPPDATA%\Tymora\agent`), rotating bounded privacy-filtered logging (`logs/agent.log`), and minimal `python -m tymora_agent` entrypoint.
- **Slice G (Local Persistence & Recovery Foundation):** Independent stdlib `sqlite3` WAL store (`agent.db`, proposed `ADR-020`, `foreign_keys = ON`, `busy_timeout = 5000`, `synchronous = FULL`, explicit `BEGIN IMMEDIATE`), `PRAGMA user_version` atomic migrations (version `1`, rejects future versions), `integrity_check`/`foreign_key_check`, corrupt-file preservation, exception-safe ACL cleanup before assigning `self._conn`, `agent_metadata` (secret-key CHECK), append-only `recovery_journal` (DB triggers), immutable-payload `report_outbox` (`lease_id` PK, unique `idempotency_key`, DB immutability & no-delete triggers, zero wallet/debt tables), and locale-independent NTFS owner-only ACL enforcement & Win32 security descriptor DACL verification (`GetNamedSecurityInfoW` / `ConvertSidToStringSidW`).
- **Windows Agent Tests:** `windows_agent/` `pytest -v` -> **`21 passed in 1.20s`** (incl. real Win32 named mutex, `MutexCleanupError` release/close failure handling, startup+cleanup double-failure handling, post-migration ACL failure cleanup, real `python -m tymora_agent --once` subprocess exit, header-first bounds-checked ACE parsing, and real Win32 owner-only DACL verification).
- **Backend changes:** Zero changes to backend APIs, migrations, financial services, or Stage 3.3 contracts.

### Completed PR E Verification Snapshot (`2026-12-26`, Local — merged at `b0252d3`)

- **Endpoints & contracts:**
  - Owner read: `GET /api/v1/devices/{device_id}/target-exclusions` (strict browser-only, `Cache-Control: no-store`, `Pragma: no-cache`, strictly read-only — never mutates DB state).
  - Owner create: `POST /api/v1/devices/{device_id}/target-exclusions` (strict browser-only + CSRF `X-Tymora-Request`, required `Idempotency-Key`, strict `extra="forbid"` body `{"target_id": "<uuid>"}`, fixed `1,800s` duration, returns `201` on immediate activation or `202` on `pending_activation`).
  - Owner restore: `POST /api/v1/devices/{device_id}/target-exclusions/{exclusion_id}/restore` (strict browser-only + CSRF `X-Tymora-Request`, required `Idempotency-Key`, strict optional empty body, returns `200` on immediate restore/cancel-pending or `202` on `pending_restoration`).
  - Agent read-only visibility: extended `GET /api/v1/agent/state` (HMAC via `require_authenticated_device`, `Cache-Control: no-store`, `Pragma: no-cache`) with `target_exclusions`, `targets.effective_target_keys`, and `targets.items[].target_id`/`effectively_excluded`. Strictly read-only and device-isolated.
- **Migration:** Added online-only Migration `0011_temporary_target_exclusions` (revises `0010_enforcement_preferences`; Migrations `0007`–`0010` unchanged). Creates `target_temporary_exclusions` and append-only `target_exclusion_audits` (no FK on `target_id`, immutable `target_key`/`target_display_name` snapshots so audit history survives target removal/replacement; `BEFORE UPDATE`/`BEFORE DELETE` SQLite triggers enforce DB-level immutability; operation-scoped non-unique `ix_target_exclusion_audits_op_idempotency` on `(operation, idempotency_key)` paired with `request_hash` and `device_id`/`exclusion_id` checks for post-7-day cache-prune replay/conflict safety; partial unique index on non-terminal `(device_id, target_id)`). Refuses offline mode and refuses downgrade once history exists.
- **Target PUT vs exclusion safe-boundary contract:** Frozen Stage 3.3 `PUT /api/v1/devices/{device_id}/targets` intentionally updates configured targets and appends a new immutable `EnforcementTargetSnapshot` immediately even during an open session with an unsettled lease or unresolved command; already-issued signed leases bind their own immutable `target_snapshot_id` and `target_snapshot_hash` and are never rewritten. Temporary app exclusions remain separately safe-boundary gated per Stage 3.4 §8.2; `expires_at` is the earliest eligibility timestamp and `expiry_elapsed=true` does not mean already restored while `effectively_excluded=true`.
- **Tests (Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`; no GitHub Actions CI configured):**
  - Focused `pytest -q backend/tests/test_migration_0011.py backend/tests/test_target_exclusions.py backend/tests/test_database.py` → **`40 passed, 127 warnings in 40.09s`** (exit `0`).
  - Full backend `pytest -q backend/tests` → **`575 passed, 1285 warnings in 354.40s`** (exit `0`; up from `572`, `+3` new tests; up from PR D's `559`, `+16` total).
  - Temporary-DB Alembic lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) exited `0` (`No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_check=[]`, `table_count=34`, `rev=0011_temporary_target_exclusions`, `triggers=['trg_target_exclusion_audits_no_delete', 'trg_target_exclusion_audits_no_update']`, `ALEMBIC_LIFECYCLE_OK`).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).

### Completed PR D Verification Snapshot (`2026-12-26`, Local)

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

## 3. Current slice under review — PR E: Temporary App Exclusions (open, unmerged)

PR D (`PR #33`, merge commit `53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b`, Migration `0010_enforcement_preferences`) is **merged** into `main`.

PR E (branch `feat/m3-stage-3-4-temporary-app-exclusions`, baseline `53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b`) is **implemented and open for independent review (not merged)**. No further implementation is authorized while PR E remains unmerged.

- Fixed 1,800-second (30-minute) per-device temporary target exclusions preserving `EnforcementTarget.enabled = True`.
- Safe-boundary reconciliation hooks inside `BEGIN IMMEDIATE` in `lease_service.renew_lease`, `lease_service.report_lease`, and `command_service.complete_command`; signed leases and historical snapshots are immutable; read-only GETs never mutate DB state.
- Migration: online-only `0011_temporary_target_exclusions` revising `0010_enforcement_preferences` (Migrations `0007`–`0010` unchanged).
- **Next stage (separately gated, NOT authorized yet):** Windows enforcement agent runtime, Stage 3.5 dashboard, and subsequent slices.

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
4. **Authorization:** Stage 3.4 implementation is authorized. PR A (#30 @ `e016e4d`), PR B (#31 @ `a7627d1`), PR C (#32 @ `bfcd979`), and PR D (#33 @ `53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b`) are merged. PR E (temporary app exclusions, Migration `0011_temporary_target_exclusions`) is implemented and open for independent review (not merged). Windows runtime, Stage 3.5, and production release remain separately gated.
5. **Merged PR C contract (for reference):** 60-second heartbeat cadence; 120-second online threshold; server-owned `last_heartbeat_at`; HMAC + persistent nonce replay protection; privacy-minimal health state, pending report count, and active configured target IDs only (`last_seen_at` retains its all-authenticated-request meaning).
6. **Current PR E status:** PR E is open for independent review (not merged). No further implementation is authorized while PR E remains unmerged; Windows runtime and Stage 3.5 stay separately gated.
7. **Workspace Hygiene:** Preserve pre-existing untracked `graphify-out/` and `scripts/` directories.
