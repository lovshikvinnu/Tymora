# Tymora Product Roadmap (v0.1 – v1.0)

> **Governance Rule:** Milestone 1 and Milestone 2 (`v0.1` core backend) are implemented and merged. Milestone 3 Stage 0 architecture (`ADR-011`–`ADR-013`) was accepted on **2026-12-20**, and owner Milestone 3 implementation authorization was given on **2026-12-21**: Stage 3.1 (`FEAT-005` FIFO & reservations) is authorized to begin once documentation-only PR `#11` merges, while Stages 3.2 onwards (`FEAT-006`, `FEAT-103`, `FEAT-007`) remain subject to stage-by-stage review and authorization. Post-Milestone 3 releases (`v0.2` through `v1.0`) remain **planned future scope**.

---

## Release Status Overview

| Release | Theme | Status | Scope Summary |
| --- | --- | --- | --- |
| **v0.1** | **Core Backend, Controlled Entertainment, Windows Cutoff & Web Dashboard** | **In Progress** *(Milestones 1–2 complete; Stage 0 accepted 2026-12-20; Stage 3.1 authorized 2026-12-21 post-PR `#11` merge; Stages 3.2+ gated per stage)* | Manual focus sessions + segments + recovery review, reward engine, ledger wallet + lots + 48h expiry + FIFO reservations (`M3`), controlled entertainment leases + explicit extension debt + FIFO focus repayment (`ADR-011`/`ADR-012`), Windows desktop-app enforcement agent (`FEAT-103`, `ADR-013`), transaction/debt history, policy config, Vite/React/TS/Tailwind dashboard (`FEAT-007`) |
| **v0.2** | **Windows Activity Monitor (Read-Only Telemetry)** | **Planned** *(Deferred)* | Python Windows activity monitoring (`FEAT-101`) observing foreground apps/idle state and reporting verified focus/activity telemetry to `/api/v1` |
| **v0.3** | **Chrome/Edge Browser Extension (MV3 Telemetry)** | **Planned** *(Deferred)* | TypeScript Manifest V3 extension (`FEAT-102`) tracking active tab domains for productive vs entertainment classification |
| **v0.4** | **Browser & Website Blocking Enforcement** | **Planned** *(Deferred)* | Website/browser blocking enforcement (`FEAT-106`) extending zero-credit/exhaustion cutoff beyond configured Windows desktop apps |
| **v0.5** | **Android Companion & Cross-Device Sync** | **Planned** *(Deferred)* | Kotlin Android app (`FEAT-104`), secure remote tunnel/auth boundary, multi-device policy caching and eventual synchronization |
| **v1.0** | **Full Lovshik Hub Server & Intelligence Release** | **Planned** *(Deferred)* | Dedicated always-on Lovshik Hub mini PC/server deployment (`FEAT-105`), automatic activity classification, advanced productivity analytics, and production hardening |

---

## Current Stage — Milestone 2 Complete; Milestone 3 Stage 0 Accepted
- **Completed:** Milestones 1–2 (`FEAT-001`–`FEAT-004`, partial `FEAT-005`), `ADR-001`–`ADR-010`, Migrations `0001`–`0004`, and `245` passing backend tests.
- **Accepted Architecture:** [Milestone 3 Stage 0 Architecture Review](MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md) (`ADR-011`–`ADR-013`, superseding `ADR-005` and `ADR-007`).
- **Next Gate:** Merge documentation-only PR `#11` into `main`, then begin authorized Stage 3.1 (`FEAT-005` FIFO & reservation-aware expiry). Stages 3.2 onwards remain subject to stage-by-stage review and authorization.
