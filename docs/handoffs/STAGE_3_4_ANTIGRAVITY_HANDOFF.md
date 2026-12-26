# Antigravity Handoff — Tymora Stage 3.4 Windows Enforcement Agent

- **Feature:** FEAT-103
- **Stage:** Milestone 3 Stage 3.4
- **Status:** Architecture accepted; owner authorized implementation on 2026-12-26. Backend PR A (#30 @ `e016e4d`), PR B (#31 @ `a7627d1`, Migration `0008`), PR C (#32 @ `bfcd979`, Migration `0009`), PR D (#33 @ `53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b`, Migration `0010_enforcement_preferences`), and PR E (#34 @ `b0252d351c07370b4a1301fe1984f762ce7e56f4381fbd247d77a4d284f8986c`, Migration `0011_temporary_target_exclusions`) are merged. **Implementation Batch 01 (Slices F + G — standalone Windows agent bootstrap/lifecycle and local SQLite WAL persistence/recovery foundation)** is implemented on `feat/m3-stage-3-4-agent-foundation-pair-fg` and open for independent review (not merged). Subsequent Windows agent slices and Stage 3.5 remain separately gated.
- **Architecture source of truth:** [MILESTONE_3_STAGE_3_4_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_3_4_ARCHITECTURE.md)
- **Repository:** `lovshikvinnu/Tymora`
- **Expected baseline:** `main` after PR #34 merge (`b0252d351c07370b4a1301fe1984f762ce7e56f4381fbd247d77a4d284f8986c`); verify current HEAD before implementation.
- **PR #28:** Merged as `948e5dd`; its T8 tests and audit work are part of the Stage 3.3 baseline.

## 1. Mandatory instruction to Antigravity

Implementation Batch 01 (**Slices F + G**: standalone `windows_agent/` bootstrap/lifecycle and local SQLite WAL persistence/recovery foundation) is currently implemented and **open for independent review (not merged)**. **No further implementation is authorized while Batch 01 remains unmerged.** Later Windows agent slices (DPAPI, backend HTTP/HMAC client, Ed25519 verification, process monitoring, enforcement, Named Pipe IPC, installer/Task Scheduler), Stage 3.5 dashboard, and any subsequent work remain separately gated.

Implementation execution rules (for future authorized slices only):
1. Fetch current `main` and verify its exact HEAD; do not assume it is still the baseline SHA above.
2. Read the Stage 3.4 architecture end-to-end and all normative predecessors: ADR-010–ADR-018, Stage 3.3 resolution, API addendum, security addendum, database addendum, current handoff, roadmap, and known issues.
3. Treat Stage 3.3 contracts D1–D7 and all merged implementation behavior as immutable unless a separately reviewed architecture change explicitly supersedes them.
4. Use the active implementation branch recorded in CURRENT_HANDOFF.md; never work on `main` or reuse the docs-only architecture branch.
5. Keep Stage 3.4 separate from Stage 3.5 dashboard implementation.
6. Work in small, reviewable PRs with exact scope, tests, migration evidence, security review, and release gates. Do not merge with blocking findings or unreviewed head changes.

## 2. Current slice under review — PR E: Temporary App Exclusions (open, unmerged)

PR D (`PR #33`, `53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b`, Migration `0010_enforcement_preferences`) is **merged** into `main`.

PR E (branch `feat/m3-stage-3-4-temporary-app-exclusions`, baseline `53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b`) is **implemented and open for independent review (not merged)**. Do not start Windows runtime or modify PR E scope except to address review findings.

**Implemented PR E scope**
- `TargetTemporaryExclusion` (`target_temporary_exclusions`) and append-only `TargetExclusionAudit` (`target_exclusion_audits`) models; fixed `1,800s` duration; immutable `(target_id, target_key, target_display_name)` audit snapshot surviving target removal/replacement; SQLite `BEFORE UPDATE`/`BEFORE DELETE` triggers enforcing DB-level audit immutability; operation-scoped non-unique `ix_target_exclusion_audits_op_idempotency` on `(operation, idempotency_key)` paired with `request_hash` and `device_id`/`exclusion_id` checks for post-7-day cache-prune replay/conflict safety.
- Online-only Alembic Migration `0011_temporary_target_exclusions` revising `0010_enforcement_preferences` (Migrations `0007`–`0010` unchanged); refuses offline mode and refuses downgrade when exclusion/audit history exists.
- Owner endpoints under `/api/v1/devices/{device_id}/target-exclusions`: `GET` (strictly read-only), `POST` (create fixed 30-min exclusion), and `POST /{exclusion_id}/restore` (early restore), all under strict browser-only security/CSRF, required `Idempotency-Key` on mutations, `extra="forbid"`, `Cache-Control: no-store`, and `Pragma: no-cache`.
- Agent read-only visibility via extended `GET /api/v1/agent/state` (`target_exclusions`, `targets.effective_target_keys`, `targets.items[].target_id`/`effectively_excluded`, `Pragma: no-cache`), preserving `require_authenticated_device` HMAC authentication and device isolation.
- Safe-boundary reconciliation inside `BEGIN IMMEDIATE` in `lease_service.renew_lease` (before next lease issuance), `lease_service.report_lease`, and `command_service.complete_command` (active devices only). Signed leases and historical target snapshots are never mutated; `EnforcementTarget.enabled` is never set to `false`. `PUT /api/v1/devices/{device_id}/targets` keeps its frozen Stage 3.3 immediate-snapshot contract (new immutable snapshot version; issued leases keep their own bound snapshot hash); `expires_at` is earliest eligibility and `expiry_elapsed=true` does not imply already restored.
- Verification: `40 passed` focused (`test_migration_0011.py`, `test_target_exclusions.py`, `test_database.py`), `575 passed, 1285 warnings in 354.40s` full suite, `ALEMBIC_LIFECYCLE_OK` (`table_count=34`, `rev=0011_temporary_target_exclusions`, `fk_check=[]`, both audit immutability triggers present), `pip check` clean, `git diff --check` clean.

**Next stage (separately gated, NOT authorized yet):** Windows enforcement agent runtime. Do not begin Windows runtime or Stage 3.5 until PR E is merged and explicitly authorized.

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
