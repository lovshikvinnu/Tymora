# Antigravity Handoff — Tymora Stage 3.4 Windows Enforcement Agent

- **Feature:** FEAT-103
- **Stage:** Milestone 3 Stage 3.4
- **Status:** Architecture accepted; owner authorized implementation on 2026-12-26. Backend PR A–E (`#30`–`#34`), **Batch 01 (`#36`)**, **Batch 02 (`#37`)**, **Batch 03 (`#38`)**, and **Batch 04 (`#39`, merged at `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`)** are merged. **Implementation Batch 05 (Slices N + O — shared entertainment clock, lease usage accounting, durable report delivery, and graceful exhaustion cutoff)** is implemented on `feat/m3-stage-3-4-clock-accounting-pair-no` and open for independent review (not merged). Batch 06+ and Stage 3.5 remain separately gated.
- **Architecture source of truth:** [MILESTONE_3_STAGE_3_4_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_3_4_ARCHITECTURE.md)
- **Repository:** `lovshikvinnu/Tymora`
- **Expected baseline:** `main` after PR #39 merge (`48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`); verify current HEAD before implementation.
- **PR #28:** Merged as `948e5dd`; its T8 tests and audit work are part of the Stage 3.3 baseline.

## 1. Mandatory instruction to Antigravity

