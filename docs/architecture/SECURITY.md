# Tymora Security Architecture

> **Status:** Approved (`ADR-006`)  
> **Related:** [ADR-006](../adr/ADR-006-localhost-security-and-csrf-protection.md) · [API_SPEC.md](../api/API_SPEC.md)

---

## 1. Threat Model (v0.1 Localhost Context)

Even when Tymora runs exclusively on `127.0.0.1:8000`, untrusted websites open in the user's browser pose risks via:
- **Cross-Site Request Forgery (CSRF):** Malicious web pages attempting state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) against `http://127.0.0.1:8000/api/v1/...`.
- **DNS Rebinding:** A malicious domain resolving to `127.0.0.1` to bypass browser same-origin isolation.
- **Secret Leakage:** Permanent API keys bundled into frontend assets are readable by inspecting browser JavaScript.

---

## 2. Browser Requests vs Trusted Local Service Requests

Tymora explicitly distinguishes two request classes:

| Request Class | Examples | Security Enforcement |
| --- | --- | --- |
| **Browser Requests** | `dashboard/` SPA (via Vite dev proxy or local origin) | Subject to full browser defense-in-depth: `Host` validation, `Origin` validation, `Sec-Fetch-Site` check (where sent by browser), required custom header `X-Tymora-Request`, and strict CORS allowlisting. Never receives embedded permanent API secrets. |
| **Trusted Local Service Requests** *(Post-v0.1)* | Future local Windows Python agent, local CLI tools | Non-browser processes do not emit browser `Origin`, `Referer`, or `Sec-Fetch-Site` headers. In `v0.1`, `TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES=false` rejects non-browser state-changing requests (`403 LOCAL_SERVICE_NOT_ENABLED`) while allowing safe `GET` probes like `/api/v1/health`. When enabled for trusted local services (`TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES=true`), non-browser requests bypass browser `Origin`/`Sec-Fetch-Site` checks while still requiring `Host` validation and `X-Tymora-Request`. For the Milestone 3 Windows agent, that header is only a request marker: every mutation additionally requires a distinct per-device credential and replay/lease validation under ADR-013. The global trusted-local-service switch must not, by itself, grant agent permissions. |

---

## 3. Mandatory Security Controls (v0.1)

1. **Loopback-Only Binding:** Backend binds strictly to `127.0.0.1:8000` (`TYMORA_HOST=127.0.0.1`). Binding to `0.0.0.0` or exposing the API publicly is prohibited.
2. **Host Header Validation:** Reject requests whose `Host` header is not in the explicit loopback allowlist (`127.0.0.1:8000`, `localhost:8000`, or configured proxy host), blocking DNS rebinding.
3. **Origin Validation & Strict CORS:**
   - Do **not** rely on CORS alone.
   - Restrict CORS strictly to explicit local dashboard origins (`TYMORA_CORS_ORIGINS`), never `*` with credentials.
   - Reject state-changing requests carrying a disallowed `Origin` (or `Referer` fallback).
4. **Sec-Fetch-Site Validation:** When `Sec-Fetch-Site` is present on non-safe requests, reject `cross-site` and `none`, returning `403 Forbidden`.
5. **Deny-by-Default HTTP Method Handling & `X-Tymora-Request`:**
   - Only `GET`, `HEAD`, and `OPTIONS` are treated as safe methods.
   - **All** other HTTP methods undergo full browser-origin, `Sec-Fetch-Site`, and `X-Tymora-Request` CSRF checks (or explicit trusted-local-service checks when non-browser). Missing or invalid checks return `403 Forbidden` (`CSRF_FAILED` / `ORIGIN_NOT_ALLOWED` / `LOCAL_SERVICE_NOT_ENABLED`).
   - Unsupported HTTP methods outside `{GET, HEAD, OPTIONS, POST, PUT, PATCH, DELETE}` are rejected with `405 Method Not Allowed` (`METHOD_NOT_ALLOWED`, with an `Allow` header) after passing security checks.
6. **No Embedded Frontend Secrets:** Permanent API keys or secrets must never be placed in `dashboard/` code or `VITE_*` build variables.
7. **Server Authority & Data Provenance:** Elapsed durations, reward calculations, credit expiry, and wallet deductions use server UTC time inside atomic DB transactions. Manual v0.1 focus sessions are always tagged `is_self_reported = true` and `verification_status = "self_reported"`.
8. **Secrets & Database Hygiene:** `.env` and SQLite files (`*.db`, `*.db-wal`, `*.db-shm`) are gitignored and never committed.

---

## 4. Future Remote Security Boundary (Post-v0.1)

When Lovshik Hub moves to a dedicated server or the Android companion connects remotely, traffic must traverse an encrypted private network/TLS boundary with per-device authentication defined in a future ADR.

---

## 5. Milestone 3 Windows Agent Security Boundary (Accepted; Not Implemented)

The Windows enforcement agent is a trusted local service with narrowly scoped permissions, not a browser client and not a general-purpose local API administrator.

### 5.1 Device identity and credentials

- Each installation is enrolled through a one-time enrollment token and receives a unique high-entropy device credential.
- The backend stores only a credential verifier/hash. The Windows agent stores its reusable credential using Windows-protected storage (DPAPI or an equivalent protected facility).
- Credentials are individually revocable and rotatable. Unknown or revoked devices receive no leases.
- Agent credentials are never sent to or embedded in the dashboard bundle, URL, or logs.
- `X-Tymora-Request` does not authenticate an agent. State-changing agent calls require per-device authentication, lease/session binding, monotonic sequence/replay validation, and idempotency.
- Agent scopes are limited to enrollment, its own lease renewals/reports, and its own enforcement status. The agent cannot edit reward policy, create focus rewards, grant wallet credits, or confirm extensions.

### 5.2 Lease and outage controls

- Leases are backend-issued, sequential, and bounded to at most 30 seconds initially. They cannot be extended locally.
- The agent uses a monotonic clock to enforce the current lease and blocks configured applications when it expires.
- During backend/network failure, the agent may honor only the remaining portion of its last valid lease. Extensions cannot be approved offline.
- On startup/restart, the agent must reconcile device, session, and outstanding lease state before permitting configured entertainment.
- The agent persists unacknowledged lease reports locally and retries them idempotently. A missing/unreconciled report is a backend recovery state; it does not create debt or authorize another lease.
- Future remote Lovshik Hub operation requires authenticated encrypted transport (TLS across the approved private network) and device-specific authorization.

### 5.3 Least privilege and privacy

- The agent runs as a least-privilege Windows user-space process. Kernel drivers and silent elevation are out of scope.
- It examines only the executable/process identities explicitly configured by the user and whether those processes are running.
- It must not collect screenshots, keystrokes, window titles, page/document contents, messages, or other private content.
- Graceful close is attempted first. The blocked state prevents relaunch/continued interaction; force termination is off by default and is opt-in per application.
- User-space enforcement is best-effort, not tamper-proof. A sufficiently privileged user may stop or bypass the agent; this must be disclosed.
- Milestone 3 covers Windows desktop applications only. Browser/website blocking and Android are deferred.

