# Tymora Engineering Feature Log

Detailed milestone log of engineering progress, decisions, files touched, migrations, and executed tests.

---

## Milestone 3 Stage 3.4 — Implementation Batch 05: Slices N + O (2026-12-26, open for review)

- **Branch / Baseline:** `feat/m3-stage-3-4-clock-accounting-pair-no` (from merged `main` at `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`, `PR #39`).
- **Slice N (Shared Entertainment Clock & Durable Report Delivery):** Added `windows_agent/tymora_agent/accounting/{clock,outbox_delivery}.py` and extended `BackendHttpClient` with `Idempotency-Key` support + `send_lease_report()` (`POST /api/v1/agent/leases/{lease_id}/report`). Runs one shared monotonic clock gated strictly on `ReconciliationOutcome.status == "reconciled"` with a verified lease, ignores transition-grace idle time, stops on monitor degradation/sleep/discontinuity, caps strictly at `authorized_seconds` and UTC `expires_at`, and persists/delivers immutable `report_outbox` payloads with bounded exponential backoff (zero SQLite migrations, zero wallet/debt tables).
- **Slice O (Graceful Exhaustion & Cutoff):** Added `windows_agent/tymora_agent/enforcement/{preferences,window_actions,cutoff}.py` and `BackendHttpClient.get_enforcement_preferences()` (`GET /api/v1/agent/enforcement-preferences`). Implements strict preference parsing, `ExhaustionController` (`authorized` → `save_warning` → `graceful_close_requested` → `blocked` | `needs_attention`) tracked strictly by `ProcessInstanceKey` with distinct mode contract fields across all 3 UX modes (`authorized_grace_usage_seconds` always `0`, no unapproved OS-level locks), and privacy-safe `Win32WindowActionAdapter` (`WM_CLOSE` on verified live handle, conservative `#32770`/disabled-owner + helper-owned dialog detection via `GW_OWNER`/`related_instances`, zero title reading, and **fail-closed disabled automatic Win32 force termination**).
- **PR #40 Review Corrections (Runs #39–#43):** Fixed active interval accounting at/past UTC lease expiry + explicit `WALL_CLOCK_BACKWARD_JUMP` guards, persisted `CREDENTIAL_UNAVAILABLE` backoff surviving DB restart + explicit audited `requeue_needs_attention_report()` recovery + `4xx` vs `5xx` tests, `ProcessInstanceKey` PID-reuse tracking + `is_same_live_instance()` check before termination, distinct exhaustion-mode contract fields, helper-dialog/fail-closed Win32 force termination, and `apply_verified_lease()` finite-bounded (`OverflowError`-safe `float()` + `math.isfinite()`, rejecting `NaN`/`±inf`/`±10**400`) `state.server_time` freshness (30s bounded-staleness qualification documented) + single-use consumption + mandatory local `expected_device_id` + reconciliation/binding/stale-sequence validation (`78 passed` agent, `1 passed` compat, last full backend Run #39 `580 passed`, `pip check` clean).
- **Out of Scope / Deferred:** Named Pipe IPC, foreground UI, React dashboard / Stage 3.5, installer/updater/uninstaller, Task Scheduler, simultaneous multi-device sessions, browser/domain blocking, and kernel/admin enforcement.

---

## Milestone 3 Stage 3.4 — Implementation Batch 04: Slices L + M (2026-12-26, merged PR #39 at `48832d7`)

