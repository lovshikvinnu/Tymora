# Tymora Security Architecture

> **Status:** Approved Direction (`ADR-006`)  
> **Related:** [ADR-006](../decisions/ADR/ADR-006-localhost-security-and-csrf-protection.md) · [PENDING_DECISIONS.md](../decisions/PENDING_DECISIONS.md) (`PD-004`)

---

## 1. Threat Model (v0.1 Localhost Context)

Even when Tymora runs exclusively on the owner's laptop (`127.0.0.1:8000`), untrusted websites open in the user's browser represent a real threat vector via:
- **Cross-Site Request Forgery (CSRF):** Malicious web pages attempting state-changing `POST`/`PUT` calls to `http://127.0.0.1:8000/api/v1/...`.
- **DNS Rebinding:** A malicious domain resolving to `127.0.0.1` to bypass browser same-origin isolation.
- **Secret Leakage:** Hardcoded API tokens bundled into client JavaScript are readable by anyone inspecting frontend assets.

---

## 2. Mandatory Security Controls (v0.1)

1. **Loopback-Only Binding:**
   - The backend must bind strictly to `127.0.0.1:8000` (`TYMORA_HOST=127.0.0.1`).
   - Binding to `0.0.0.0` or exposing the API to the public internet is prohibited.
2. **Host Header Validation:**
   - Reject requests whose `Host` header is not in the explicit localhost allowlist (e.g., `127.0.0.1:8000`, `localhost:8000`), defending against DNS rebinding.
3. **Origin Validation & Restricted CORS:**
   - Restrict CORS strictly to explicit local dashboard origins (`TYMORA_CORS_ORIGINS`), never `*` with credentials.
   - Use Vite's development API proxy (`/api` → `http://127.0.0.1:8000`) so browser traffic in development stays same-origin.
4. **CSRF Protection on State-Changing Endpoints:**
   - Validate `Origin` / `Referer` / `Sec-Fetch-Site` and enforce the approved CSRF token/header check (`PD-004`) on all `POST`, `PUT`, `PATCH`, and `DELETE` routes.
5. **No Embedded Frontend Secrets:**
   - Never embed permanent API keys, signing secrets, or static bearer tokens inside `dashboard/` bundles.
6. **Server Authority & Data Provenance:**
   - Elapsed time, reward math, credit expiry, and wallet deductions use server UTC time inside atomic DB transactions.
   - Manual v0.1 focus sessions are always persisted as `is_self_reported = true` and `verification_status = "self_reported"`.
7. **Secrets & Database File Hygiene:**
   - `.env` and SQLite files (`*.db`, `*.db-wal`, `*.db-shm`) are gitignored and never committed.

---

## 3. Future Remote Security Boundary (Post-v0.1)

When Lovshik Hub moves to a dedicated server or the Android companion connects remotely in a future release, transport must use an encrypted private network/TLS boundary and per-device authentication designed in a dedicated future ADR.
