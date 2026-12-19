# Tymora Product Roadmap (v0.1 – v1.0)

> **Governance Rule:** Only `v0.1` is approved for implementation. Releases `v0.2` through `v1.0` are **planned future scope** and must not be implemented during `v0.1`.

---

## Release Status Overview

| Release | Theme | Status | Scope Summary |
| --- | --- | --- | --- |
| **v0.1** | **Manual Core & Web Dashboard** | **Approved** *(awaiting final sign-off to begin coding)* | Manual focus sessions + segments + recovery review, reward engine, ledger wallet + lots + 48h expiry, timed entertainment sessions + overdraft settlement, transaction history, policy config, Vite/React/TS/Tailwind dashboard |
| **v0.2** | **Windows Activity Monitor (Read-Only Telemetry)** | **Planned** *(Deferred)* | Python Windows agent observing foreground apps/idle state and reporting verified sessions to `/api/v1` with local policy cache and temporary disconnect resilience |
| **v0.3** | **Chrome/Edge Browser Extension (MV3 Telemetry)** | **Planned** *(Deferred)* | TypeScript Manifest V3 extension tracking active tab domains for productive vs entertainment classification |
| **v0.4** | **Active Enforcement & Blocking** | **Planned** *(Deferred)* | Windows app blocking and browser website blocking when wallet credits reach `0` (eliminating manual overdraft accumulation) |
| **v0.5** | **Android Companion & Cross-Device Sync** | **Planned** *(Deferred)* | Kotlin Android app, secure remote tunnel/auth boundary, multi-device policy caching and eventual synchronization |
| **v1.0** | **Full Lovshik Hub Server & Intelligence Release** | **Planned** *(Deferred)* | Dedicated always-on Lovshik Hub mini PC/server deployment, automatic activity classification, advanced productivity analytics, and production hardening |

---

## Phase 0 (Current) — Initialization & Documentation Governance
- Repository layout (`backend/`, `dashboard/`, `docs/`), `ADR-001`–`ADR-009`, full documentation ecosystem, and clean Git history.
- **Next Gate:** Architecture team approval to begin implementing `v0.1` (`FEAT-001` onward).
