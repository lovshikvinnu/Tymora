# Antigravity Handoff — Tymora Stage 3.4 Windows Enforcement Agent

- **Feature:** FEAT-103
- **Stage:** Milestone 3 Stage 3.4
- **Status:** Architecture accepted; owner authorized implementation on 2026-12-26. PR A (#30 @ `e016e4d`), PR B (#31 @ `a7627d1`, Migration `0008`), and PR C (#32 @ `bfcd979`, Migration `0009`) are merged. PR D (`GET`/`PUT /api/v1/enforcement-preferences`, `GET /api/v1/agent/enforcement-preferences`, singleton `EnforcementPreferences`, Migration `0010_enforcement_preferences`) is implemented and open for independent review (not merged; `559` local backend tests passed). PR E (temporary app exclusions) remains separately gated.
- **Architecture source of truth:** [MILESTONE_3_STAGE_3_4_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_3_4_ARCHITECTURE.md)
- **Repository:** `lovshikvinnu/Tymora`
- **Expected baseline:** `main` after PR #32 merge (`bfcd979d8dfb368449a99be573c938995e808e0557800a96b286233fe3b650f9`); verify current HEAD before implementation.
- **PR #28:** Merged as `948e5dd`; its T8 tests and audit work are part of the Stage 3.3 baseline.

## 1. Mandatory instruction to Antigravity

Stage 3.4 implementation is authorized. This handoff does not authorize all work at once: execute only the current PR C slice (authenticated device heartbeat/health reporting and owner-facing freshness metadata) unless a later slice is explicitly opened in the current handoff.

Implementation execution rules:
1. Fetch current `main` and verify its exact HEAD; do not assume it is still the baseline SHA above.
2. Read the Stage 3.4 architecture end-to-end and all normative predecessors: ADR-010–ADR-018, Stage 3.3 resolution, API addendum, security addendum, database addendum, current handoff, roadmap, and known issues.
3. Treat Stage 3.3 contracts D1–D7 and all merged implementation behavior as immutable unless a separately reviewed architecture change explicitly supersedes them.
4. Use the active implementation branch recorded in CURRENT_HANDOFF.md; never work on `main` or reuse the docs-only architecture branch.
5. Keep Stage 3.4 separate from Stage 3.5 dashboard implementation.
6. Work in small, reviewable PRs with exact scope, tests, migration evidence, security review, and release gates. Do not merge with blocking findings or unreviewed head changes.

## 3. Current authorized slice — PR C: Device Heartbeat and Health Reporting

Implement only the backend heartbeat/status reporting foundation for the Stage 3.4 Windows agent, plus owner-facing device health metadata. This is not the Windows agent runtime and not the dashboard.

**API and authentication**
- Add POST /api/v1/agent/heartbeat, protected by the existing require_authenticated_device dependency and exact Stage 3.3 HMAC-SHA256 canonical request/replay protection. Do not invent a second authentication scheme or alter D1–D7.
- No Idempotency-Key is required for heartbeat: each request is authenticated with a unique persisted HMAC nonce. Do not add a plaintext credential or replay cache.
- Strict request schema (extra=forbid): reported health state healthy | recovering | needs_attention, non-negative strict integer pending_report_count as strict integer 0–100000, and a bounded list of at most 256 active configured target UUIDs. Reject duplicates and malformed values.
- Validate every reported active target belongs to this device and is enabled/configured for it. Do not accept arbitrary process names, executable paths, or free-form app metadata.
- Server owns the heartbeat timestamp; never trust a client-supplied timestamp. Persist heartbeat snapshot atomically under BEGIN IMMEDIATE.

**Persistence and owner read model**
- Add Migration 0009_device_heartbeat_health (inspect actual migration chain first; revise 0008_device_management_audits without modifying it). Store a dedicated last_heartbeat_at, reported health state, pending report count, and active target IDs (or a normalized equivalent justified by existing schema conventions) on the device record.
- Preserve last_seen_at semantics: it is already updated by successful authenticated agent requests and must not be repurposed as heartbeat-only time.
- Extend GET /api/v1/devices with non-secret fields: last_heartbeat_at, computed is_online, computed is_stale, health_status, pending_report_count, and active_target_ids.
- Heartbeat cadence is approximately 60 seconds; online threshold is 120 seconds. Derive offline when no heartbeat exists or heartbeat age is greater than 120 seconds; otherwise expose the reported healthy, recovering, or needs_attention state. Make stale/offline status explicit; never imply old cached data is current. Use trusted server UTC time for the calculation.
- Never expose HMAC credentials, ciphertext, key IDs, nonce values, or other secrets. Do not return arbitrary process inventory.

**Atomicity and boundaries**
- Accept heartbeat only for an active authenticated device; revoked/compromised devices remain rejected by existing auth.
- Update only heartbeat/health snapshot fields. Do not mutate device identity, friendly name, credential material/version, enrollment/replacement provenance, targets, target snapshots, sessions, leases, wallet, debt, or command/recovery state.
- Do not treat pending report count as proof of usage or settle any lease. It is informational health metadata only.
- Preserve strict browser-only owner route behavior; heartbeat is agent-HMAC-only, not a browser-owner route.
- Keep response minimal and Cache-Control: no-store.

**Tests**
- HMAC success and exact body signing; nonce replay rejected; timestamp skew; unknown/revoked/compromised device rejection.
- Strict schema, extra fields, strict integer behavior, bounds, duplicate target IDs, cross-device/disabled/unknown target rejection.
- Atomic snapshot update and rollback; concurrent heartbeat requests; server timestamp rather than client timestamp.
- Owner device list healthy/recovering/needs_attention/offline derivation, exact 120-second boundary, never-online device, stale metadata, revoked device behavior.
- Secret non-disclosure and regression tests for enrollment, rename, revocation, target snapshots, agent state, and D1–D7.
- Migration 0009 upgrade/downgrade/re-upgrade and schema integrity; full backend suite, pip check, git diff --check.

**Explicitly out of scope:** enforcement preferences, temporary exclusions, Windows background runtime, process monitoring, DPAPI, Named Pipe IPC, installer/updater, React dashboard, simultaneous multi-device sessions, device switching, and any change to Stage 3.3 D1–D7.

Open a PR titled feat(m3): add authenticated device heartbeat and health reporting. Report exact head/commit SHA, changed files, tests, migration evidence, and limitations. Do not merge.

## 4. Baseline facts to verify

- Stage 3.3 PRs #21–#28 are merged (latest merge commit `948e5dd`).
- PR #28 (T8 integration/release gate), PR #30 (atomic active-device cap), and PR #31 (audited friendly-name management) are merged. Latest main is `a7627d122c694550b9b6c0b40f35280517c09a0461104a621f3f6e46bb26a532`. PR #28's reported 502-test result is documented in `docs/testing/TEST_RESULTS.md` Run #26. No GitHub Actions CI is configured.
- Existing backend is FastAPI + Python 3.12, synchronous SQLAlchemy 2.x, SQLite WAL, Alembic, and explicit `BEGIN IMMEDIATE` write discipline.
- Existing Stage 3.3 API includes enrollment, owner device reads/revocation, per-device targets, agent state, sequential lease renewal/report, durable Pause/Stop commands, and recovery.
- Agent request auth is per-device HMAC-SHA256 with byte-exact canonicalization, ±60-second timestamp skew, 10-minute persistent nonce retention, and distinct idempotency keys.
- Lease contracts use Ed25519, RFC 8785 JCS, pinned offline root public key, root-signed online signing certificates and key-revocation list.
- Agent stores HMAC credential using Windows DPAPI; backend stores AES-256-GCM ciphertext under OS-protected master-key custody.
- Backend permits one non-terminal entertainment session bound to one device. Do not implement simultaneous multi-device sessions or device switching.
- Normal wallet use and debt are distinct. Debt requires exact explicit extension confirmation and actual accepted use on a valid extension lease.

## 5. Implementation work breakdown (for later authorization)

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

## 6. Hard prohibitions

- No weakening or bypassing HMAC, Ed25519, JCS, replay protection, KRL, DPAPI, or device revocation.
- No local lease extension, wallet/debt writes, automatic debt from grace periods, or inferred usage.
- No forced process termination when a save prompt is active.
- No window-title, URL/domain, screenshot, keystroke, document, message, clipboard, or browsing-content collection.
- No Windows Service, kernel driver, silent elevation, stealth, unkillable process, or public backend listener.
- No Stage 3.5 dashboard implementation in Stage 3.4.
- No simultaneous cross-device entertainment sessions until a separately approved backend redesign.
- No claims that user-space enforcement is tamper-proof.
- No auto-merge with unresolved findings or unreviewed changes.

## 7. Expected delivery structure after PR C

Propose a task/PR sequence after rechecking the repository. Do not assume the exact split below is mandatory; preserve the architecture and risk gates:
1. Backend schema/API foundation and migration.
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

**Stop after PR C implementation and PR creation. Do not merge; wait for independent review. Do not begin enforcement preferences, temporary exclusions, Windows runtime, or any later slice without a new explicit authorization.**
