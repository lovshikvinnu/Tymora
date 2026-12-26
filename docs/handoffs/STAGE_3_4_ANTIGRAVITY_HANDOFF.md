# Antigravity Handoff — Tymora Stage 3.4 Windows Enforcement Agent

- **Feature:** FEAT-103
- **Stage:** Milestone 3 Stage 3.4
- **Status:** Architecture accepted; owner authorized implementation on 2026-12-26. Backend PR A–E (`#30`–`#34`, PR #34 @ `b0252d3`), **Batch 01 (PR #36, Slices F + G, merged at `decd08df02e3cd9b9b37c9525b7638c239cfba87938c14ca17515bea6e023ba1`)**, **Batch 02 (PR #37, Slices H + I, merged at `f59edd8f8e3721bbf659bc242e5e26b9513e93e3a9cb7fab3d37192d07193d79`)**, and **Batch 03 (PR #38, Slices J + K, merged at `4bf72238af2b60aac6b5365324855da74eb1da6449e784ff610c82ad6f292b69`)** are merged. **Implementation Batch 04 (Slices L + M — installed application discovery/identity and Windows process monitoring foundation)** is implemented on `feat/m3-stage-3-4-app-discovery-monitoring-pair-lm` and open for independent review (not merged). Batch 05+ and Stage 3.5 remain separately gated.
- **Architecture source of truth:** [MILESTONE_3_STAGE_3_4_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_3_4_ARCHITECTURE.md)
- **Repository:** `lovshikvinnu/Tymora`
- **Expected baseline:** `main` after PR #38 merge (`4bf72238af2b60aac6b5365324855da74eb1da6449e784ff610c82ad6f292b69`); verify current HEAD before implementation.
- **PR #28:** Merged as `948e5dd`; its T8 tests and audit work are part of the Stage 3.3 baseline.

## 1. Mandatory instruction to Antigravity

Implementation Batch 03 (**PR #38**, Slices J + K) is **merged** into `main` at `4bf72238af2b60aac6b5365324855da74eb1da6449e784ff610c82ad6f292b69` (merged baseline: `49 passed` Windows agent tests, `579 passed` backend tests, `pip check` clean, `git diff --check` clean). **Batch 04 (Slices L + M: installed application discovery/identity and Windows process monitoring foundation)** is implemented on `feat/m3-stage-3-4-app-discovery-monitoring-pair-lm` and **open for independent review (not merged)**. **No further implementation is authorized while Batch 04 remains unmerged.** Batch 05+ (lease renewal/usage accounting, shared entertainment clock, report outbox delivery, app blocking/termination, Named Pipe IPC, installer/updater/Task Scheduler) and Stage 3.5 dashboard remain separately gated.

Implementation execution rules (for future authorized slices only):
1. Fetch current `main` and verify its exact HEAD; do not assume it is still the baseline SHA above.
2. Read the Stage 3.4 architecture end-to-end and all normative predecessors: ADR-010–ADR-018, Stage 3.3 resolution, API addendum, security addendum, database addendum, current handoff, roadmap, and known issues.
3. Treat Stage 3.3 contracts D1–D7 and all merged implementation behavior as immutable unless a separately reviewed architecture change explicitly supersedes them.
4. Use the active implementation branch recorded in CURRENT_HANDOFF.md; never work on `main` or reuse the docs-only architecture branch.
5. Keep Stage 3.4 separate from Stage 3.5 dashboard implementation.
6. Work in small, reviewable PRs with exact scope, tests, migration evidence, security review, and release gates. Do not merge with blocking findings or unreviewed head changes.

## 2. Current batch under review — Batch 04: Slices L + M (open, unmerged)

- **PR #38 (Batch 03: Slices J + K)** is **merged** into `main` at `4bf72238af2b60aac6b5365324855da74eb1da6449e784ff610c82ad6f292b69` (`49 passed` Windows agent tests, `2 passed` compat, `579 passed, 1291 warnings` backend tests, `pip check` clean, `git diff --check` clean; see `TEST_RESULTS.md` Run #35).
- **PR #35** is a separate docs-only reconciliation PR and must not be modified or merged here.
- **Active branch:** `feat/m3-stage-3-4-app-discovery-monitoring-pair-lm` (from `4bf72238af2b60aac6b5365324855da74eb1da6449e784ff610c82ad6f292b69`).
- **Implemented scope:** Slice L (installed app discovery via Start Menu `.lnk` parser + Registry Uninstall keys, manual executable fallback, Win32 `GetFinalPathNameByHandleW` canonicalization, Authenticode `WinVerifyTrust`, versioned `ApplicationIdentity`) and Slice M (standard-user Win32 Toolhelp snapshot + kernel `SYNCHRONIZE`/`WaitForMultipleObjects` exit notifications + `15s` periodic reconciliation + PID-reuse safety + verified grouping + read-only `ActiveAppSnapshot`).
- **Verification (Run #36):** `windows_agent/` **`58 passed in 6.80s`**, full `backend/tests` **`579 passed, 1291 warnings in 358.58s (0:05:58)`**, `pip check` clean, `git diff --check` clean. Real Windows benchmarks: process scan `68.29 ms` (`65.5 KiB` peak), cold app discovery `26.46 s` (`876.1 KiB` peak).
- **Out of scope (separately gated):** Lease renewal/usage accounting, shared entertainment clock, report outbox delivery, app blocking/termination, Named Pipe IPC, installer/updater/Task Scheduler, and Stage 3.5 dashboard.

## 3. Baseline facts to verify

- Stage 3.3 PRs #21–#28 are merged (latest merge commit `948e5dd`).
- PR #28 (T8 integration/release gate), PR #30 (atomic active-device cap, `e016e4d`), PR #31 (audited friendly-name management, `a7627d1`, Migration `0008_device_management_audits`), PR #32 (authenticated device heartbeat/health reporting, `bfcd979`, Migration `0009_device_heartbeat_health`), and PR #33 (backend-synchronized enforcement preferences, `53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b`, Migration `0010_enforcement_preferences`) are merged. Latest merged `main` is `53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b`. PR E (Migration `0011_temporary_target_exclusions`) is open for independent review and not merged. PR #28's reported 502-test result is documented in `docs/testing/TEST_RESULTS.md` Run #26. No GitHub Actions CI is configured.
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
