# ADR-001: Modular Monolith and Lovshik Hub Server Independence

- **Decision ID:** ADR-001
- **Title:** Modular Monolith and Lovshik Hub Server Independence
- **Date:** 2026-12-19
- **Status:** accepted

## Context and Problem

Tymora begins as a personal productivity reward service running on the owner's Windows laptop inside Lovshik Hub, with future expansion planned for a Windows monitoring agent, Chrome/Edge extension, and Android companion app. Over time, Lovshik Hub may move from the owner's laptop to an always-on mini PC or dedicated server. We need an application topology that avoids premature operational complexity while remaining independent from the monitored client machine.

## Options Considered

1. **Microservices from day one** (separate auth, session, wallet, and notification services).
2. **Tightly coupled desktop app** (embedding business logic and DB access inside a Windows desktop process).
3. **Host-independent modular monolith** (single FastAPI backend + Vite/React SPA communicating over `/api/v1`, with strict internal layer separation).

## Decision Taken

Adopt a **modular monolith** (`backend/` + `dashboard/`) operating as an **independent service within Lovshik Hub**. The backend owns its own database, API lifecycle, and business logic, and must not depend on the monitored Windows laptop in its core architecture. Clients must be designed around server authority, idempotency, and cached policy readiness so temporary disconnections and future eventual sync are supported cleanly (full offline sync is deferred past v0.1).

## Reasoning

- Microservices add deployment, IPC, and distributed transaction overhead unjustified for a personal v0.1 system.
- Coupling the backend to Windows desktop internals would require a rewrite when Lovshik Hub relocates to a mini PC or server.
- Clean internal layers (`api/v1` → `services` → `repositories` → `models`/`database`) provide strong modularity inside one deployable unit.

## Consequences and Trade-Offs

- **Positive:** Simple local execution and atomic database transactions; seamless future migration of Lovshik Hub to dedicated hardware.
- **Trade-off:** Discipline is required to keep layer boundaries clean as features grow; cross-device offline synchronization must be designed carefully in a later milestone.
