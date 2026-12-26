# Tymora Windows Enforcement Agent (`tymora_agent`)

Standalone per-user Windows background enforcement agent package for **Tymora** (Milestone 3, Stage 3.4).

## Implemented Scope (Batches 01–05 — Slices F, G, H, I, J, K, L, M, N, O)

- **Slice F — Bootstrap & Lifecycle:**
  - Explicit lifecycle state machine (`NEW`, `STARTING`, `RUNNING`, `STOPPING`, `STOPPED`, `FAILED`) with strict transition validation and no duplicate initialization.
  - Standard-user single-instance protection via a Windows current-session named mutex (`Local\TymoraEnforcementAgent`) using Win32 `ctypes` (`CreateMutexW`, `ReleaseMutex`, `CloseHandle`).
  - Typed, secret-free configuration rooted at `%LOCALAPPDATA%\Tymora\agent\` (injectable temp directory for tests).
  - Rotating bounded log files (`logs\agent.log`) separated from the database, with privacy scrubbing filter.
  - Minimal non-busy-polling runtime entrypoint: `python -m tymora_agent` (supports `--data-dir`, `--log-level`, `--once`).
- **Slice G — Local Persistence & Recovery Foundation:**
  - Independent SQLite database (`%LOCALAPPDATA%\Tymora\agent\agent.db`) using Python 3.12 standard-library `sqlite3` (see proposed `ADR-020`).
  - `WAL` mode, `foreign_keys = ON`, `busy_timeout = 5000`, `synchronous = FULL`, and explicit `BEGIN IMMEDIATE` write transactions.
  - Versioned schema migrations (`PRAGMA user_version`), future-version rejection, integrity/foreign-key checks, and corrupt-file preservation (never silently deleted or reset).
  - Minimal durable foundations: `agent_metadata`, append-only `recovery_journal`, and immutable-payload `report_outbox` (one report per lease, unique idempotency key, SQLite immutability triggers).
  - Restrictive current-user Windows ACL protection via `icacls` (SID-based) and locale-independent Win32 security descriptor DACL verification (`GetNamedSecurityInfoW`).
- **Slice H — DPAPI Credential Custody (`tymora_agent/security/`):**
  - Current-user Windows DPAPI protection (`CryptProtectData` / `CryptUnprotectData` via `ctypes`, `CRYPTPROTECT_UI_FORBIDDEN`, no machine-wide scope, `LocalFree` cleanup, bounded 64 KiB sizes).
  - Versioned atomic credential envelope (`device_credential.bin`, magic `TYMORA-CRED\x00`, outer version `1`, inner 49-byte payload `[version(1) | uuidv4(16) | hmac_secret(32)]`), restrictive NTFS owner-only ACLs, non-secret metadata inspection, explicit owner-authorized deletion, secret-redacted `repr`, and documented Python immutable-`bytes` zeroization limitation.
- **Slice I — Authenticated Backend Client & Heartbeat (`tymora_agent/network/`):**
  - Standard-library HTTP/HTTPS client (`http.client` + `ssl.create_default_context()`), HTTPS required for non-loopback hosts, HTTP permitted only for loopback, zero redirects, bounded timeouts & response size (1 MiB), strict JSON/content-type validation.
  - Exact ADR-018 HMAC-SHA256 request signing (byte-for-byte matched against `backend/app/core/crypto.py` in cross-implementation tests; zero `backend.app` imports in `windows_agent/`).
  - Single-use D7 enrollment redemption (`POST /api/v1/agent/enrollments`, no `Idempotency-Key`, no HMAC, no retries after ambiguous failure, immediate DPAPI persistence before authenticated use).
  - Privacy-minimal heartbeat (`POST /api/v1/agent/heartbeat`, default `recovering`, 60s cadence, bounded backoff, non-overlapping lock, fail-closed `needs_attention` on auth/revocation errors, `stop(timeout)` returns `bool` indicating whether thread terminated). **Note:** `HeartbeatWorker` is a tested standalone component not yet wired into the default `python -m tymora_agent` entrypoint (pending startup reconciliation and enrollment configuration in a subsequent batch).
- **Slice J — Cryptographic Verification (`tymora_agent/security/{jcs,ed25519_verify}.py`):**
  - Pinned runtime dependency `cryptography==51.0.1` (matching `backend/requirements.txt`).
  - Strict RFC 8785 JCS canonicalization matching Stage 3.3 D5 (UTF-16 code-unit sort, unpaired surrogate rejection, no floats/Decimals/NaN/Inf, safe integer bounds, unescaped `/`, zero backend imports).
  - Immutable `PinnedTrustAnchor` (Ed25519 offline root public key; raw/base64url/PEM SPKI constructors; never constructed from unverified responses).
  - Strict verification of root-signed online signing certificates (`Tymora-SigningCert-v1\n`), root-signed Key Revocation Lists (`Tymora-KeyRevocation-v1\n`, expiry + rollback rejection), and Ed25519/JCS signed lease contracts (`Tymora-Lease-v1\n`, full device/session/lease/sequence/entitlement/target-hash/kid/validity/revocation binding checks).
- **Slice K — Backend State Reconciliation (`tymora_agent/reconciliation/`):**
  - Authenticated `BackendHttpClient.get_agent_state()` calling `GET /api/v1/agent/state`.
  - Strict `AgentStateResponse` schema parser (`parse_agent_state`), canonical JCS target snapshot SHA-256 + UTF-16 order + `effective_target_keys` + temporary-exclusion consistency verification, ±60s clock-skew validation, KRL anti-rollback persistence (`last_verified_krl_version` in `agent_metadata`), optional signed-lease verification, and append-only `recovery_journal` recording inside `BEGIN IMMEDIATE`.
  - Fail-closed outcomes (`reconciled`, `recovering`, `needs_attention`); never estimates usage, never invents lease time, never writes wallet/debt tables, and keeps `health_state='recovering'` until monitoring/enforcement are implemented.
- **Slice L — Installed Application Discovery & Identity (`tymora_agent/discovery/`):**
  - Read-only discovery over current-user/all-users Start Menu `.lnk` shortcuts (pure-Python bounds-checked MS-SHLLINK parser; zero target execution) and Windows Registry Uninstall keys (`HKCU`, `HKLM`, `WOW6432Node`).
  - Manual executable-path fallback (`select_manual_executable`) with real Win32 `GetFinalPathNameByHandleW` symlink/junction canonicalization, strict `.exe` validation, and UNC/relative/wildcard rejection.
  - Windows Authenticode verification (`WinVerifyTrust` + `CryptQueryObject`, `WTD_UI_NONE`, `WTD_CACHE_ONLY_URL_RETRIEVAL`); unsigned/invalid executables are never trusted, and registry publisher text is strictly discovery metadata.
  - Versioned `ApplicationIdentity` (`schema_version=1`) detecting replacement, canonical path mismatch, install-identity change, signer change, and signature loss (never filename-only matching).
- **Slice M — Windows Process Monitoring Foundation (`tymora_agent/monitoring/`):**
  - Standard-user detection strategy: Win32 `CreateToolhelp32Snapshot` + `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` for initial scan and low-frequency periodic reconciliation (default `15s`) + kernel `WaitForMultipleObjects` on `SYNCHRONIZE` handles for matched target process exit notifications.
  - PID-reuse-safe `ProcessInstanceKey(pid, creation_filetime_100ns, session_id)`, interactive-session isolation, unrelated child rejection, duplicate/out-of-order event rejection, failure degradation/recovery, and read-only `ActiveAppSnapshot` (multiple processes for one app count once; 60s transition grace aid only — never grants allowance or charges time).
  - Real Windows benchmarks (counts only, zero app names logged): process scan `297` processes (`126` accessible) in `68.29 ms` (`65.5 KiB` peak heap); cold full app discovery `190` entries (`101` available, `82` verified, `17` unsigned, `7` ambiguous, `82` unavailable) in `26.46 s` (`876.1 KiB` peak heap — run on-demand only, never inside the monitoring loop).
- **Slice N — Shared Entertainment Clock & Durable Report Delivery (`tymora_agent/accounting/`):**
  - `SharedEntertainmentClock` runs a single shared monotonic clock across all active verified configured apps (multiple apps/processes never multiply; productive apps don't cancel; 60s transition grace never charges or grants allowance; sleep/suspend, backward jumps, and monitor degradation never invent usage).
  - Strictly gated on `ReconciliationOutcome.status == "reconciled"` with a verified `VerifiedLeaseContract` (never treats `health_state="recovering"` as permission); bounds `reported_active_seconds` to `[0, authorized_seconds]`, charges the provably active monotonic interval up to the UTC expiry boundary (conservatively subtracting positive wall-ahead drift, never past expiry, zero on discontinuity/degradation), and enforces UTC expiry offline.
  - `persist_lease_report()` and `deliver_pending_reports()` reuse the existing `report_outbox` schema verbatim (zero migrations, zero wallet/debt tables): transactional `BEGIN IMMEDIATE` persistence before send, immutable payload/key retry with bounded backoff (including persisted retry/backoff on `CREDENTIAL_UNAVAILABLE`, skipping DPAPI loads during active backoff and surviving restarts), ambiguous `TransportError`/5xx retry safety, and permanent/4xx `needs_attention` marking. Rows in `needs_attention` are excluded from automatic delivery and can be explicitly inspected via `list_needs_attention_outbox_reports()` or requeued with an append-only `recovery_journal` entry via `requeue_needs_attention_report()` without altering immutable payload/idempotency identity.
- **Slice O — Graceful Exhaustion & Cutoff (`tymora_agent/enforcement/`):**
  - Strict `EnforcementPreferencesSnapshot` parser matching `GET /api/v1/agent/enforcement-preferences`.
  - `ExhaustionController` (`authorized` → `save_warning` [default `30s`] → `graceful_close_requested` [default `30s`] → `blocked` | `needs_attention`) tracks processes strictly by Batch 04's `ProcessInstanceKey` (rejecting bare integer PIDs) and exposes distinct mode contract signals (`exhaustion_mode`, `persistent_lock_active`, `lock_scope`, `close_deferred_for_grace`) across all three UX modes (`close_and_lock`, `close_without_persistent_lock`, `keep_open_during_grace`) without adding an unapproved OS-level lock; `authorized_grace_usage_seconds` is always `0` and only `apply_verified_lease()` (requiring a fresh, single-use `ReconciliationOutcome` with finite `max_reconciliation_age_seconds`, default `30s`, and mandatory local `expected_device_id`) restores `authorized`. **Qualification:** bounded freshness limits staleness rather than providing instantaneous synchronization — a Pause/Stop command created immediately after reconciliation can remain unseen until the next reconciliation/command poll.
  - Privacy-safe `Win32WindowActionAdapter` (`WM_CLOSE` bound to verified live handle, conservative `#32770`/disabled-owner save-prompt detection across target, related/sibling instances, and helper-process `#32770` dialogs whose `GW_OWNER` belongs to a monitored PID, zero title reading); automatic Win32 force termination is **intentionally fail-closed (`supports_safe_force_termination = False`, `terminate_process()` returns `False`)** until cross-process helper-dialog safety and handle-bound termination are fully established. Even on adapters certifying safe force termination, opt-in termination revalidates `is_same_live_instance()` immediately before calling `terminate_process()` and never overrides an active save prompt.

## Explicitly Out of Scope (Later Slices)

Named Pipe IPC, foreground UI, React dashboard / Stage 3.5, installer/updater/uninstaller, Task Scheduler registration, new backend financial/accounting semantics, simultaneous multi-device sessions, browser/domain blocking, and kernel/admin enforcement.

## Running Tests

From `windows_agent/`:

```powershell
..\.venv\Scripts\python.exe -m pytest -v
```
