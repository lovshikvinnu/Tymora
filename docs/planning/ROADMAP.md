# Tymora Product Roadmap (v0.1 – v1.0)

> **Governance Rule:** Milestone 1, Milestone 2 (`v0.1` core backend), Milestone 3 Stage 0 (`PR #11`, `ADR-011`–`013`), Milestone 3 Stage 3.1 (`PR #12` @ `ebeda64`), and Milestone 3 Stage 3.2 `T1`–`T5` (`PRs #14`–`#18` up to `7b3a471`) are merged into `main`, with Stage 3.2 `T6` verification & documentation closeout completed locally (`324` passing backend tests) on `docs/m3-stage-3-2-t6-closeout` pending review. **Stages 3.3 onwards** (controlled entertainment session lifecycle & agent leases, `FEAT-103` Windows enforcement agent, `FEAT-007` dashboard) remain **unimplemented** and subject to stage-by-stage architecture review and owner authorization. Post-Milestone 3 releases (`v0.2` through `v1.0`) remain **planned future scope**. No GitHub Actions CI is configured.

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

## Current Stage — Milestone 3 Stage 3.2 Verified (`T1`–`T5` Merged; `T6` Closeout Pending Review)
- **Completed & Merged:** Milestones 1–2 (`FEAT-001`–`FEAT-004`), Milestone 3 Stage 0 (`PR #11` @ `0da86a5`), Milestone 3 Stage 3.1 (`FEAT-005` FIFO spending, lot reservations, `S + A + O_unreserved` cap headroom, durable `0s` settlement, `Migration 0005`, merged in `PR #12` @ `ebeda64`), and Milestone 3 Stage 3.2 `T1`–`T5` (`PRs #14`–`#18` up to `7b3a471`: `Migration 0006`, `EntertainmentPolicy` bootstrap, quote/confirm & debt ledger services, atomic FIFO focus reward repayment, and extension/debt HTTP APIs), with `324` passing local backend tests (no GitHub Actions CI configured).
- **Accepted Architecture:** [Milestone 3 Stage 0 Architecture Review](MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md) (`ADR-011`–`ADR-013`, superseding `ADR-005` and `ADR-007`) and [Milestone 3 Stage 2 Architecture & Plan](MILESTONE_3_STAGE_2_ARCHITECTURE.md).
- **Next Gate:** Independent review and merge of the Stage 3.2 `T6` closeout PR, followed by **Stage 3.3 architecture & planning review** (Controlled Entertainment Lifecycle & Agent Leases). Stage 3.3 onwards remain unimplemented and subject to stage-by-stage review and owner authorization.
