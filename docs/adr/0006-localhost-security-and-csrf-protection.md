# ADR-0006: Localhost Security, Header Validation, and CSRF Protection

- **Status:** Accepted
- **Date:** 2026-12-19

## Context

Even when bound strictly to `127.0.0.1:8000`, a local HTTP API can be targeted by malicious websites open in the user's browser via DNS rebinding or cross-site request forgery (CSRF). Embedding a static API secret in the React/Vite bundle provides no real security because frontend bundles are readable by the client.

## Decision

1. **Loopback-Only Binding:** Backend binds strictly to `127.0.0.1:8000` and is never exposed publicly.
2. **Host & Origin Validation:** Backend middleware validates incoming `Host` headers (rejecting non-localhost/unexpected hosts to stop DNS rebinding) and validates `Origin` / `Referer` headers on state-changing requests.
3. **Restricted CORS & Vite Dev Proxy:** Development uses Vite's built-in proxy to forward `/api` to `http://127.0.0.1:8000`, keeping browser requests same-origin in dev, with strict CORS allowlists for explicit local origins only.
4. **CSRF Protection Without Embedded Secrets:** State-changing endpoints enforce CSRF defenses (origin/fetch-site validation and/or double-submit/custom header verification) without embedding permanent API secrets in frontend bundles.

## Consequences

- Strong defense against browser-based localhost attacks without storing hardcoded secrets in the dashboard build.
- Future remote clients (e.g., Android over a secure tunnel) will introduce separate per-device authentication when that milestone begins.