Implementation Batch 04 (**PR #39**, Slices L + M) is **merged** into `main` at `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb` (merged baseline: `62 passed` Windows agent tests, `579 passed` backend tests, `pip check` clean, `git diff --check` clean). **Batch 05 (Slices N + O: shared entertainment clock, lease usage accounting, durable report delivery, and graceful exhaustion cutoff)** is implemented on `feat/m3-stage-3-4-clock-accounting-pair-no` and **open for independent review (not merged)**. **No further implementation is authorized while Batch 05 remains unmerged.** Batch 06+ (Named Pipe IPC, installer/updater/Task Scheduler) and Stage 3.5 dashboard remain separately gated.

Implementation execution rules (for future authorized slices only):
1. Fetch current `main` and verify its exact HEAD; do not assume it is still the baseline SHA above.
2. Read the Stage 3.4 architecture end-to-end and all normative predecessors: ADR-010–ADR-018, Stage 3.3 resolution, API addendum, security addendum, database addendum, current handoff, roadmap, and known issues.
3. Treat Stage 3.3 contracts D1–D7 and all merged implementation behavior as immutable unless a separately reviewed architecture change explicitly supersedes them.
4. Use the active implementation branch recorded in CURRENT_HANDOFF.md; never work on `main` or reuse the docs-only architecture branch.
5. Keep Stage 3.4 separate from Stage 3.5 dashboard implementation.
6. Work in small, reviewable PRs with exact scope, tests, migration evidence, security review, and release gates. Do not merge with blocking findings or unreviewed head changes.

## 2. Current batch under review — Batch 05: Slices N + O (open, unmerged)

- **PR #39 (Batch 04: Slices L + M)** is **merged** into `main` at `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb` (`62 passed` Windows agent tests, `579 passed, 1291 warnings` backend tests, `pip check` clean, `git diff --check` clean; see `TEST_RESULTS.md` Run #37).
- **PR #35** is a separate docs-only reconciliation PR and must not be modified or merged here.
- **Active branch:** `feat/m3-stage-3-4-clock-accounting-pair-no` (from `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`).
- **Implemented scope:** Slice N (`SharedEntertainmentClock` + `report_outbox` idempotent delivery reusing `POST /api/v1/agent/leases/{lease_id}/report`, zero migrations/financial tables) and Slice O (strict `EnforcementPreferencesSnapshot` parser for `GET /api/v1/agent/enforcement-preferences`, `ExhaustionController` 30+30s UX grace across all 3 modes, privacy-safe `Win32WindowActionAdapter` with conservative save-prompt protection and default-off force termination).
- **Out of scope (separately gated):** Named Pipe IPC, foreground UI, React dashboard / Stage 3.5, installer/updater/uninstaller, Task Scheduler, simultaneous multi-device sessions, browser/domain blocking, and kernel/admin enforcement.

## 3. Baseline facts to verify

- Stage 3.3 PRs #21–#28 are merged (latest merge commit `948e5dd`).
- PR #28 (T8 integration/release gate), backend PRs A–E (`#30` @ `e016e4d`, `#31` @ `a7627d1` / `0008`, `#32` @ `bfcd979` / `0009`, `#33` @ `53e1a8a` / `0010`, `#34` @ `b0252d3` / `0011_temporary_target_exclusions`), and agent Batches 01–04 (`#36` @ `decd08d`, `#37` @ `f59edd8`, `#38` @ `4bf7223`, `#39` @ `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`) are merged. Latest merged `main` is `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`. Batch 05 (Slices N + O, `PR #40`) is open for independent re-review and not merged (Run #41: `78 passed` agent, `1 passed` compat; last full backend Run #39: `580 passed`; `apply_verified_lease()` enforces bounded `state.server_time` freshness, single-use consumption, and mandatory local `expected_device_id`, Win32 force termination fail-closed). PR #28's reported 502-test result is documented in `docs/testing/TEST_RESULTS.md` Run #26. No GitHub Actions CI is configured.
- Existing backend is FastAPI + Python 3.12, synchronous SQLAlchemy 2.x, SQLite WAL, Alembic, and explicit `BEGIN IMMEDIATE` write discipline.
- Existing Stage 3.3 API includes enrollment, owner device reads/revocation, per-device targets, agent state, sequential lease renewal/report, durable Pause/Stop commands, and recovery.
- Agent request auth is per-device HMAC-SHA256 with byte-exact canonicalization, ±60-second timestamp skew, 10-minute persistent nonce retention, and distinct idempotency keys.
- Lease contracts use Ed25519, RFC 8785 JCS, pinned offline root public key, root-signed online signing certificates and key-revocation list.
- Agent stores HMAC credential using Windows DPAPI; backend stores AES-256-GCM ciphertext under OS-protected master-key custody.
- Backend permits one non-terminal entertainment session bound to one device. Do not implement simultaneous multi-device sessions or device switching.
- Normal wallet use and debt are distinct. Debt requires exact explicit extension confirmation and actual accepted use on a valid extension lease.

## 4. Implementation work breakdown (for later authorization)

### Workstream A — Backend extensions
- Atomic configurable five-active-device cap checked before enrollment token consumption.
- Owner-authorized device friendly-name update; immutable device ID.
- HMAC-authenticated heartbeat/status endpoint and owner-facing stale/health metadata.
- Backend-synchronized normal enforcement preferences.
- Auditable 30-minute per-device temporary target exclusions with independent expiries, multiple concurrent exclusions, and target snapshot/hash integration.
- Migration lifecycle and transaction/concurrency tests.
- Preserve owner/browser CSRF boundary and agent HMAC boundary.

### Workstream B — Windows agent foundation
- Current-user background process; logon startup; single-instance guard; bounded crash restart.
- Private local data directory, SQLite WAL, local schema integrity, durable outbox and recovery journal.
- DPAPI device credential custody; no secret in logs, CLI args, IPC, config, or UI.
- Startup/restart reconciliation before entertainment permission.
- Signed lease and KRL verification using exact Stage 3.3 contracts.

### Workstream C — Process discovery and enforcement
- Installed-app picker data source and advanced executable-path fallback.
- Canonical executable/publisher/package identity validation.
- Verified process grouping; no filename-only matching or unrelated child inheritance.
- Windows process start/exit notifications plus initial/periodic reconciliation; benchmark standard-user operation and idle resource use.
- Shared one-clock accounting across all configured apps.
- Graceful exhaustion flow: 30-second save warning, 30-second close wait, no force-kill when a save prompt is active.
- No unauthorized usage/debt beyond a valid lease. Do not create debt because the app refuses to close.

### Workstream D — Local IPC
- Named Pipe with restrictive ACL, client SID/token validation, schema/version checks, bounded messages, timeouts and rate limits.
- Read-only status/app data and authorized settings/target refresh operations.
- Agent independently validates every sensitive request.
- No credential access and no enforcement bypass through IPC.

### Workstream E — Installer, updates, uninstall
- Signed current-user installer where possible; no Windows Service.
- Logon startup registration and clean removal.
- Security-critical auto-update only; normal/bug-fix updates require approval and wait for safe session boundary.
- Preserve local state; verify signatures; rollback safely; reconcile after restart.
- Owner-authorized uninstall; fresh device ID/credential on reinstall.

### Workstream F — Verification and release
- Unit, integration, Windows compatibility, security, privacy, migration, recovery, and installer tests listed in the architecture specification.
- Independent security review and release-readiness review.
- No release on unresolved accounting, credential, lease, recovery, or privacy defects.

## 5. Hard prohibitions

- No weakening or bypassing HMAC, Ed25519, JCS, replay protection, KRL, DPAPI, or device revocation.
- No local lease extension, wallet/debt writes, automatic debt from grace periods, or inferred usage.
- No forced process termination when a save prompt is active.
- No window-title, URL/domain, screenshot, keystroke, document, message, clipboard, or browsing-content collection.
- No Windows Service, kernel driver, silent elevation, stealth, unkillable process, or public backend listener.
- No Stage 3.5 dashboard implementation in Stage 3.4.
- No simultaneous cross-device entertainment sessions until a separately approved backend redesign.
- No claims that user-space enforcement is tamper-proof.
- No auto-merge with unresolved findings or unreviewed changes.

## 6. Expected delivery structure after PR E is merged

Propose a task/PR sequence after rechecking the repository. Do not assume the exact split below is mandatory; preserve the architecture and risk gates:
1. Agent lifecycle, persistence, credential custody, and reconciliation (NOT authorized while PR E is unmerged).
2. Process discovery/identity and event monitoring.
3. Lease accounting and enforcement/cutoff.
4. Named Pipe IPC and integration.
5. Installer/update/uninstall and release gate.

Every PR must state:
- Exact scope and explicit out-of-scope list.
- Files and migrations changed.
- Threat-model/security impact.
- Tests run and exact results.
- Migration upgrade/downgrade/re-upgrade evidence.
- Failure/recovery behavior.
- Whether the next task is authorized or remains gated.

**Stop while PR E is under independent review. Do not merge; do not begin Windows runtime, Stage 3.5 dashboard, or any later slice without a new explicit authorization after PR E is merged.**
