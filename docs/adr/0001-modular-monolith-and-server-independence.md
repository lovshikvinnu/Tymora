# ADR-0001: Modular Monolith and Lovshik Hub Server Independence

- **Status:** Accepted
- **Date:** 2026-12-19

## Context

Tymora starts as a personal productivity reward service running on the owner's laptop inside Lovshik Hub, with future expansion planned for a Windows monitoring agent, Chrome/Edge extension, and Android companion app. Over time, Lovshik Hub may relocate from the owner's laptop to an always-on mini PC or dedicated server.

## Decision

1. **Modular Monolith:** Build Tymora as a single FastAPI backend with strict internal layering (`api/v1` → `services` → `repositories` → `models`/`database`) and a Vite + React + TypeScript + Tailwind CSS dashboard (`dashboard/`).
2. **Independent Lovshik Hub Service:** Tymora owns its own database, API process, migrations, and lifecycle, communicating strictly via versioned `/api/v1` REST endpoints.
3. **Host Independence:** The backend architecture must not assume it runs on the monitored Windows machine (no reliance on local desktop OS APIs or local desktop clock shortcuts).
4. **Resilient Client Design:** Clients must be designed around server authority, `Idempotency-Key` retries, and cached policies so temporary disconnections and eventual synchronization can be supported in future releases (full offline synchronization is excluded from v0.1).

## Consequences

- Moving Lovshik Hub to a mini PC or home server later requires deployment/network configuration only, not a backend rewrite.
- Microservice orchestration overhead is avoided while preserving clean module boundaries.
