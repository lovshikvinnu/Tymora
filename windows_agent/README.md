# Tymora Windows Enforcement Agent (`tymora_agent`)

Standalone per-user Windows background enforcement agent package for **Tymora** (Milestone 3, Stage 3.4).

## Implemented Scope (Batches 01–02 — Slices F, G, H, I)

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

## Explicitly Out of Scope (Later Slices)

Ed25519/JCS lease verification, signing-certificate & KRL validation, `GET /api/v1/agent/state` reconciliation, lease issuance/renewal, usage accounting, report-outbox delivery, process discovery/monitoring, app closing/blocking, Named Pipe IPC, notifications, dashboard, installer, and Task Scheduler registration.

## Running Tests

From `windows_agent/`:

```powershell
..\.venv\Scripts\python.exe -m pytest -v
```
