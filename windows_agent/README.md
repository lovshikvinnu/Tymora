# Tymora Windows Enforcement Agent (`tymora_agent`)

Standalone per-user Windows background enforcement agent package for **Tymora** (Milestone 3, Stage 3.4).

## Implemented Scope (Batch 01 — Slices F + G)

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
  - Restrictive current-user Windows ACL protection via `icacls` using the current user SID (not `chmod`).

## Explicitly Out of Scope (Later Slices)

DPAPI credential enrollment, backend HTTP client, HMAC request signing, Ed25519 verification, process discovery/monitoring, lease renewal, usage accounting, app closing/blocking, Named Pipe IPC, notifications, dashboard, installer, and Task Scheduler registration.

## Running Tests

From `windows_agent/`:

```powershell
..\.venv\Scripts\python.exe -m pytest -v
```
