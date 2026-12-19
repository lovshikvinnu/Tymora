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
| **Trusted Local Service Requests** *(Post-v0.1)* | Future local Windows Python agent, local CLI tools | Non-browser processes do not emit browser `Origin` or `Sec-Fetch-Site` headers. In post-v0.1 milestones, trusted local/device services will authenticate via dedicated per-client credentials over loopback or encrypted tunnel rather than weakening browser CSRF validation. In v0.1, all state-changing API traffic comes from the browser dashboard or automated tests. |

---

## 3. Mandatory Security Controls (v0.1)

1. **Loopback-Only Binding:** Backend binds strictly to `127.0.0.1:8000` (`TYMORA_HOST=127.0.0.1`). Binding to `0.0.0.0` or exposing the API publicly is prohibited.
2. **Host Header Validation:** Reject requests whose `Host` header is not in the explicit loopback allowlist (`127.0.0.1:8000`, `localhost:8000`, or configured proxy host), blocking DNS rebinding.
3. **Origin Validation & Strict CORS:**
   - Do **not** rely on CORS alone.
   - Restrict CORS strictly to explicit local dashboard origins (`TYMORA_CORS_ORIGINS`), never `*` with credentials.
   - Reject state-changing requests carrying a disallowed `Origin` (or `Referer` fallback).
4. **Sec-Fetch-Site Validation:** When `Sec-Fetch-Site` is present on state-changing requests, reject `cross-site` (and unexpected `none` on non-navigation API calls), returning `403 Forbidden`.
5. **Required Custom Header (`X-Tymora-Request`):** All state-changing browser requests (`POST`, `PUT`, `PATCH`, `DELETE`) must include `X-Tymora-Request` (e.g., `X-Tymora-Request: 1`), forcing CORS preflight for any cross-origin script and blocking HTML form submissions. Missing or invalid checks return `403 Forbidden` (`CSRF_FAILED`).
6. **No Embedded Frontend Secrets:** Permanent API keys or secrets must never be placed in `dashboard/` code or `VITE_*` build variables.
7. **Server Authority & Data Provenance:** Elapsed durations, reward calculations, credit expiry, and wallet deductions use server UTC time inside atomic DB transactions. Manual v0.1 focus sessions are always tagged `is_self_reported = true` and `verification_status = "self_reported"`.
8. **Secrets & Database Hygiene:** `.env` and SQLite files (`*.db`, `*.db-wal`, `*.db-shm`) are gitignored and never committed.

---

## 4. Future Remote Security Boundary (Post-v0.1)

When Lovshik Hub moves to a dedicated server or the Android companion connects remotely, traffic must traverse an encrypted private network/TLS boundary with per-device authentication defined in a future ADR.