- **Branch / Merge:** `feat/m3-stage-3-4-app-discovery-monitoring-pair-lm` (from merged `main` at `4bf72238af2b60aac6b5365324855da74eb1da6449e784ff610c82ad6f292b69`, `PR #38`); **merged** into `main` via `PR #39` at `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb` (Run #37: `62 passed` agent, `579 passed` backend, `pip check` clean). Note: post-hash re-stat narrows the TOCTOU race but is not atomic across hashing, signature verification, and process classification.
- **Slice L (Installed App Discovery & Identity):** Added `windows_agent/tymora_agent/discovery/{paths,authenticode,lnk_parser,identity,catalogue}.py`. Implements pure-Python bounds-checked MS-SHLLINK `.lnk` parsing (zero execution), read-only `winreg` Uninstall scanning (`HKCU`/`HKLM`/`WOW6432Node`), manual executable fallback, Win32 `GetFinalPathNameByHandleW` symlink/junction canonicalization, Authenticode `WinVerifyTrust` + `CryptQueryObject` (`WTD_UI_NONE`, `WTD_CACHE_ONLY_URL_RETRIEVAL`), and versioned `ApplicationIdentity` (`schema_version=1`) detecting replacement, canonical path mismatch, install-identity change, signer change, and signature loss (never filename-only or unsigned publisher trust).
- **Slice M (Windows Process Monitoring Foundation):** Added `windows_agent/tymora_agent/monitoring/{models,win32_process,monitor}.py`. Selected standard-user Win32 `CreateToolhelp32Snapshot` + `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` (`15s` periodic reconciliation) + kernel `WaitForMultipleObjects` on `SYNCHRONIZE` handles for matched target process exit notifications. Enforces PID-reuse-safe `ProcessInstanceKey(pid, creation_filetime_100ns, session_id)`, interactive-session isolation, unrelated child rejection, duplicate/out-of-order event filtering, failure degradation/recovery, and read-only `ActiveAppSnapshot` (multiple processes per app count once; 60s transition grace aid only).
- **Tests & Real Windows Benchmarks (Run #36):** `windows_agent/` `pytest -v` → **`58 passed in 6.80s`**; full `backend/tests` `pytest -q` → **`579 passed, 1291 warnings in 358.58s (0:05:58)`**; `pip check` clean; `git diff --check` clean. Real Windows benchmarks (counts only): process scan `68.29 ms` (`297` procs, `126` accessible, `65.5 KiB` peak); cold app discovery `26.46 s` (`190` entries, `876.1 KiB` peak — on-demand only).
- **Out of Scope / Deferred:** Lease renewal/usage accounting, shared entertainment clock, report outbox delivery, app blocking/termination, Named Pipe IPC, installer/updater/Task Scheduler, and Stage 3.5 dashboard.

---

## Milestone 3 Stage 3.4 — Implementation Batch 03: Slices J + K (2026-12-26, merged PR #38 at `4bf7223`)

- **Branch / Merge:** `feat/m3-stage-3-4-crypto-reconciliation-pair-jk` (from `f59edd8f8e3721bbf659bc242e5e26b9513e93e3a9cb7fab3d37192d07193d79`, `PR #37`); **merged** into `main` via `PR #38` at `4bf72238af2b60aac6b5365324855da74eb1da6449e784ff610c82ad6f292b69`.
- **Slice J (Cryptographic Verification):** Added pinned `cryptography==51.0.1` to `windows_agent/requirements.txt` and added `windows_agent/tymora_agent/security/{jcs,ed25519_verify}.py` (zero backend imports). Implements strict RFC 8785 JCS canonicalization, duplicate-key-free `loads_json_strict()`, `PinnedTrustAnchor` (immutable offline Ed25519 root public key), root-signed online signing certificate verification (`Tymora-SigningCert-v1\n`), root-signed KRL verification with expiry/rollback rejection (`Tymora-KeyRevocation-v1\n`), and signed lease contract verification (`Tymora-Lease-v1\n`) with full identity/session/lease/sequence/entitlement/target-hash/kid/timestamp/validity/revocation checks.
- **Slice K (Backend State Reconciliation):** Added `BackendHttpClient.get_agent_state()` (`GET /api/v1/agent/state`) and `windows_agent/tymora_agent/reconciliation/{models,state_reconciler}.py`. Implements strict `AgentStateResponse` parsing, canonical JCS target snapshot SHA-256 + UTF-16 order + `effective_target_keys` + temporary-exclusion consistency checks, ±60s clock-skew validation, persisted KRL anti-rollback (`last_verified_krl_version`), exact Stage 3.3 command/session/lease cross-field validation, optional signed-lease verification (incl. `issued_at`/`expires_at` UTC-instant binding), append-only `recovery_journal` recording inside `BEGIN IMMEDIATE`, and fail-closed `reconciled` / `recovering` / `needs_attention` outcomes.
- **Merged Baseline Tests (Run #35):** `windows_agent/` `pytest -v` → **`49 passed in 7.41s`**; `backend/tests/test_agent_batch_03_compat.py` → **`2 passed, 4 warnings in 7.22s`**; full `backend/tests` `pytest -q` → **`579 passed, 1291 warnings in 376.75s (0:06:16)`**; `pip check` clean; `git diff --check` clean.
- **Active Next Batch:** **Batch 04 — Slices L + M** (installed application discovery/identity and Windows process monitoring foundation) on `feat/m3-stage-3-4-app-discovery-monitoring-pair-lm`.

---

## Milestone 3 Stage 3.4 — Implementation Batch 02: Slices H + I (2026-12-26, merged PR #37 at `f59edd8`)

- **Branch / Merge:** `feat/m3-stage-3-4-dpapi-auth-client-pair-hi` (from `decd08df02e3cd9b9b37c9525b7638c239cfba87938c14ca17515bea6e023ba1`, `PR #36`); **merged** into `main` via `PR #37` at `f59edd8f8e3721bbf659bc242e5e26b9513e93e3a9cb7fab3d37192d07193d79`.
- **Slice H (DPAPI Credential Custody):** Added `windows_agent/tymora_agent/security/{dpapi,credential_store}.py` with current-user `CryptProtectData`/`CryptUnprotectData` (`CRYPTPROTECT_UI_FORBIDDEN`, no machine scope, `LocalFree` cleanup, 64 KiB bounds), versioned atomic credential envelope (`device_credential.bin`, magic `TYMORA-CRED\x00`, outer version `1`, inner 49-byte payload `[version(1) | uuidv4(16) | hmac_secret(32)]`), restrictive NTFS owner-only ACL enforcement & Win32 verification, backup-and-rollback transactional replacement, `CredentialRollbackFailedError` preserving `.bak-*` recovery copies on rollback failure, fail-closed `load_credential()` refusal whenever any leftover backup exists, `python -m tymora_agent` startup warning detection, non-secret metadata inspection, explicit owner-authorized deletion, secret-redacted `repr`, and documented Python immutable-`bytes` zeroization limitation.
- **Slice I (Authenticated Backend Client & Heartbeat):** Added `windows_agent/tymora_agent/network/{errors,hmac_auth,heartbeat,http_client}.py` using pure Python 3.12 stdlib (`http.client` + `ssl.create_default_context()`), HTTPS enforcement for non-loopback hosts, origin-only base URLs (no path prefix), zero redirects, bounded timeout/response size (1 MiB), strict JSON/content-type validation, exact ADR-018 HMAC-SHA256 signing, D7 single-use enrollment redemption (no `Idempotency-Key`, no HMAC, no retries; unusable HTTP 201 and HTTP 5xx treated as `AmbiguousEnrollmentError`; immediate DPAPI persistence), and privacy-minimal `HeartbeatWorker` component (default `recovering`, 60s cadence, bounded exponential backoff, non-overlapping lock, fail-closed `needs_attention` on auth/revocation errors, `stop(timeout)` returns `bool`). **Not yet wired into default `python -m tymora_agent` entrypoint** (pending startup reconciliation and enrollment configuration).
- **Merged Baseline Tests (Run #33):** `windows_agent/` `pytest -v` → **`39 passed in 5.46s`** (incl. real Win32 DPAPI round-trip, post-replace ACL rollback, rollback-failure backup preservation, fail-closed leftover-backup blocking, ambiguous enrollment errors, `HeartbeatWorker.stop(timeout)` reporting, and real loopback socket tests); `backend/tests` `pytest -q` → **`577 passed, 1288 warnings in 404.32s (0:06:44)`** (incl. `test_agent_batch_02_compat.py`); `pip check` clean; `git diff --check` clean.
- **Active Next Batch:** **Batch 03 — Slices J + K** (Ed25519/JCS/cert/KRL/lease verification and `GET /api/v1/agent/state` reconciliation) on `feat/m3-stage-3-4-crypto-reconciliation-pair-jk`.
- **Out of Scope / Deferred:** Lease renewal/usage accounting, outbox delivery, process discovery/monitoring, app blocking, Named Pipe IPC, notifications, installer, Task Scheduler, and Stage 3.5 dashboard.

---

## Milestone 3 Stage 3.4 — Implementation Batch 01: Slices F + G (2026-12-26, merged PR #36 at `decd08d`)

- **Branch / Baseline:** `feat/m3-stage-3-4-agent-foundation-pair-fg` (from merged `main` at `b0252d351c07370b4a1301fe1984f762ce7e56f4381fbd247d77a4d284f8986c`, `PR #34`).
- **Slice F (Bootstrap & Lifecycle):** Created standalone `windows_agent/tymora_agent/` package (zero `backend.app` imports, zero third-party runtime dependencies; dev pin `pytest==9.2.0`), explicit `LifecycleMachine` (`NEW`, `STARTING`, `RUNNING`, `STOPPING`, `STOPPED`, `FAILED`), Win32 `ctypes` current-session named mutex (`Local\TymoraEnforcementAgent`) failing closed on errors, secret-free `AgentConfig` (`%LOCALAPPDATA%\Tymora\agent`), rotating privacy-filtered logging (`logs/agent.log`), and minimal `python -m tymora_agent` entrypoint.
- **Slice G (Local Persistence & Recovery Foundation):** Added proposed `ADR-020`, independent stdlib `sqlite3` WAL store (`agent.db`, `foreign_keys=ON`, `busy_timeout=5000`, `synchronous=FULL`, explicit `BEGIN IMMEDIATE`), `PRAGMA user_version` atomic migrations (`v1`, rejects future versions), `integrity_check`/`foreign_key_check`, corrupt-file preservation, `agent_metadata` (secret-key CHECK), append-only `recovery_journal` (DB triggers), immutable-payload `report_outbox` (`lease_id` PK, unique `idempotency_key`, DB immutability & no-delete triggers, zero wallet/debt tables), and restrictive current-user NTFS ACLs via `icacls`.
- **Windows Agent Suite (`windows_agent/`):** `pytest -v` → **`20 passed in 1.05s`** (incl. PR #36 review corrections: exception-safe DB init ACL cleanup, `MutexCleanupError` on `ReleaseMutex`/`CloseHandle` failures, startup+cleanup failure isolation preserving original exception, and locale-independent Win32 `GetNamedSecurityInfoW` owner-only DACL enforcement/verification stripping extra explicit ACEs; real Win32 named mutex, real `python -m tymora_agent --once` subprocess exit, and real NTFS owner-only ACL verification).
- **Out of Scope / Deferred:** DPAPI enrollment, backend HTTP/HMAC client, Ed25519 verification, process discovery/monitoring, lease renewal, usage accounting, app blocking, Named Pipe IPC, notifications, dashboard, installer, and Task Scheduler registration.

---

## Milestone 3 Stage 3.3 PR H (T8) — Integration & Release Gate (2026-12-26, merged PR #28 at `948e5dd`)

- **Branch / Baseline:** `feat/m3-stage-3-3-pr-h-integration-release-gate` (from merged `main` at `f91ec9f04f58801e0760f8dc7d00cd85f9cded0b35d6620334d56ac98f9b35f3`, `PR #27`); merged to `main` by PR #28 at `948e5dd`.
- **What Was Implemented (T8 Only — Zero Production Code, Migration, or Dependency Changes):**
  - `backend/tests/test_stage_3_3_integration.py` (`4` end-to-end cross-component tests): exercises complete enrollment → target snapshot → session → `agent/state` → Ed25519+JCS+root-cert lease verification → Pause (`202` + ADR-010 block) → poll/ack/complete → focus → resume → Stop → wallet reconciliation; natural-expiry D2 `INSUFFICIENT_CREDITS` cutoff → HTTP extension quote/confirm → extension lease → Pause-to-Stop supersession → reconciler `recovery_required`/`unsettled_missing` → owner Stop waiver → late report/completion `409` → `+8d` cache prune & permanent replay (`metrics_available: false`); `decommission` final-report grace vs `compromise` hard-block + D7 token inspection + D4 replacement provenance + clean reconciler shutdown before `engine.dispose()`; and 12 strict owner operations (10 paths) + 6 HMAC agent operations route-isolation matrix with `allow_trusted_local_services=True` + scoped `FORBIDDEN_SECRET_KEYS` absence check across `GET /api/v1/agent/state` and the 5 tested owner-facing read responses.
  - Release/security audit checked: zero tracked `.pem`/`.key`/`.db`/`.sqlite`/`.env`/`.pfx`/`.p12` files, inspected `logger.*` call sites for secret material, and exact 33 OpenAPI paths matching frozen contracts.
  - Synchronized stale Stage 3.3 docs across `CURRENT_HANDOFF.md`, `IMPLEMENTATION_STATUS.md`, `TEST_RESULTS.md` (Run #26), `KNOWN_ISSUES.md`, `FEATURE_LOG.md`, `MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md`, `STAGE_3_3_API_ADDENDUM.md`, `STAGE_3_3_DATABASE_ADDENDUM.md`, `STAGE_3_3_SECURITY_ADDENDUM.md`, `ROADMAP.md`, `RELEASE_PLAN.md`, `FEATURE_BACKLOG.md`, `README.md`, `docs/README.md`, and `docs/adr/README.md` + `ADR-014`–`ADR-018` status lines.
- **Tests & Checks Executed (Local, Python `3.12.13`, no GitHub Actions CI):**
  - `pytest -v tests/test_stage_3_3_integration.py` → **`4 passed, 0 failed`** (`9 warnings`, `3.19s`, `exit 0`).
  - `pytest -q` → **`502 passed, 0 failed`** (`754 warnings`, `139.24s`, `exit 0`).
  - `pip check` → `No broken requirements found.` (`exit 0`).
  - Temp-DB Alembic lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) + SQLite checks → `No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_violations=0`, `table_count=29`, `ALEMBIC_LIFECYCLE_OK` (`exit 0`).
- **Deferred / Not Implemented:** Stage 3.4 (Windows enforcement agent), Stage 3.5 (dashboard), CI pipeline, and remote Lovshik Hub TLS deployment.

---

## Milestone 3 Stage 3.3 PR G (T7) — Recovery & Periodic Reconciler (2026-12-25)

- **Branch / Baseline:** `feat/m3-stage-3-3-pr-g-recovery-reconciler` (from merged `main` at `d1e6a2ae4ae80488ada3033f8484e2020f7bad3d9f649e85d862cc6412715f5c`, `PR #26` T6 durable Pause/Stop commands merge).
- **What Was Implemented (T7 Only, Zero New Migrations/Dependencies):**
  - `backend/app/schemas/recovery.py`: Strict Pydantic v2 schemas (`extra="forbid"`, literal boolean `confirm_unknown_usage: true`, trimmed `review_note` 1–1000 chars, trimmed `actor_reference` 1–120 chars defaulting to `"owner"`).
  - `backend/app/services/recovery_service.py`:
    - `waive_lease_recovery()`: Owner-only audited recovery waiver with 7d cache + permanent `lease_recovery_audits` idempotency, D3 explicit `target_action` required for command-less waivers, active-command contradiction `409`, eligibility gate (`expires_at + 10s` grace OR revoked device), wallet reservation release + post-release `wallet_service.materialize_expired_lots()` with zero synthetic report/spend/allocation, extension cancellation without `DebtLot`/`consumed_seconds` mutation (Pause preserves; Stop releases via `debt_service.release_extension_authorization_in_tx()`), open-segment closure using accepted usage only, bound command marked `waived` + `waived` event, and append-only `LeaseRecoveryAudit`.
    - `run_reconciler_tick()` & `reconciler_loop()`: Bounded (`50`/batch) multi-process-safe periodic reconciler (5s interval, read-only SELECT pre-check, no write lock when idle, separate short `BEGIN IMMEDIATE` batches per category, re-validating predicates inside tx). Moves overdue pending (`10s`) and acknowledged (`30s`) commands to `recovery_required` (`deadline_elapsed` event) and overdue active leases (`expires_at + 10s`) to `unsettled_missing` without auto-settlement or session finalization.
    - `run_startup_entertainment_integrity_scan()`: Strictly read-only startup scan checking `PRAGMA foreign_keys`, `PRAGMA foreign_key_check`, 6 named partial unique indexes + 2 `lease_recovery_audits` table-level `UNIQUE` constraints (`PRAGMA index_list`/`index_info`), active session device bindings (revoked correctly-bound device allowed), single unresolved command/lease invariants, command/session/device/lease agreement, timestamp/status consistency, terminal-command unresolved-lease checks, extension auth/debt reconciliation, completed-session active-extension checks, and outstanding lease target snapshot + `signing_key_id` resolvability. Raises `EntertainmentRecoveryIntegrityError` on failure.
  - `backend/app/api/v1/entertainment.py`: Registered `POST /api/v1/entertainment-sessions/{session_id}/recovery/waive` (strict owner/browser CSRF boundary, required `Idempotency-Key`).
  - `backend/app/repositories/enforcement_repository.py` & `backend/app/repositories/entertainment_repository.py`: Added recovery audit CRUD/lookups and bounded overdue command/lease ID selectors.
  - `backend/app/main.py`: Runs `run_startup_entertainment_integrity_scan()` before starting the single `reconciler_loop` background task; on shutdown/error signals `stop_event` and awaits `reconciler_task` cleanly before `engine.dispose()`.
  - `backend/tests/test_recovery_and_reconciler.py` (`74` tests): Auth/CSRF/validation/D3/contradiction/eligibility/late-report tests, wallet waiver release + lot expiry + zero synthetic rows, extension Pause preserve / Stop release, zero-lease `pause`/`stop` command waivers via `session_command_events` returning explicit `null` lease metrics, permanent cross-path DB-unique key ledger (`recovery_waive_permanent` via `uq_idempotency_op_key` surviving `prune_expired_records(+8d)`), fail-closed permanent-claim replay linkage checks (`6` parametrized cases), fail-closed `_build_replay_from_waived_event()` metadata checks (`5` parametrized cases), post-7-day cache-expiry permanent replay returning explicit `null` transient metrics (`metrics_available: false`) with strict exact `target_action` comparison, reconciler deadlines/expired lease/idempotency/late completion, bounded batch, concurrent ticks/waivers, `Barrier(2)` waiver-vs-completion, expiry-vs-late-report, and deadline-vs-ack races, lifespan start/shutdown & startup-failure disposal, and read-only startup integrity scan (valid revoked bound device, valid resumed `pause` waiver audit, retired `signing_key_id` allowed on settled historical lease / rejected on outstanding, and `45` parametrized corruption fixtures incl. NULL bindings, NULL Stage 3.3 lease metadata, `owner_waiver`, `evidence_reconciled`, zero-lease `SessionCommandEvent`, and `recovery_waive_permanent` claim-linkage + format corruption).
  - Updated `test_debt_api.py`, `test_entertainment_sessions.py` route-boundary assertions for `/recovery/waive`, and `test_wallet_fifo_reservations.py` Stage 3.1 read-only wallet fixture with valid Stage 3.3 device/lease metadata and temporary test keys.
- **Tests & Checks Executed (Local, Python `3.12.13`, no GitHub Actions CI):**
  - `pytest -q` → **`498 passed, 0 failed`** (`746 warnings`, `134.03s`, `exit 0`).
  - `pip check` → `No broken requirements found.` (`exit 0`).
  - Temp-DB Alembic lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) + SQLite checks → `No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_violations=0`, `table_count=29`, `ALEMBIC_LIFECYCLE_OK` (`exit 0`).
- **Deferred / Not Implemented:** PR H (integration/release gate), Stage 3.4 (Windows enforcement agent), and Stage 3.5 (dashboard).

---

## Milestone 3 Stage 3.3 PR F (T6) — Durable Pause/Stop Commands (2026-12-24)

- **Branch / Baseline:** `feat/m3-stage-3-3-pr-f-durable-pause-stop` (from merged `main` at `09c2c85e6663892d79cf349fbf7b9dceafdcc1ecd9998c4007f11355739286df`, `PR #25` T5 sequential lease engine merge).
- **What Was Implemented (T6 Only, Zero New Migrations/Dependencies):**
  - `backend/app/schemas/commands.py`: Strict Pydantic v2 schemas (`extra="forbid"`, `StrictInt` rejecting booleans, literal `enforcement_stopped: true`).
  - `backend/app/services/command_service.py`: Owner Pause/Stop command creation (`HTTP 202`, session stays `active` preserving ADR-010, permanent per-session idempotency + `superseded` replay, Pause-to-Stop escalation, Stop cannot be superseded, clean already-paused synchronous Stop `HTTP 200`), read-only at-least-once agent polling (`10s` ack / `30s` completion deadlines, `0.5/1/2/4/5s` retry backoff constants), idempotent acknowledgement, single-transaction atomic completion (implicit ack when unacknowledged, authoritative wallet/debt settlement, open-segment closure using accepted usage only, Pause preserves extension auth / Stop releases via `debt_service.release_extension_authorization_in_tx()`, append-only `session_command_events`, decommission pre-revocation final-report checks).
  - `backend/app/core/agent_auth.py`: Added `require_authenticated_device_for_final_report` (`allow_decommissioned_final_report=True`) used exclusively by `POST /api/v1/agent/commands/{command_id}/complete` while keeping `compromise` hard-blocked.
  - `backend/app/api/v1/agent_commands.py`, `backend/app/api/v1/entertainment.py`, `backend/app/api/v1/router.py`: Registered `POST /api/v1/entertainment-sessions/{session_id}/pause`, `POST /api/v1/entertainment-sessions/{session_id}/stop`, `GET /api/v1/agent/commands/next`, `POST /api/v1/agent/commands/{command_id}/ack`, and `POST /api/v1/agent/commands/{command_id}/complete`.
  - `backend/app/repositories/entertainment_repository.py`: Added command sequence, idempotency-key, device-poll, event sequence, and closed-segment helpers.
  - `backend/app/services/debt_service.py`: Rejects extension confirmation while an unresolved `stop` command exists.
  - `backend/tests/test_session_commands.py` (`7` tests): Owner commands, idempotency, supersession, ADR-010 exclusion, clean paused Stop `200`, read-only polling, device isolation, nonce replay, idempotent/stale ack, zero-lease/wallet-zero/extension completion, Pause preserve vs Stop release, rollback on post-settlement failure, decommission vs compromise revocation, and concurrent Pause/Stop + Stop-vs-renewal serialization.
  - Updated `test_debt_api.py` and `test_entertainment_sessions.py` route-boundary assertions (PR G `/recovery/waive` remains `404`).
- **Tests & Checks Executed (Local, Python `3.12.13`, no GitHub Actions CI):**
  - `pytest -q` → **`422 passed, 0 failed`** (`594 warnings`, `137.98s`, `exit 0`).
  - `pip check` → `No broken requirements found.` (`exit 0`).
  - Temp-DB Alembic lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) + SQLite checks → `ALEMBIC_EXITS=0,0,0,0,0,FK=0`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_check=[]`, `table_count=29`.
- **Deferred / Not Implemented:** PR G (recovery waiver API & periodic background deadline reconciler), PR H (integration/release gate), Stage 3.4 (Windows enforcement agent), and Stage 3.5 (dashboard).

---

## Milestone 3 Stage 3.2 — Debt Accounting, Explicit Extensions & Focus Reward Settlement (`T1`–`T6`) (2026-12-22)

- **Delivered PR History (`T1`–`T5` Merged into `main` up to `7b3a471`):**
  - **T1 (`PR #14` @ `e0dfeba8f1ccf6d6014d4f56f08c5781c7d7513fb8388714c346918dd99a1737`):** Online-only `Migration 0006_debt_accounting_and_extensions` (self-contained downgrade refusals across all 8 durable Stage 3.2 artifact categories, offline `--sql` rejection, `entertainment_session_leases.extension_authorization_id`, `entertainment_lease_reports.settled_debt` constraints, Stage 3.1 partial-index verification) + 6 ORM models (`EntertainmentPolicy`, `EntertainmentExtensionRequest`, `ExtensionAuthorization`, `DebtLot`, `FocusRewardSettlement`, `DebtRepaymentAllocation`) and `test_migration_0006.py` (`19` tests).
  - **T2 (`PR #15` @ `c3f7cf3ddd3a4a8c5c06fdb3eca733fc777d356b0968ac63a20219684e408889`):** `backend/app/services/entertainment_policy_service.py` (`initialize_default_entertainment_policy` defaulting `900s` / `3600s` / `30s` inside `BEGIN IMMEDIATE`), `_lifespan` bootstrap integration in `backend/app/main.py` (clear app state & dispose engine on failure), zero policy HTTP routes (`Q1`), and `test_entertainment_policy.py` (`10` tests).
  - **T3 (`PR #16` @ `8ac3ccede7ffb0e222a3a2e931fbfb931e82a49e90c324f0fb00d75aaf428404`):** `backend/app/repositories/debt_repository.py` + `backend/app/services/debt_service.py` + `get_active_entertainment_policy_or_error` implementing `300s` extension quotes (`projected_debt_and_exposure` cap check vs `resulting_outstanding_debt` repayment estimate), empty `{}` confirmation, cumulative partial-usage authorization accounting (`active`/`consumed`/`released`/`revoked` + `consumed_seconds == SUM(debt_lots.amount_seconds)` fail-closed reconciliation), trusted-clock internal extension lease issuance & `settle_extension_lease_report_in_tx` (with permanent replay past 7d cache pruning and zero debt on `0s` / `unsettled_missing`), fail-closed over-repayment guards, and `test_debt_extensions.py` (`16` tests).
  - **T4 (`PR #17` @ `a0368786b993f805dbafcebdbdccd4a49784302c58e90884c59643a0077df1b5`):** FIFO repayment planner (`plan_fifo_repayment_in_tx` ordered `(created_at ASC, id ASC)`), atomic integration into `focus_service._settle_completion_reward_in_tx()` across both `complete_focus_session()` and `review_focus_session(action="adjust_and_complete")`, durable settlement guard, `POSTGRES_INT32_MAX` overflow atomic `422` rollback, `FocusRewardSettlement` (`0/0/0/0/0` on zero-gross) & append-only `DebtRepaymentAllocation` persistence, `Q5` fields on `FocusSessionRewardOutcomeResponse`, and `test_focus_debt_settlement.py` (`10` base tests).
  - **T5 (`PR #18` @ `7b3a471217df81b22e67087eb11a2961266ba28fd12d6393348e392dafcc1629`):** `backend/app/schemas/debt.py`, `backend/app/api/v1/extensions.py` (`POST /api/v1/extension-requests` & `POST /api/v1/extension-requests/{request_id}/confirm`), `backend/app/api/v1/debt.py` (strictly read-only `GET /api/v1/debt` & signed `+`/`-` `GET /api/v1/debt/transactions` union query omitting `idempotency_key`), `router.py` registration, and `test_debt_api.py` (`5` tests).
  - **T6 (`docs/m3-stage-3-2-t6-closeout`, Pending Review):** Added `TestT6FocusDebtConcurrencyAndIntegration` (`threading.Barrier(4)` / `Barrier(2)` competing completion & authorization-release serialization + full Stage 3.2 HTTP quote -> confirm -> debt -> focus complete -> GET debt E2E test) in `backend/tests/test_focus_debt_settlement.py` and synchronized all Stage 3.2 project documentation with zero production runtime/schema changes.
- **Tests & Checks Executed (Local, `T6`):**
  - Focused Stage 3.2 suites (`test_migration_0006`, `test_entertainment_policy`, `test_debt_extensions`, `test_focus_debt_settlement`, `test_debt_api`) → **62 passed, 0 failed** (`135` expected non-blocking warnings) in `23.40s`.
  - Complete backend suite (`pytest -v`) → **324 passed, 0 failed** (`433` expected non-blocking warnings) in `71.74s`.
  - `pip check` → `No broken requirements found.` (`exit 0`).
  - Temporary SQLite DB Alembic lifecycle (`upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check`) → `No new upgrade operations detected.` (`exit 0`), `0006_debt_accounting_and_extensions (head)`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_check=[]`.
- **Disposition / Next Gate:** Closeout PR for `T6` is open for independent review (do not merge before review). Stage 3.3 (Controlled Entertainment Session Lifecycle & Agent Leases), Stage 3.4 (Windows Enforcement Agent), and Stage 3.5 (Dashboard) remain unimplemented and gated on separate architecture/planning review.

---

## Milestone 3 Stage 3.1 Closeout & Stage 3.2 Architecture Planning (2026-12-21)

- **Branch / Scope:** `docs/010-milestone3-stage2-architecture-and-closeout` (branched from `main` at `ebeda64d523b1c5700c0d8f4cf1680477d2cb8a5aebb6cacb9320f926e5c24b8`, documentation-only).
- **Closeout Synchronization:** Recorded `PR #12` merge (`ebeda64d523b1c5700c0d8f4cf1680477d2cb8a5aebb6cacb9320f926e5c24b8`), `262` passing local backend tests (explicitly noting no GitHub Actions CI is configured), and gated Stages 3.2–3.5 across `CURRENT_HANDOFF.md`, `ROADMAP.md`, `RELEASE_PLAN.md`, `FEATURE_BACKLOG.md`, `IMPLEMENTATION_STATUS.md`, `DATABASE.md`, `API_SPEC.md`, `FEATURE_LOG.md`, `CHANGELOG.md`, `TEST_PLAN.md`, and `KNOWN_ISSUES.md`.
- **Stage 3.2 Architecture & Plan (PR `#13` Review `6442497009` + Final Invariant/Retry Clarifications):** Updated [MILESTONE_3_STAGE_2_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_2_ARCHITECTURE.md) specifying mutually exclusive `active`/`consumed`/`released`/`revoked` constraints with `revocation_reason`, fail-closed cumulative-usage (`consumed_seconds == SUM(debt_lots.amount_seconds)`) reconciliation preserving audit evidence without fabrication or public Stage 3.2 recovery endpoints, durable `FocusRewardSettlement` retry protection across `/complete` & `/review` (including `0/0/0/0/0` settlements), strictly service-internal extension lease primitives, `300s` TTL / `{}` confirm / resulting-debt quote semantics, owner-reviewed design recommendations `Q1`–`Q5` (distinct from implementation authorization), `POSTGRES_INT32_MAX` reward overflow atomic rejection, and full `Migration 0006` downgrade safeguards across every durable Stage 3.2 artifact. No Stage 3.2+ code, migration, or tests implemented yet.

---

## Milestone 3 Stage 3.1 — Wallet FIFO Spending, Credit-Lot Reservations & Reservation-Aware Expiry (`FEAT-005`) (2026-12-21)

- **Branch:** `m3/stage-3-1-wallet-fifo-reservations` (branched from `main` at `0da86a59a0280d90790ca26d7e1322fedde0fd2c16523032416a3e474ea748c5`)
- **Objective:** Implement FIFO wallet spending, reservation-aware credit accounting, overdue-reservation expiry handling, `S + A + O_unreserved` cap headroom enforcement, durable zero-use lease settlement, `Migration 0005`, and strictly read-only `GET /api/v1/wallet` reservation fields per accepted `ADR-011` and owner-approved Stage 3.1 design decisions.
- **What Was Implemented:**
  - `backend/app/models/entertainment.py`, `backend/app/models/wallet.py`, `backend/app/models/__init__.py`: Added `EntertainmentSessionLease`, `CreditLotReservation` (`reserved_seconds`, `consumed_seconds`, `released_seconds`, `status IN ('active', 'consumed', 'partially_consumed', 'released')`, `resolved_at`, plus `CHECK` constraints enforcing `0/0/NULL` when active and `consumed + released = reserved` when resolved), `EntertainmentLeaseReport` (`settled_spend` vs `settled_zero` consistency `CHECK` and durable idempotency), and nullable `WalletTransaction.entertainment_lease_id` + partial unique index `uq_wallet_tx_entertainment_lease` (`WHERE entertainment_lease_id IS NOT NULL`) replacing `uq_wallet_tx_entertainment_session`. Deferred `device_id` (`enforcement_devices`), `extension_authorization_id` (`extension_authorizations`), and debt tables to Stages 3.2–3.3.
  - `backend/migrations/versions/0005_wallet_fifo_and_lease_reservations.py`: Implemented self-contained online-only Migration `0005` with preflight validation of historical wallet records, offline `--sql` guard on both `upgrade()` and `downgrade()`, safe non-destructive `downgrade()` refusing to run if any lease, reservation (active or resolved), report, lease-linked transaction, or multi-spend session exists, and strict preflight/post-rebuild verification + restoration of `uq_wallet_tx_focus_session`, `uq_wallet_tx_idempotency`, and `uq_wallet_tx_entertainment_lease` / legacy `uq_wallet_tx_entertainment_session` (checking target table, `unique=True`, exact columns and column order, and normalized `WHERE` predicates for both upgrade and downgrade).
  - `backend/app/repositories/wallet_repository.py` & `backend/app/services/wallet_service.py`: Added non-committing reservation/lease/report queries and atomic `BEGIN IMMEDIATE` service operations: `reserve_credits_for_lease[_in_tx]` (resolving a single trusted server timestamp via `_resolve_trusted_lease_issuance_time()` using module `utc_now` without caller-supplied issuance/expiry timestamps, FIFO `(expires_at ASC, created_at ASC, id ASC)`, idempotent replay/`409` conflict, exact `authorized_seconds == SUM(reserved_seconds)`, strict rejection without clamping when requested duration crosses earliest reserved lot expiry, fail-closed `LEASE_UNRECONCILED`), `settle_lease_reservation[_in_tx]` (private FIFO `_allocate_and_consume_reserved_lots`, durable `0s` `EntertainmentLeaseReport` receipts without spend rows, post-settlement overdue expiry materialization, `reported_active_seconds <= authorized_seconds`), `mark_lease_unsettled_missing[_in_tx]` (transitions `active -> unsettled_missing` without releasing credits and without adding cancellation shortcuts), `reconcile_wallet_state` (`spendable_unexpired + active_reserved + overdue_unreserved == total_lot_remaining == ledger`), and owner-approved `S + A + O_unreserved` cap headroom in `earn_credits_in_tx`. Updated `materialize_expired_lots` to skip lots with active reservations until settlement or audited recovery.
  - `backend/app/schemas/wallet.py`: Updated `WalletSummaryResponse` (`available_balance_seconds`, `reserved_balance_seconds`, `max_balance_seconds`, `active_lots`, `as_of`) and `CreditLotResponse` (`reserved_seconds`, `spendable_seconds`) while omitting `overdue_unmaterialized_seconds` from HTTP responses and keeping `GET /api/v1/wallet` strictly read-only.
  - Tests: Added `backend/tests/test_wallet_fifo_reservations.py` (`12` tests covering multi-lot FIFO, tie-breaking, exact/crossing expiry boundaries, trusted clock enforcement rejecting backdated `issued_at` and single-read consistency across lot eligibility/expiry/lease creation, `threading.Barrier(4)` concurrent reservation & settlement serialization, reservation/`0s`-settlement idempotency surviving 7-day cache pruning, overdue `100s`/`30s` cases `0s`/`20s`/`30s`/`unsettled_missing` + late report, `S + A + O_unreserved` cap headroom blocking artificial headroom, and read-only `GET /api/v1/wallet` snapshots), updated `test_wallet.py` (`32` tests), and expanded `test_database.py` (`24` tests including `Migration 0005` upgrade/downgrade/refusal/mismatched-partial-index rejection/offline/preflight/runtime constraint checks).
- **Tests & Checks Executed (Local):**
  - Focused Stage 3.1 + wallet + DB suites → **68 passed, 0 failed** (`141` expected non-blocking warnings) in `34.69s`.
  - Full `pytest -v` → **262 passed, 0 failed** (`305` expected non-blocking warnings) in `68.00s`.
  - `pip check` → `No broken requirements found.` (`exit 0`).
  - Temporary SQLite DB Alembic lifecycle (`upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check`) → `No new upgrade operations detected.` (`exit 0`), `journal_mode=wal`, `foreign_keys=1`, `fk_check=[]`.
- **Disposition / Remaining Work:** Merged into `main` via `PR #12` (`ebeda64d523b1c5700c0d8f4cf1680477d2cb8a5aebb6cacb9320f926e5c24b8`; no GitHub Actions CI configured — all `262` passing tests ran locally). Next gate is independent review and owner authorization of Stage 3.2 (Debt Accounting & Reward Settlement); Stages 3.2 onwards remain unimplemented and gated.

---

## Milestone 3 Stage 0 — Accepted Architecture Decisions & Documentation Alignment (2026-12-20)

- **Branch / PR:** `docs/009-milestone3-stage0-architecture-review` · Merged PR [#11](https://github.com/lovshikvinnu/Tymora/pull/11) (`0da86a59a0280d90790ca26d7e1322fedde0fd2c16523032416a3e474ea748c5`).
- **Baseline:** `main` at `26d3c332c91103ffa7adf79b2726203ff6e7ac654f5b2198b68e00b1f279eaf1`.
- **Owner decisions:** The repository owner approved M3-Q1 through M3-Q8 and their recommended defaults: explicit extension only; debt created for actual confirmed extension use; FIFO productive repayment; no debt expiry; automatic cutoff; last-valid-lease outage behavior; Windows desktop apps first; 900s per-extension / 3,600s outstanding debt caps; 48-hour credit-lot expiry; least-privilege user-space agent.
- **Architecture records:** Added accepted ADR-011 (server-authoritative entitlements and automatic cutoff), ADR-012 (explicit extensions and separate debt accounting), and ADR-013 (Windows enforcement agent, device authentication, and failure boundaries). Marked ADR-005 and ADR-007 superseded with historical notes; existing v0.1 implementation and ADR-010 remain intact.
- **Normative docs aligned:** Updated `README.md`, `docs/README.md`, product vision, roadmap, release plan, requirements, API contract, database target schema, architecture/components/data-flow/system-overview/security docs, engineering setup/deployment/testing-strategy guides, feature backlog, implementation status, test plan, changelog, known issues, and current engineering handoff. The Stage 0 review now records owner approval.
- **Key technical rules:** Sequential leases are capped at 30s initially; normal leases reserve FIFO credit lots and may not cross the applicable 48-hour lot-expiry boundary; each positive lease report creates one per-lease FIFO spend transaction (multiple spend rows per entertainment session are permitted via the planned M3 schema migration); missing reports block new authorization until audited recovery and never become debt; debt is separate from wallet and repaid oldest-first from gross focus rewards before wallet cap handling.
- **Implementation / tests:** Documentation and architecture only. No application code, Alembic migration, dashboard, Windows agent, or Milestone 3 tests have been implemented or run yet.
- **Disposition:** Stage 0 architecture acceptance was recorded on `2026-12-20`, and owner Milestone 3 implementation authorization was subsequently given on `2026-12-21`. Draft PR #11 is documentation-only and must still be merged into `main`. Stage 3.1 is authorized to begin after PR #11 merges; Stages 3.2 onwards remain subject to stage-by-stage review and authorization.


## Milestone 2 Stage 6 — Integration, Regression Hardening & Release-Readiness Synchronization (2026-12-19)

- **Branch:** `test/007-milestone2-stage6-integration` (branched from `main` at `2868078526ff793600fdff1316bd882114721c69b5a7687644c0436e25b9b394`)
- **Objective:** Complete Milestone 2 cross-stage HTTP/lifespan/SQLite integration verification, full temporary-DB Alembic lifecycle and pragma verification, full backend regression, and documentation synchronization (integrating the accepted Stage 5 architecture decision record and historical handoff into `main`, then closing superseded PR `#7`).
- **What Was Implemented:**
  - `backend/tests/test_milestone2_integration.py`: Added 6 end-to-end HTTP + FastAPI lifespan + SQLite integration tests covering:
    1. Focus → Reward → Wallet lifecycle with `Idempotency-Key` replay/`409` conflict, paused interval exclusion, and strictly read-only `GET /wallet`, `GET /wallet/transactions`, and `GET /sessions/current` (verified via full-table DB snapshots).
    2. Mid-session `PUT /api/v1/policy` reassignment of active/paused sessions with monotonic `focus_session_policy_audits`, cap-clamped completion under new policy, and `Q2` cap reduction below live balance without confiscating existing credits.
    3. Multi-boot FastAPI lifespan startup recovery (`active` → `needs_review` with `server_restart_open_segment`), policy reassignment while `needs_review`, audited `/review` (`adjust_and_complete` and `discard_session` with mandatory `review_note`, zero reward, and zero wallet/lot writes), post-7d cache-expiry terminal state protection (`409 INVALID_STATE_TRANSITION`), and `paused` preservation across server restart (`ADR-008`).
    4. Multi-lot wallet expiry materialization (`materialize_expired_lots`), read-only `GET /wallet` excluding overdue unmaterialized lots, and time-aware ledger reconciliation distinguishing ledger balance, spendable unexpired balance (`expires_at > now_utc`), and overdue-unmaterialized gaps (`spendable + overdue == ledger_sum`).
    5. `ADR-010` mutual exclusion blocking focus `start` and `resume` (`409 CONFLICTING_ACTIVE_SESSION`) when an active `EntertainmentSession` exists (closing completed `EntertainmentSessionSegment` rows cleanly).
    6. Localhost security & CSRF middleware verification (`INVALID_HOST`, `CSRF_FAILED`, `ORIGIN_NOT_ALLOWED`, `LOCAL_SERVICE_NOT_ENABLED`) across all 7 Milestone 2 mutation routes (`PUT /api/v1/policy`, `POST /api/v1/sessions`, `/pause`, `/resume`, `/complete`, `/cancel`, `/review`) with zero DB mutation.
  - Documentation synchronization across `CURRENT_HANDOFF.md`, `IMPLEMENTATION_STATUS.md`, `FEATURE_BACKLOG.md`, `FEATURE_LOG.md`, `CHANGELOG.md`, `TEST_PLAN.md`, `TEST_RESULTS.md`, and `KNOWN_ISSUES.md` (correcting stale PR `#8` / Stage 6 references, adding the accepted Stage 5 architecture decision record, and closing PR `#7` after its documentation was integrated).
- **Tests & Checks Executed (Local):**
  - `pytest -v tests/test_milestone2_integration.py` → **6 passed, 0 failed** (`13` expected warnings) in `8.24s`.
  - Full `pytest -v` → **245 passed, 0 failed** (`271` expected non-blocking warnings) in `40.56s`.
  - `pip check` → `No broken requirements found.` (`exit 0`).
  - Temporary SQLite DB Alembic lifecycle: `upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check` (`No new upgrade operations detected.`, `exit 0`), plus runtime check confirming `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, and `foreign_key_check=[]`.
- **Disposition / Remaining Work:** PR `#9` was merged into `main` at `dd6355fc88ddc7703eaee49581aa86d22c387a008c3d81ba75760483fd9eeb57`. The accepted Stage 5 architecture record and archived pre-Stage-5 handoff are integrated into `main`; superseded PR `#7` is closed. Milestone 2 is complete; next work is Milestone 3 scope planning, with implementation authorization still pending.

---

## Milestone 2 Stage 5 — Focus Session Lifecycle, Recovery & Persisted Duration Bounds (`FEAT-003`) (2026-12-19)

- **Branch:** `feat/006-milestone2-stage5-focus-lifecycle` (branched from `main` at `b0b391235336fda78ff0d05a2827c1c33d757ccbbada7b934f9f45e4c85ba8a3`)
- **Objective:** Implement manual focus session lifecycle endpoints (`/api/v1/sessions*`), startup recovery & `FocusRecoveryIntegrityError` invariant checks in FastAPI `_lifespan`, 4-hour (`> 14,400`s) Commit-Before-409 recovery guard across `pause`/`complete`/`cancel`, `ADR-010` mutual exclusion inside `BEGIN IMMEDIATE`, atomic `reward_service` + `wallet_service` + 7-day idempotency integration closing zero-credit post-7d replay gaps, and `Migration 0004_focus_persisted_duration_bounds` following owner-approved Stage 5 architecture (`Q1`–`Q6`).
- **What Was Implemented:**
  - `backend/app/models/focus.py` & `backend/migrations/versions/0004_focus_persisted_duration_bounds.py`: Added 4 portable `<= POSTGRES_INT32_MAX` `CheckConstraint`s across `FocusSession.total_active_seconds`, non-`NULL` `FocusSessionSegment.duration_seconds` (`NULL` preserved for open segments), `FocusSessionReviewAudit.raw_elapsed_seconds`, and `FocusSessionReviewAudit.approved_active_seconds`; implemented online-only Migration `0004` embedding frozen `_FROZEN_INT32_MAX = 2147483647`, historical preflight across all 3 tables, offline `--sql` guard, and explicit restoration of `uq_focus_sessions_single_open` and `uq_focus_segment_single_open` partial unique indexes across SQLite batch rebuilds.
  - `backend/app/core/exceptions.py`: Extracted shared `to_json_safe_error_data()` into `error_envelope()` so both `TymoraError` and `RequestValidationError` handlers safely serialize nested `BaseException` values (also applied in `focus_service.py` `_validate_start_request` and `_validate_review_request`).
  - `backend/app/schemas/focus.py`, `backend/app/repositories/focus_repository.py`, `backend/app/services/focus_service.py`: Added strict schemas (`2,000`-char `notes`, `1,000`-char `review_note`, `StrictInt`/`StrictStr`, `extra="forbid"`, `UtcDateTime`), non-committing repository queries, and transaction-owning `focus_service` implementing `Q1`–`Q6`, Commit-Before-409 outcome pattern, valid-segment cumulative overflow rollback (`422 VALIDATION_ERROR`), bounded recovery baselines on extreme jumps, `ADR-010` entertainment conflict checks, startup recovery, and strictly read-only GETs.
  - `backend/app/api/v1/sessions.py`, `backend/app/api/v1/router.py`, `backend/app/main.py`: Registered `/sessions/current` strictly before `/sessions/{session_id}`, mounted all 9 focus endpoints, and integrated `recover_interrupted_focus_sessions(engine)` into `_lifespan` after `initialize_default_policy(engine)`.
  - Tests: Added `backend/tests/test_focus_sessions.py` (`29` tests), extended `backend/tests/test_database.py` (`19` tests including `Migration 0004` upgrade/downgrade/offline/preflight), and updated `test_policy.py::test_identical_policy_submission_is_zero_write_noop` to seed `"paused"` across lifespan restart per `ADR-008`.
- **Tests & Checks Executed (Local):** Latest PR `#8` verification: `pytest -v tests/test_focus_sessions.py` → **29 passed** (`59` expected warnings, `4.35s`); full `pytest -v` → **239 passed, 0 failed** (`259` expected warnings) in `14.62s`; `pip check` → `No broken requirements found.`; temporary-DB Alembic `upgrade head` & `check` → `No new upgrade operations detected.` (`exit 0`; prior Run #13 verified `downgrade -1` and re-`upgrade head`).
- **Disposition:** Stage 5 implementation merged via PR `#8` at `2868078526ff793600fdff1316bd882114721c69b5a7687644c0436e25b9b394`. Its accepted architecture specification is now preserved in `docs/planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md`; the former documentation proposal PR `#7` was closed after this record was integrated. Stage 6 integration/regression hardening merged separately via PR `#9`.

---

## Milestone 2 Stage 4 — Reward Calculation Engine, Policy Config APIs & Reassignment Audit (`FEAT-004`) (2026-12-19)

- **Branch:** `feat/005-milestone2-stage4-reward-policy` (branched from `main` at `16a7a43dad0b7b017bbd9048682f2ec59a0d508f8ca114b1fb2fa8ef100deba2`)
- **Objective:** Implement the pure integer reward calculation engine (`FEAT-004`), versioned `GET`/`PUT /api/v1/policy` endpoints, owner-approved immediate non-terminal focus session policy reassignment (`Q1`), wallet cap reduction without touching existing credits (`Q2`), identical-policy zero-write no-op (`Q3`), append-only monotonic `focus_session_policy_audits` (`Q4`), portable signed 32-bit policy integer bounds (`POSTGRES_INT32_MAX`), and self-contained online-only Alembic Migration `0003`.
- **What Was Implemented:**
  - `backend/app/core/constants.py`: Defined single shared runtime constant `POSTGRES_INT32_MAX = 2_147_483_647`.
  - `backend/app/models/policy.py`, `backend/app/models/focus.py`, `backend/app/models/__init__.py`: Added 5 portable upper-bound `CheckConstraint`s (`<= POSTGRES_INT32_MAX`) to `RewardPolicy` while preserving `uq_reward_policies_single_active` (`WHERE is_active = 1`); added `FocusSessionPolicyAudit` (`focus_session_policy_audits`) with `sequence_number >= 1`, `UNIQUE (focus_session_id, sequence_number)`, `previous_policy_id != new_policy_id`, `length(trim(reason)) >= 1`, FK deletion protection, and `FocusSession.policy_audits` (`cascade="save-update, merge"`, `order_by="FocusSessionPolicyAudit.sequence_number"`).
  - `backend/migrations/versions/0003_focus_policy_reassignment_audit.py`: Created online-only Migration `0003` embedding its own frozen `_FROZEN_INT32_MAX = 2147483647` bound (no runtime constant imports), pre-validating historical `reward_policies` rows before applying batch upper-bound constraints, creating `focus_session_policy_audits`, preserving `uq_reward_policies_single_active`, and supporting reversible `downgrade()`.
  - `backend/app/services/reward_service.py`: Implemented ORM/SQLAlchemy-free frozen `RewardPolicyRules`, `RewardCalculationResult`, and deterministic `calculate_reward(total_active_seconds, policy_rules)` using exact floor division `(total_active_seconds * earn_ratio_numerator) // earn_ratio_denominator` above `min_earning_interval_seconds`, accepting arbitrary non-negative Python `int`s for `total_active_seconds`, enforcing `1..POSTGRES_INT32_MAX` on policy rules, and rejecting booleans/floats/strings/negatives.
  - `backend/app/schemas/common.py`, `backend/app/schemas/wallet.py`, `backend/app/schemas/policy.py`: Extracted shared `UtcDateTime` into `common.py`; added `PolicyResponse` and `PolicyUpdateRequest` (`StrictInt`, lower/`POSTGRES_INT32_MAX` bounds, `extra="forbid"`).
  - `backend/app/repositories/policy_repository.py`, `backend/app/services/policy_service.py`, `backend/app/api/v1/policy.py`, `backend/app/api/v1/router.py`: Implemented non-committing policy/reassignment/audit repository methods; `get_active_policy_or_error` / `get_active_policy_summary` (`500 INTERNAL_ERROR` + error log on 0 or >1 active policies, strictly read-only); `update_active_policy` (pre-transaction validation prior to `immediate_transaction`, Q3 identical zero-write no-op, atomic deactivation + new policy creation + immediate reassignment of `active`/`paused`/`needs_review` sessions + per-session `MAX(sequence_number) + 1` audit creation); and registered `GET`/`PUT /api/v1/policy` preserving localhost security & CSRF checks.
  - Tests: Added `backend/tests/test_reward_engine.py` (`40` tests), `backend/tests/test_policy.py` (`34` tests including `threading.Barrier(4)` concurrency & rollback), and expanded `backend/tests/test_database.py` (`16` tests covering Migration `0003` upgrade/downgrade/re-upgrade, historical preflight failure rollback, offline rejection, FK protection, and `uq_focus_policy_audit_session_seq`).
- **Tests & Checks Executed (Local):** `pytest -v tests/test_reward_engine.py` → **40 passed** (`0.29s`); `pytest -v tests/test_policy.py` → **34 passed** (`69` expected warnings, `3.30s`); `pytest -v tests/test_database.py` → **16 passed** (`36` expected warnings, `1.57s`); full `pytest -v` → **207 passed, 0 failed** (`195` expected warnings) in `8.93s`; `pip check` → `No broken requirements found.`; temporary-DB Alembic `upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `No new upgrade operations detected.` (`exit 0`).
- **Remaining Work:** Open Stage 4 PR into `main` (unmerged) for architecture review; await Stage 5 authorization (`FEAT-003` focus session lifecycle + persisted duration bounds).

---

## Milestone 2 Stage 3 — PR #4 Architecture Review Corrections (2026-12-19)

- **Branch:** `feat/004-milestone2-stage3-wallet-ledger` (updating PR `#4` without creating a new PR or starting Stage 4)
- **What Was Corrected:**
  - `backend/app/core/ids.py` & `backend/app/services/idempotency_service.py`: Added shared `parse_uuidv4()` helper reusing `parse_uuid()` and reused it in `validate_idempotency_key()` to avoid duplicate UUIDv4 parsing logic.
  - `backend/app/services/wallet_service.py`: Validated `focus_session_id` and `policy_id` with `parse_uuidv4()` at the entry of `earn_credits_in_tx()` before any DB access (raising `422 VALIDATION_ERROR` on malformed/non-v4 inputs while preserving `404` for nonexistent valid UUIDv4s). Updated `EarnCreditsResult` so permanent ledger-only replays (`replayed=True`) return `credited_seconds` from the persisted `WalletTransaction` and `requested_reward_seconds=None`, `forfeited_seconds=None` rather than reconstructing contradictory values from retried inputs.
  - `backend/app/schemas/wallet.py`: Removed redundant `status` field from `CreditLotResponse` (retaining `CreditLot.status` internally and in the database).
  - `backend/tests/test_wallet.py`: Added `10` parameterized malformed/non-v4 UUIDv4 validation tests proving zero DB access, updated permanent replay regression test to pass a changed `requested_reward_seconds` after 7-day cache pruning and verify `None` for unknown original requested/forfeited amounts, and verified `status` is absent from `GET /api/v1/wallet` `active_lots` payloads.
  - Docs: Explicitly documented the positive-earning-only permanent ledger boundary, zero-credit 7-day cache dependency + Stage 5 terminal completion requirement, ledger-only replay contract, and `CreditLotResponse` shape across `API_SPEC.md`, `DATABASE.md`, `KNOWN_ISSUES.md`, `FEATURE_LOG.md`, `CHANGELOG.md`, `TEST_PLAN.md`, `TEST_RESULTS.md`, and `CURRENT_HANDOFF.md`.
- **Tests & Checks Executed:** Local `pytest -v` → **129 passed, 0 failed** (`117` expected warnings) in `5.40s` (`test_wallet.py`: `31` passed); `pip check` → `No broken requirements found.`; Alembic `upgrade head` + `check` on temporary SQLite DB → `No new upgrade operations detected.` (`exit 0`, no schema migration added).

---

## Milestone 2 Stage 3 — Wallet Ledger, Earning, Expiry Materialization & Read-Only Wallet APIs (2026-12-19)

- **Branch:** `feat/004-milestone2-stage3-wallet-ledger` (branched from `main` at `e14a5dc9f8a1d25c8edfeb63e776c30ea14ca957bcf822098604555cfc1bbf77`)
- **Objective:** Implement wallet repositories, write-path overdue lot expiry materialization, atomic earning service with permanent ledger idempotency and policy provenance, and strictly read-only `GET /api/v1/wallet` and `GET /api/v1/wallet/transactions` endpoints without starting Stage 4+ work.
- **What Was Implemented:**
  - `backend/app/core/time.py`, `backend/app/core/exceptions.py`, `backend/app/repositories/policy_repository.py`, `backend/app/services/idempotency_service.py`: Added shared `coerce_utc`, `ValidationError` (`422`), `InternalError` (`500`), and `get_policy_by_id`.
  - `backend/app/repositories/wallet_repository.py`: Implemented non-committing SQLAlchemy 2.x queries for `WalletTransaction`, `CreditLot`, and `WalletAllocation` (create/flush, lookup by focus session / `(transaction_type, idempotency_key)` / earn transaction, overdue vs available active lots, pagination with `created_at DESC, id DESC`, counts, ledger & available balance sums, and expiry updates).
  - `backend/app/services/wallet_service.py`: Implemented `materialize_expired_lots(session, now_utc=...)` (inserting negative `expire` tx at `lot.expires_at` + positive `WalletAllocation` at materialization time, zeroing/expiring overdue lots, marking zero-remaining overdue lots expired without zero-value entries), `earn_credits_in_tx` / `earn_credits` (inside `BEGIN IMMEDIATE` validating non-negative non-boolean integers, verifying `focus_session.policy_id == policy_id`, checking permanent earning idempotency before expiry materialization, enforcing policy cap, omitting ledger/lot rows on zero-credit results, and selectively translating only `uq_wallet_tx_focus_session` / `uq_wallet_tx_idempotency` `IntegrityError`s), and strictly read-only `get_wallet_summary` (`500 INTERNAL_ERROR` if active policy missing/corrupted) and `list_wallet_transactions`.
  - `backend/app/schemas/wallet.py`, `backend/app/api/v1/wallet.py`, `backend/app/api/v1/router.py`: Added UTC-serialized Pydantic schemas (omitting `idempotency_key`) and registered `GET /api/v1/wallet` and `GET /api/v1/wallet/transactions`.
  - Tests: Added `backend/tests/test_wallet.py` (`21` tests covering earning, cap clamping, zero-credit omission, negative/bool rejection, policy provenance, permanent idempotency across 7-day cache pruning, `threading.Barrier(4)` concurrent earn & expiry tests, selective `IntegrityError` translation, expiry boundaries & partial/zero-remaining lots, accounting reconciliation, strictly read-only GET guarantees, `500 INTERNAL_ERROR` on missing active policy, and security middleware protection).
- **Tests & Checks Executed:** `pytest -v` → **119 passed, 0 failed** (`97` expected deprecation/reflection warnings) in `5.55s`; `pip check` → `No broken requirements found.`; Alembic `upgrade head` + `check` → `No new upgrade operations detected.` (`exit 0`).
- **Remaining Work:** Await Stage 3 PR review, then proceed to Stage 4 (reward calculation engine and `GET`/`PUT /api/v1/policy`).

---

## Milestone 2 Stage 2 — Application Lifecycle, Database Dependencies, Policy Bootstrap & Idempotency Infrastructure (2026-12-19)

- **Branch:** `feat/003-milestone2-stage2-app-lifecycle-idempotency` (branched from `main` at `3843e94088aa3591a1d0a719d9c923c96a6d4e096664eb4b31388de59032bf29`)
- **Objective:** Implement FastAPI `lifespan`, `app.state`-backed database dependencies, atomic default `RewardPolicy` startup bootstrap, and reusable transaction-scoped 7-day idempotency infrastructure without starting Stage 3+ domain services or API routes.
- **What Was Implemented:**
  - `backend/app/database/dependencies.py`: Added `DatabaseStateError`, `get_db_engine`, `get_session_factory`, and `get_db_session` (closing sessions cleanly without auto-commit).
  - `backend/app/main.py`: Added `_lifespan(application)` creating the SQLite engine at startup (zero import-time global engine), running `initialize_default_policy(engine)` inside `BEGIN IMMEDIATE`, storing `db_engine`, `db_session_factory`, and `default_policy_id` on `application.state`, and disposing the engine on shutdown or startup failure (no hidden Alembic/`create_all()` execution).
  - `backend/app/repositories/policy_repository.py` & `backend/app/services/policy_service.py`: Implemented `initialize_default_policy()` handling empty table seed (`2/1`, `10800s`, `172800s`, `60s`), existing active preservation, inactive-only startup failure, corrupted multiple-active failure, and concurrent startup serialization via `BEGIN IMMEDIATE`.
  - `backend/app/repositories/idempotency_repository.py` & `backend/app/services/idempotency_service.py`: Implemented UUIDv4 validation (`max 64`, rejecting padded/malformed/non-v4), canonical SHA-256 request hashing (`operation`, `target_resource_id`, normalized JSON payload), `prune_expired_records` (`expires_at <= now_utc` on write paths only), `lookup_cached_response` (`409 IDEMPOTENCY_KEY_CONFLICT` on mismatch), and `store_cached_response` (`expires_at = now_utc + 7 days`) all participating in caller-owned transactions.
  - Tests: Added `backend/tests/test_lifespan_and_dependencies.py` (`11` tests) and `backend/tests/test_idempotency.py` (`16` tests).
- **Tests & Checks Executed:** `pytest -v` → **98 passed, 0 failed** (`55` expected reflection/deprecation warnings) in `4.67s` (including corrected `threading.Barrier(4)` + 4-independent-engine concurrent startup test verified `10/10` repeats, `pip check` clean, and Alembic `upgrade head` + `check` passing).
- **Remaining Work:** Await Stage 2 PR `#3` review, then proceed to Stage 3 (wallet repositories, expiry materialization, `WalletAllocation`, permanent earn key guard, and wallet read APIs).

---

## Milestone 2 Stage 1 — PR #2 Review Correction (Online-Only Migration `0002` Guard) (2026-12-19)

- **Branch:** `feat/002-milestone2-stage1-db-hardening` (PR `#2` open into `main`)
- **What Was Implemented:**
  - Added `context.is_offline_mode()` check at the entry of `upgrade()` in `backend/migrations/versions/0002_wallet_tx_sign_invariant.py` raising an actionable `RuntimeError` before `op.get_bind()` so `--sql` offline SQL generation cannot bypass or crash opaquely on the historical `wallet_transactions` preflight query.
  - Retained historical-data preflight, `ck_wallet_transactions_sign`, `downgrade()`, and Migration `0001` untouched.
  - Added `test_migration_0002_rejects_offline_sql_generation_clearly` in `backend/tests/test_database.py` and documented the intentional online-only requirement for Migration `0002` in `DATABASE.md`, `DEVELOPMENT_SETUP.md`, `CHANGELOG.md`, `TEST_PLAN.md`, `TEST_RESULTS.md`, and `CURRENT_HANDOFF.md`.
- **Tests & Checks Executed:** `pytest -v` → **71 passed, 0 failed** (29 expected reflection/deprecation warnings) in `3.20s`; `pip check` → `No broken requirements found.`; online Alembic `upgrade`/`check`/`downgrade`/`upgrade` sequence exited `0`; `alembic upgrade head --sql` exited `1` with explicit online-only `RuntimeError`.

---

## Milestone 2 Stage 1 — Database & ORM Hardening and Migration `0002` (2026-12-19)

- **Branch:** `feat/002-milestone2-stage1-db-hardening` (branched from `main` at `c91e71a`)
- **Objective:** Prepare the database, ORM, and Alembic migration foundation for Milestone 2 (Option B: Focus-to-Earn) without implementing Stage 2+ services or endpoints yet.
- **What Was Implemented:**
  - Restricted `backend/app/core/config.py` (`Settings.validate_database_url`) and `backend/app/database/session.py` (`build_engine`) to synchronous SQLite drivers (`sqlite`, `sqlite+pysqlite`), rejecting async SQLite drivers and non-SQLite backends while keeping `WAL`, `PRAGMA foreign_keys = ON`, `busy_timeout`, and `BEGIN IMMEDIATE` unchanged.
  - Removed `delete-orphan` from `FocusSession.review_audits` in `backend/app/models/focus.py` (`cascade="save-update, merge"`).
  - Added named constraint `ck_wallet_transactions_sign` to `WalletTransaction` (`backend/app/models/wallet.py`) and created Alembic migration `backend/migrations/versions/0002_wallet_tx_sign_invariant.py` (with historical-row pre-validation and reversible batch rebuild; Migration `0001` untouched).
  - Implemented SQLite migration foreign-key lifecycle in `backend/migrations/env.py` (`PRAGMA foreign_keys = OFF` via `driver_connection` outside any transaction, `PRAGMA foreign_key_check` before commit, restoration/verification of `PRAGMA foreign_keys = ON` outside transaction, plus `connection.invalidate()` + `connectable.dispose()` failure guard).
  - Added `6` unit URL-driver tests in `backend/tests/test_core.py` and `7` DB/migration/audit/FK-lifecycle tests in `backend/tests/test_database.py`.
- **Tests & Checks Executed:** `pytest -v` → **70 passed, 0 failed** (29 expected reflection/deprecation warnings) in `6.00s`; `pip check` → `No broken requirements found.`; Alembic `upgrade head`, `check`, `downgrade -1`, `upgrade head`, `downgrade base`, `upgrade head`, and `check` all exited `0`.
- **Remaining Work:** Await Stage 1 PR review, then implement Milestone 2 Stages 2–6 (`FEAT-003`, `FEAT-004`, and `FEAT-005` earn/expiry/read slice).

---

## Milestone 1 — PR #1 Review Corrections (URL Validation, Sign Invariant Spec & Repo Status) (2026-12-19)

- **Branch:** `feat/001-backend-foundation` (PR `#1` open into `main`)
- **What Was Implemented:**
  - Replaced basic `"://" in value` check in `backend/app/core/config.py` with `sqlalchemy.engine.make_url` parsing + SQLite database-path check (preserving user-provided valid SQLite URLs unchanged).
  - Added 8 new unit tests in `backend/tests/test_core.py` (3 valid SQLite URLs preserved verbatim + 5 additional malformed/empty-SQLite URL rejections).
  - Documented the `wallet_transactions` sign invariant (`earn > 0`, `spend < 0`, `expire < 0`) for `FEAT-005` across `FEATURE_BACKLOG.md`, `DATABASE.md`, `REQUIREMENTS.md`, and `TEST_PLAN.md` (without modifying Milestone 1 schema/migrations).
  - Updated `KNOWN_ISSUES.md` and `CURRENT_HANDOFF.md` to reflect `origin/main` as pushed and configured as GitHub's default branch, and PR `#1` open for review.
- **Tests & Checks Executed:** `pytest -v` → **57 passed, 0 failed** (5 warnings) in `2.34s`; `pip check` → `No broken requirements found.`; Alembic `upgrade head`, `check`, `downgrade base`, and `upgrade head` all exited `0`; Markdown links verified across 38 files (`0` broken).

---

## Milestone 1 — Review Corrections (Security Hardening & ADR-010 Concurrency Spec) (2026-12-19)

- **Branch:** `feat/001-backend-foundation`
- **What Was Implemented:**
  - Refactored `backend/app/core/security.py` to deny-by-default non-safe HTTP method handling (`_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}`; all non-safe methods undergo browser Origin/`Sec-Fetch-Site`/`X-Tymora-Request` or trusted-local-service validation first, then unsupported methods outside `POST`/`PUT`/`PATCH`/`DELETE` return `405 METHOD_NOT_ALLOWED` with an `Allow` header).
  - Enabled `HEAD /api/v1/health` alongside `GET /api/v1/health` in `backend/app/api/v1/health.py`.
  - Expanded `backend/tests/test_security.py` from 11 to 22 tests (covering `GET`/`HEAD`/`OPTIONS`, `POST`/`PUT`/`PATCH`/`DELETE`, `PROPFIND`/`CUSTOM`/`TRACE`, missing `Origin`, missing `X-Tymora-Request`, `cross-site`/`none` `Sec-Fetch-Site`, CORS preflight, and trusted local service mode).
  - Updated `ADR-010`, `ARCHITECTURE.md`, `DATA_FLOW.md`, `SECURITY.md`, `TEST_PLAN.md`, `TEST_RESULTS.md`, `KNOWN_ISSUES.md`, `CHANGELOG.md`, and `CURRENT_HANDOFF.md` to explicitly specify `BEGIN IMMEDIATE` transaction atomicity for `start`/`resume` mutual exclusion and document the SHA-256 Git branch state.
- **Tests Executed:** `pytest -v` → **49 passed, 0 failed** (5 warnings) in `2.27s`; Alembic `upgrade head`, `check`, `downgrade base`, and `upgrade head` all exited `0`.

---

## Milestone 1 — Backend Foundation, Database Infrastructure & Initial Schema (`FEAT-001` + `FEAT-002`) (2026-12-19)

- **Branch:** `feat/001-backend-foundation`
- **Objective:** Implement core FastAPI infrastructure, localhost security/CSRF boundary, synchronous SQLAlchemy 2.x SQLite WAL database engine, all 10 v0.1 ORM models, and initial Alembic migration, while documenting Focus & Entertainment Mutual Exclusion (`ADR-010`).
- **What Was Implemented:**
  - `ADR-010` added (`docs/adr/ADR-010-focus-entertainment-mutual-exclusion.md`) and cross-referenced in `ARCHITECTURE.md`, `DATA_FLOW.md`, `API_SPEC.md`, `DATABASE.md`, `REQUIREMENTS.md`, `FEATURE_BACKLOG.md`, and `TEST_PLAN.md`.
  - Backend core (`backend/app/core/`): `Settings` (`pydantic-settings`), UTC helpers (`time.py`), UUIDv4 helpers (`ids.py`), UTC logging (`logging.py`), uniform JSON error handlers (`exceptions.py`), and localhost security middleware (`security.py`).
  - FastAPI application factory (`backend/app/main.py`) + `/api/v1/router.py` + `/api/v1/health.py`.
  - Database engine & transaction management (`backend/app/database/session.py`): SQLite `WAL`, `foreign_keys = ON`, `busy_timeout = 5000`, explicit `BEGIN`/`BEGIN IMMEDIATE` hook (`immediate_transaction`).
  - All 10 ORM models (`backend/app/models/`): `RewardPolicy`, `FocusSession`, `FocusSessionSegment`, `FocusSessionReviewAudit`, `EntertainmentSession`, `EntertainmentSessionSegment`, `WalletTransaction`, `CreditLot`, `WalletAllocation`, `IdempotencyRecord`.
  - Alembic setup (`backend/alembic.ini`, `backend/migrations/env.py`, `script.py.mako`, `versions/89e152c6d99e_initial_v0_1_schema.py`).
- **Important Code-Level Decisions:**
  - Configured SQLite `dbapi_connection.isolation_level = None` in `connect` listener with an explicit `begin` listener checking `conn.info["sqlite_begin_mode"]` so read-only sessions use `DEFERRED` `BEGIN` while `immediate_transaction()` uses `BEGIN IMMEDIATE`.
  - `immediate_transaction()` explicitly calls `session.flush()` before exiting `conn.begin()` so ORM changes flush atomically inside the `BEGIN IMMEDIATE` transaction.
  - Added `uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open` expression-based partial unique indexes (`(1)`) explicitly to `89e152c6d99e_initial_v0_1_schema.py` because SQLite/Alembic autogenerate skips expression-based indexes during reflection.
  - Converted 4 timestamp ordering indexes (`ix_*_started_at`, `ix_*_created_at`, `ix_focus_review_audits_session`) to standard column indexes instead of `DESC` expressions so Alembic reflects and checks them cleanly while SQLite B-trees scan both directions.
- **Dependencies Validated & Pinned (Python `3.12.13`):**
  - Runtime (`backend/requirements.txt`): `fastapi==0.168.3`, `uvicorn[standard]==0.58.0`, `sqlalchemy==2.1.10`, `alembic==1.20.1`, `pydantic-settings==2.16.4`.
  - Dev/Test (`backend/requirements-dev.txt`): `-r requirements.txt`, `pytest==9.2.0`, `httpx==0.29.0`.
- **Database Migrations:** `89e152c6d99e_initial_v0_1_schema` (`upgrade head`, `alembic check`, `downgrade base`, `upgrade head` verified).
- **API Changes:** Refactored `/api/v1/health` into `api/v1/health.py` returning `{"status": "ok", "service": "tymora", "version": "0.1.0"}`. No domain business endpoints implemented yet.
- **Tests Executed:** `pytest -v` → **38 passed, 0 failed** (`test_core.py`, `test_security.py`, `test_database.py`), plus live `uvicorn` startup & `GET http://127.0.0.1:8000/api/v1/health` check (`200 OK`).
- **Known Limitations:** `alembic check` emits reflection warnings for the two `(1)` expression-based partial unique indexes (verified directly via `sqlite_master` and `IntegrityError` tests in `test_database.py`).
- **Remaining Work:** Await architecture review of Milestone 1, then proceed to Milestone 2 (`FEAT-003` + `FEAT-004`).

---

## Milestone 0.2 — Final Architecture Decisions & Complete Documentation Governance (2026-12-19)

- **Objective:** Incorporate all final v0.1 architecture decisions (`ADR-006`–`ADR-009`), align folder layout to `docs/adr/`, separate runtime vs dev dependencies, and finalize governance/handoff documentation.
- **Tests Executed:** None (no product features implemented yet).

---

## Milestone 0.1 — Documentation & Knowledge Management Ecosystem (2026-12-19)

- **Objective:** Establish Tymora's Documentation-First directory structure, preserve history via `git mv`, and create initial handoff and implementation status tracking.
- **Tests Executed:** None.

---

## Milestone 0.0 — Repository Initialization & Architecture Baseline (2026-12-19)

- **Objective:** Inspect workspace (`c:\PROJECTS\Tymora`), scaffold repository layout, author initial architecture/API/DB/development docs, and initialize Git (`main`).
- **Tests Executed:** None.
