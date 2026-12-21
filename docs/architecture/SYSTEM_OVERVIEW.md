# Tymora System Overview

> **Status:** Approved Architecture (Milestone 2 Implemented; Milestone 3 Stage 0 Accepted — Windows Enforcement Agent `ADR-013` Planned for Stage 3.4)  
> **Related:** [ARCHITECTURE.md](ARCHITECTURE.md) · [COMPONENTS.md](COMPONENTS.md) · [ADR-001](../adr/ADR-001-modular-monolith-and-server-independence.md) · [ADR-013](../adr/ADR-013-windows-enforcement-agent.md)

---

## 1. Purpose

Tymora is a personal time-intelligence and productivity reward system built on the principle:

**Work → Earn → Enjoy**

Users complete productive focus sessions to earn entertainment credits into a server-authoritative wallet and spend those credits through backend-authorized entertainment leases (and explicit extensions under `ADR-012`) enforced by a separate local Windows agent (`ADR-013`).

---

## 2. System Topology

Tymora v0.1 is a **modular monolith** running as an independent service inside **Lovshik Hub**.

```mermaid
flowchart LR
    subgraph Host["Lovshik Hub Host (Laptop initially; Dedicated Mini PC / Server later)"]
        subgraph Dashboard["Web Dashboard (Vite + React + TypeScript + Tailwind)"]
            UI["SPA UI"]
            PROXY["Vite Dev Proxy (/api -> 127.0.0.1:8000)"]
        end
        subgraph Backend["Tymora Backend (FastAPI, 127.0.0.1:8000)"]
            SEC["Host / Origin / Sec-Fetch-Site / X-Tymora-Request / CORS Middleware"]
            API["API Layer (api/v1/ + schemas/)"]
            SVC["Service Layer (services/)"]
            REPO["Repository Layer (repositories/)"]
            ORM["Models & DB (models/ + database/)"]
        end
        DB[("SQLite DB (WAL)<br/>tymora.db")]
    end

    subgraph M3Client["Milestone 3 Stage 3.4 Client (Accepted ADR-013, Planned)"]
        ENF["Windows Enforcement Agent (Python, Least-Privilege, Per-Device Credential)"]
    end

    subgraph Future["Future Clients (Post-Milestone 3, Deferred)"]
        WIN["Windows Activity Telemetry (FEAT-101)"]
        EXT["Chrome/Edge Extension (FEAT-102 / FEAT-106)"]
        AND["Android Companion (FEAT-104)"]
    end

    UI --> PROXY -->|REST JSON /api/v1| SEC --> API --> SVC --> REPO --> ORM --> DB
    ENF -.->|Per-device credential + bounded leases| SEC
    WIN -.->|Planned telemetry client| SEC
    EXT -.->|Planned browser extension| SEC
    AND -.->|Planned via secure tunnel| SEC
```

---

## 3. Lovshik Hub Independence & Future Portability

- **Independent Lifecycle:** Tymora owns its own SQLite database, Alembic migrations, Python `3.12` environment, and `/api/v1` API surface. No other Lovshik Hub service accesses Tymora's database directly.
- **Host Independence:** Although Lovshik Hub initially runs on the owner's laptop, Tymora's backend does not depend on Windows desktop APIs or local client state. Lovshik Hub can relocate to a dedicated always-on mini PC or home server without redesigning Tymora's core architecture.
- **Resilient Client Readiness:** API contracts use UUIDs, `Idempotency-Key` headers, and timestamped policy payloads so future clients can cache policies and tolerate temporary disconnections (full offline synchronization is deferred past v0.1).
