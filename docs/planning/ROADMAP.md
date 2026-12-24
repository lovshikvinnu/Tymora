# Tymora Product Roadmap (v0.1 – v1.0)

> **Governance Rule:** Milestone 1, Milestone 2 (`v0.1` core backend), Milestone 3 Stage 0 (`PR #11`, `ADR-011`–`013`), Milestone 3 Stage 3.1 (`PR #12` @ `ebeda64`), Milestone 3 Stage 3.2 `T1`–`T6` (`PRs #14`–`#19` @ `be07da5`), Stage 3.3 Architecture Baseline (`PR #20` @ `11798bc`), and Stage 3.3 **PR A–D** (`PR #21`–`#24`, latest `0e96818`) are merged into `main`. Stage 3.3 **PR E (T5 — Sequential Lease Engine)** is implemented pending review/merge (`404/404` local backend tests passing). **PR F–H**, `FEAT-103` Windows enforcement agent (Stage 3.4), and `FEAT-007` dashboard (Stage 3.5) remain **unimplemented** and subject to explicit per-stage owner authorization. Post-Milestone 3 releases (`v0.2` through `v1.0`) remain **planned future scope**. No GitHub Actions CI is configured.

---

## Release Status Overview

| Release | Theme | Status | Scope Summary |
| --- | --- | --- | --- |
| **v0.1** | **Core Backend, Controlled Entertainment, Windows Cutoff & Web Dashboard** | **In Progress** *(Milestones 1–2, Stage 0 `PR #11`, Stage 3.1 `PR #12`, Stage 3.2 `T1`–`T6` `PRs #14`–`#19`, Stage 3.3 architecture baseline `PR #20`, and Stage 3.3 PR A–D `PRs #21`–`#24` @ `0e96818` merged; PR E T5 implemented pending review; PR F–H and Stages 3.4–3.5 gated per stage)* | Manual focus sessions + segments + recovery review, reward engine, ledger wallet + lots + 48h expiry + FIFO reservations (`Stage 3.1`), explicit extension quotes/confirmations + non-expiring debt + atomic FIFO focus repayment + read-only `/api/v1/debt*` (`Stage 3.2`), controlled entertainment lifecycle & sequential leases (`Stage 3.3`), Windows desktop-app enforcement agent (`FEAT-103`, `Stage 3.4`), Vite/React/TS/Tailwind dashboard (`FEAT-007`, `Stage 3.5`) |
| **v0.2** | **Windows Activity Monitor (Read-Only Telemetry)** | **Planned** *(Deferred)* | Python Windows activity monitoring (`FEAT-101`) observing foreground apps/idle state and reporting verified focus/activity telemetry to `/api/v1` |
| **v0.3** | **Chrome/Edge Browser Extension (MV3 Telemetry)** | **Planned** *(Deferred)* | TypeScript Manifest V3 extension (`FEAT-102`) tracking active tab domains for productive vs entertainment classification |
| **v0.4** | **Browser & Website Blocking Enforcement** | **Planned** *(Deferred)* | Website/browser blocking enforcement (`FEAT-106`) extending zero-credit/exhaustion cutoff beyond configured Windows desktop apps |
| **v0.5** | **Android Companion & Cross-Device Sync** | **Planned** *(Deferred)* | Kotlin Android app (`FEAT-104`), secure remote tunnel/auth boundary, multi-device policy caching and eventual synchronization |
| **v1.0** | **Full Lovshik Hub Server & Intelligence Release** | **Planned** *(Deferred)* | Dedicated always-on Lovshik Hub mini PC/server deployment (`FEAT-105`), automatic activity classification, advanced productivity analytics, and production hardening |

---

## Current Stage — Stage 3.3 PR E T5 Sequential Lease Engine (PR F–H Gated)
- **Completed & Merged:** Milestones 1–2 (`FEAT-001`–`FEAT-004`), Milestone 3 Stage 0 (`PR #11` @ `0da86a5`), Milestone 3 Stage 3.1 (`FEAT-005`, `PR #12` @ `ebeda64`), Milestone 3 Stage 3.2 `T1`–`T6` (`PRs #14`–`#19` @ `be07da5`), Stage 3.3 Architecture Baseline (`PR #20` @ `11798bc`), and Stage 3.3 **PR A–D** (`PR #21` `e7026ddd`, `PR #22` `a230614`, `PR #23` `b0cb31d`, `PR #24` `0e96818`).
- **Accepted Architecture:** [Milestone 3 Stage 0 Architecture Review](MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md) (`ADR-011`–`ADR-013`, superseding `ADR-005` and `ADR-007`), [Milestone 3 Stage 2 Architecture & Plan](MILESTONE_3_STAGE_2_ARCHITECTURE.md), [Stage 3.3 Resolution Addendum](MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md) (**D1–D7** frozen), and accepted contract ADRs `ADR-014`–`ADR-018`.
- **Current Gate:** Stage 3.3 **PR E** (T5 — Sequential lease engine) implemented pending review/merge. **PR F–H** and Stages 3.4–3.5 require separate explicit owner authorization per stage.
