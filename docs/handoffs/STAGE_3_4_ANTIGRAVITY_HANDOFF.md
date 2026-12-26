# Antigravity Handoff — Tymora Stage 3.4 Windows Enforcement Agent

- **Feature:** FEAT-103
- **Stage:** Milestone 3 Stage 3.4
- **Status:** Architecture accepted; owner authorized implementation on 2026-12-26. PR A (#30 @ `e016e4d`), PR B (#31 @ `a7627d1`, Migration `0008`), and PR C (#32 @ `bfcd979`, Migration `0009`) are merged. PR D (`GET`/`PUT /api/v1/enforcement-preferences`, `GET /api/v1/agent/enforcement-preferences`, singleton `EnforcementPreferences`, Migration `0010_enforcement_preferences`) is implemented and open for independent review (not merged; `559` local backend tests passed). PR E (temporary app exclusions) remains separately gated.
- **Architecture source of truth:** [MILESTONE_3_STAGE_3_4_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_3_4_ARCHITECTURE.md)
- **Repository:** `lovshikvinnu/Tymora`
- **Expected baseline:** `main` after PR #32 merge (`bfcd979d8dfb368449a99be573c938995e808e0557800a96b286233fe3b650f9`); verify current HEAD before implementation.
- **PR #28:** Merged as `948e5dd`; its T8 tests and audit work are part of the Stage 3.3 baseline.

## 1. Mandatory instruction to Antigravity

PR D (`PR #33` — backend-synchronized enforcement preferences) is currently implemented and **open for independent review (not merged)**. **No further implementation is authorized while PR D (`PR #33`) remains unmerged.** PR E (temporary app exclusions), Windows runtime, Stage 3.5 dashboard, and any later slice remain separately gated until explicitly authorized after PR #33 is reviewed and merged.

Implementation execution rules (for future authorized slices only):
1. Fetch current `main` and verify its exact HEAD; do not assume it is still the baseline SHA above.
2. Read the Stage 3.4 architecture end-to-end and all normative predecessors: ADR-010–ADR-018, Stage 3.3 resolution, API addendum, security addendum, database addendum, current handoff, roadmap, and known issues.
3. Treat Stage 3.3 contracts D1–D7 and all merged implementation behavior as immutable unless a separately reviewed architecture change explicitly supersedes them.
4. Use the active implementation branch recorded in CURRENT_HANDOFF.md; never work on `main` or reuse the docs-only architecture branch.
5. Keep Stage 3.4 separate from Stage 3.5 dashboard implementation.
6. Work in small, reviewable PRs with exact scope, tests, migration evidence, security review, and release gates. Do not merge with blocking findings or unreviewed head changes.

## 2. Current slice under review — PR D: Backend-Synchronized Enforcement Preferences (`PR #33`, unmerged)

PR C (`PR #32`, `bfcd979d8dfb368449a99be573c938995e808e0557800a96b286233fe3b650f9`, Migration `0009_device_heartbeat_health`) is **merged** into `main`.

PR D (`PR #33`, branch `feat/m3-stage-3-4-enforcement-preferences`) is **implemented and open for independent review (not merged)**. Do not start PR E or modify PR D scope except to address review findings.

**Implemented PR D scope**
- Singleton `EnforcementPreferences` model (`enforcement_preferences`, fixed `id = 1`, `schema_version = 1`, monotonic `revision`, `exhaustion_mode`, `save_warning_seconds` `0..120`, `close_wait_seconds` `0..120`, 7 strict-bool presentation-only notification flags, `default_extension_seconds` `1..900`, `updated_at`).
- Online-only Alembic Migration `0010_enforcement_preferences` revising `0009_device_heartbeat_health` (Migrations `0007`–`0009` unchanged); seeds exactly one default row, refuses offline mode, and refuses downgrade if the row is missing, duplicated, or modified from defaults.
- Owner endpoints: `GET /api/v1/enforcement-preferences` and `PUT /api/v1/enforcement-preferences` under strict browser-only security and CSRF (`_STRICT_BROWSER_ONLY_OWNER_PREFIXES`), required `Idempotency-Key` on `PUT`, `BEGIN IMMEDIATE`, `revision` incremented only on effective change, `Cache-Control: no-store`, `Pragma: no-cache`.
- Agent endpoint: `GET /api/v1/agent/enforcement-preferences` using existing `require_authenticated_device` HMAC authentication, read-only, `Cache-Control: no-store`, `Pragma: no-cache`, preserves `last_seen_at`, never updates `last_heartbeat_at`, rejects mutations (`405` with HMAC, `401` without).
- Strict separation preserved: UX preferences cannot modify policy caps, wallet, debt, credit allocations, extension quotes/authorizations, sessions, leases/reports, device credentials/enrollment, targets/snapshots, or commands/recovery state.

**Next stage (separately gated, NOT authorized yet):** PR E — temporary app exclusions. Do not begin PR E until PR #33 is merged and PR E is explicitly authorized.

## 3. Baseline facts to verify

- Stage 3.3 PRs #21–#28 are merged (latest merge commit `948e5dd`).
- PR #28 (T8 integration/release gate), PR #30 (atomic active-device cap, `e016e4d`), PR #31 (audited friendly-name management, `a7627d1`, Migration `0008_device_management_audits`), and PR #32 (authenticated device heartbeat/health reporting, `bfcd979`, Migration `0009_device_heartbeat_health`) are merged. Latest merged `main` is `bfcd979d8dfb368449a99be573c938995e808e0557800a96b286233fe3b650f9`. PR #33 (PR D, Migration `0010_enforcement_preferences`) is open for independent review and not merged. PR #28's reported 502-test result is documented in `docs/testing/TEST_RESULTS.md` Run #26. No GitHub Actions CI is configured.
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

## 6. Expected delivery structure after PR D (`PR #33`) is merged

Propose a task/PR sequence after rechecking the repository. Do not assume the exact split below is mandatory; preserve the architecture and risk gates:
1. PR E — temporary app exclusions (next separately gated backend slice; NOT authorized while PR #33 is unmerged).
2. Agent lifecycle, persistence, credential custody, and reconciliation.
3. Process discovery/identity and event monitoring.
4. Lease accounting and enforcement/cutoff.
5. Named Pipe IPC and integration.
6. Installer/update/uninstall and release gate.

Every PR must state:
- Exact scope and explicit out-of-scope list.
- Files and migrations changed.
- Threat-model/security impact.
- Tests run and exact results.
- Migration upgrade/downgrade/re-upgrade evidence.
- Failure/recovery behavior.
- Whether the next task is authorized or remains gated.

**Stop while PR D (`PR #33`) is under independent review. Do not merge; do not begin PR E (temporary app exclusions), Windows runtime, Stage 3.5 dashboard, or any later slice without a new explicit authorization after PR #33 is merged.**
