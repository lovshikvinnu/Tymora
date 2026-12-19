# ADR-006: Localhost Binding, Header Validation, and Secret-Free CSRF Protection

- **Decision ID:** ADR-006
- **Title:** Localhost Binding, Header Validation, and Secret-Free CSRF Protection
- **Date:** 2026-12-19
- **Status:** accepted

## Context and Problem

Although Tymora v0.1 runs locally on `127.0.0.1:8000`, untrusted websites open in the user's browser could attempt DNS rebinding or cross-site request forgery (CSRF) against localhost endpoints. Meanwhile, bundling a static API secret into the React/Vite frontend provides no real secrecy because browser bundles are inspectable. Additionally, future non-browser local services (such as the Windows monitoring agent) will not originate from a browser DOM.

## Options Considered

1. **Rely solely on `127.0.0.1` binding + CORS.**
2. **Embed a static bearer token in the frontend `.env` / Vite bundle.**
3. **Defense-in-depth localhost middleware (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request` custom header, strict CORS) without frontend secrets, distinguishing browser vs trusted local service requests.**

## Decision Taken

Bind strictly to `127.0.0.1:8000` and never expose the API publicly. For state-changing **browser** requests, enforce:
- `Host` header validation (loopback allowlist against DNS rebinding).
- `Origin` header validation (strict allowlist).
- `Sec-Fetch-Site` validation where available (rejecting `cross-site` / `none` anomalies as appropriate).
- Required custom header: `X-Tymora-Request`.
- Strict CORS allowlisting (paired with Vite's dev proxy).
- Appropriate `403 Forbidden` CSRF rejection responses.

Never rely on CORS alone, never embed permanent secrets in frontend bundles, and explicitly distinguish **browser requests** (governed by Origin/Sec-Fetch-Site/custom header CSRF checks) from **trusted local service requests** (future non-browser local clients with dedicated authentication in later milestones).

## Reasoning

- `Host` validation mitigates DNS rebinding.
- Requiring `X-Tymora-Request` triggers CORS preflight for cross-origin browser requests, while `Origin` and `Sec-Fetch-Site` provide layered verification even when CORS is bypassed by simple forms or navigation requests.
- Separating browser CSRF rules from future local-service authentication avoids weakening browser security when non-browser agents are added later.

## Consequences and Trade-Offs

- **Positive:** Strong protection against browser-originated localhost attacks with zero embedded frontend secrets.
- **Trade-off:** Every state-changing dashboard API call must attach `X-Tymora-Request`, and Vite's dev proxy must forward headers cleanly.
