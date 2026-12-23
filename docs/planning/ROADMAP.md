# Tymora Product Roadmap (v0.1 – v1.0)

> **Governance Rule:** Milestones 1–2, Milestone 3 Stage 0, Stage 3.1, and Stage 3.2 T1–T6 are merged into main through PR #19 (be07da5). Stage 3.2 closeout recorded 324 locally passing backend tests; no GitHub Actions CI is configured. Stage 3.3 architecture is documented in [MILESTONE_3_STAGE_3_3_ARCHITECTURE.md](MILESTONE_3_STAGE_3_3_ARCHITECTURE.md) and awaits owner review; **Stage 3.3 implementation is not authorized**. Stages 3.4–3.5 remain gated. Post-Milestone 3 releases (v0.2 through v1.0) remain planned future scope.

---

## Release Status Overview

| Release | Theme | Status | Scope Summary |
| --- | --- | --- | --- |
| **v0.1** | **Core Backend, Controlled Entertainment, Windows Cutoff & Web Dashboard** | **In Progress** *(Milestones 1–2, Stage 0 `PR #11`, Stage 3.1 `PR #12`, and Stage 3.2 `T1`–`T5` `PRs #14`–`#18` merged; `T6` closeout in review; Stages 3.3–3.5 gated per stage)* | Manual focus sessions + segments + recovery review, reward engine, ledger wallet + lots + 48h expiry + FIFO reservations (`Stage 3.1`), explicit extension quotes/confirmations + non-expiring debt + atomic FIFO focus repayment + read-only `/api/v1/debt*` (`Stage 3.2`), controlled entertainment lifecycle & sequential leases (`Stage 3.3`), Windows desktop-app enforcement agent (`FEAT-103`, `Stage 3.4`), Vite/React/TS/Tailwind dashboard (`FEAT-007`, `Stage 3.5`) |
| **v0.2** | **Windows Activity Monitor (Read-Only Telemetry)** | **Planned** *(Deferred)* | Python Windows activity monitoring (`FEAT-101`) observing foreground apps/idle state and reporting verified focus/activity telemetry to `/api/v1` |
| **v0.3** | **Chrome/Edge Browser Extension (MV3 Telemetry)** | **Planned** *(Deferred)* | TypeScript Manifest V3 extension (`FEAT-102`) tracking active tab domains for productive vs entertainment classification |
| **v0.4** | **Browser & Website Blocking Enforcement** | **Planned** *(Deferred)* | Website/browser blocking enforcement (`FEAT-106`) extending zero-credit/exhaustion cutoff beyond configured Windows desktop apps |
| **v0.5** | **Android Companion & Cross-Device Sync** | **Planned** *(Deferred)* | Kotlin Android app (`FEAT-104`), secure remote tunnel/auth boundary, multi-device policy caching and eventual synchronization |
| **v1.0** | **Full Lovshik Hub Server & Intelligence Release** | **Planned** *(Deferred)* | Dedicated always-on Lovshik Hub mini PC/server deployment (`FEAT-105`), automatic activity classification, advanced productivity analytics, and production hardening |

---

## Current Stage — Milestone 3 Stage 3.2 Complete; Stage 3.3 Architecture Review

- **Completed & Merged:** Milestones 1–2 (PR #9), Stage 0 (PR #11), Stage 3.1 (PR #12), and Stage 3.2 T1–T6 (PRs #14–#19). Latest merged main: be07da535c1bbc86fed33269e0a13da887d94818367cc078676145546a7170ff.
- **Verification:** Stage 3.2 T6 reported 62 focused tests and 324 full backend tests passing locally. No GitHub Actions CI is configured.
- **Accepted Architecture:** Stage 0 ADRs ADR-011–ADR-013, plus [ADR-014](../adr/ADR-014-owner-initiated-session-transitions.md) for owner-initiated Pause/Stop commands.
- **Current Gate:** [Stage 3.3 Architecture Proposal](MILESTONE_3_STAGE_3_3_ARCHITECTURE.md) is documentation-only and awaits owner review. Stage 3.3 implementation, migrations, and runtime tests are **not authorized**. Stage 3.4 (Windows agent implementation) and Stage 3.5 (dashboard UI) remain separate gates.
