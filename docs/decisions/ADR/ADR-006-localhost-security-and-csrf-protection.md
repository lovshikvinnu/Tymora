# ADR-006: Localhost Binding, Header Validation, and Secret-Free CSRF Protection

- **Decision ID:** ADR-006
- **Title:** Localhost Binding, Header Validation, and Secret-Free CSRF Protection
- **Date:** 2026-12-19
- **Status:** accepted

## Context and Problem

Although Tymora v0.1 runs locally on `127.0.0.1:8000`, any untrusted website open in the user's browser could attempt DNS rebinding or cross-site request forgery (CSRF) against localhost endpoints. Meanwhile, bundling a static API secret into the React/Vite frontend provides no real secrecy because browser bundles are inspectable.

## Options Considered

1. **No localhost protections** (relying solely on `127.0.0.1` binding).
2. **Static bearer token embedded in frontend `.env` / Vite bundle**.
3. **Loopback binding + `Host` & `Origin` validation + restricted CORS + Vite dev proxy + CSRF protection without embedded frontend secrets**.

## Decision Taken

Bind strictly to `127.0.0.1:8000`, never expose publicly, validate `Host` and `Origin` headers, restrict CORS, use Vite's development API proxy, and protect state-changing endpoints against CSRF without embedding permanent API secrets in frontend bundles.

## Reasoning

- `Host` validation blocks DNS rebinding attacks against `127.0.0.1`.
- `Origin`/CSRF checks prevent malicious third-party tabs from invoking state-changing `POST`/`PUT` endpoints.
- Avoiding embedded frontend secrets prevents false security and keeps client bundles clean.

## Consequences and Trade-Offs

- **Positive:** Strong local browser threat mitigation without hardcoding secrets in client code.
- **Trade-off:** Requires finalizing the exact CSRF header/cookie mechanism and configuring Vite's proxy cleanly during v0.1 setup.
