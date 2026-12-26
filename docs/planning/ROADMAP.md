# Tymora Product Roadmap (v0.1 – v1.0)

> **Governance Rule:** Milestone 1, Milestone 2 (`v0.1` core backend), Milestone 3 Stage 0 (`PR #11`, `ADR-011`–`013`), Milestone 3 Stage 3.1 (`PR #12` @ `ebeda64`), Milestone 3 Stage 3.2 `T1`–`T6` (`PRs #14`–`#19` @ `be07da5`), Stage 3.3 Architecture Baseline (`PR #20` @ `11798bc`), and Stage 3.3 **PR A–G** (`PR #21`–`#27`, latest `f91ec9f`) are merged into `main`. Stage 3.3 **PR H (#28, T8 — Integration & Release Gate)** was closed without merge on 2026-12-25 and is not part of `main`; latest merged Stage 3.3 baseline remains PR #27. Stage 3.4 architecture is documented in ADR-019 and its architecture record; implementation is not authorized. `FEAT-103` Windows enforcement agent (Stage 3.4) and `FEAT-007` dashboard (Stage 3.5) remain **unimplemented** and subject to explicit per-stage owner authorization. Post-Milestone 3 releases (`v0.2` through `v1.0`) remain **planned future scope**. No GitHub Actions CI is configured.

---

## Release Status Overview

| Release | Theme | Status | Scope Summary |
| --- | --- | --- | --- |
| **v0.1** | **Core Backend, Controlled Entertainment, Windows Cutoff & Web Dashboard** | **In Progress** *(Milestones 1–2, Stage 0 `PR #11`, Stage 3.1 `PR #12`, Stage 3.2 `T1`–`T6` `PRs #14`–`#19`, Stage 3.3 architecture baseline `PR #20`, and Stage 3.3 PR A–G `PRs #21`–`#27` @ `f91ec9f` merged; PR H #28 T8 closed without merge; Stage 3.4 architecture accepted but implementation gated; Stage 3.5 gated)* | Manual focus sessions + segments + recovery review, reward engine, ledger wallet + lots + 48h expiry + FIFO reservations (`Stage 3.1`), explicit extension quotes/confirmations + non-expiring debt + atomic FIFO focus repayment + read-only `/api/v1/debt*` (`Stage 3.2`), controlled entertainment lifecycle, sequential leases, durable commands, recovery & reconciler (`Stage 3.3`), Windows desktop-app enforcement agent (`FEAT-103`, `Stage 3.4`), Vite/React/TS/Tailwind dashboard (`FEAT-007`, `Stage 3.5`) |
| **v0.2** | **Windows Activity Monitor (Read-Only Telemetry)** | **Planned** *(Deferred)* | Python Windows activity monitoring (`FEAT-101`) observing foreground apps/idle state and reporting verified focus/activity telemetry to `/api/v1` |
| **v0.3** | **Chrome/Edge Browser Extension (MV3 Telemetry)** | **Planned** *(Deferred)* | TypeScript Manifest V3 extension (`FEAT-102`) tracking active tab domains for productive vs entertainment classification |
| **v0.4** | **Browser & Website Blocking Enforcement** | **Planned** *(Deferred)* | Website/browser blocking enforcement (`FEAT-106`) extending zero-credit/exhaustion cutoff beyond configured Windows desktop apps |
| **v0.5** | **Android Companion & Cross-Device Sync** | **Planned** *(Deferred)* | Kotlin Android app (`FEAT-104`), secure remote tunnel/auth boundary, multi-device policy caching and eventual synchronization |
| **v1.0** | **Full Lovshik Hub Server & Intelligence Release** | **Planned** *(Deferred)* | Dedicated always-on Lovshik Hub mini PC/server deployment (`FEAT-105`), automatic activity classification, advanced productivity analytics, and production hardening |

---

## Current Stage — Stage 3.4 Architecture Baseline (Implementation Not Authorized)
- **Completed & Merged:** Milestones 1–2 (`FEAT-001`–`FEAT-004`), Milestone 3 Stage 0 (`PR #11` @ `0da86a5`), Milestone 3 Stage 3.1 (`FEAT-005`, `PR #12` @ `ebeda64`), Milestone 3 Stage 3.2 `T1`–`T6` (`PRs #14`–`#19` @ `be07da5`), Stage 3.3 Architecture Baseline (`PR #20` @ `11798bc`), and Stage 3.3 **PR A–G** (`#21` `e7026ddd`, `#22` `a230614`, `#23` `b0cb31d`, `#24` `0e96818`, `#25` `09c2c85`, `#26` `d1e6a2a`, `#27` `f91ec9f`).
- **Accepted Architecture:** [Milestone 3 Stage 0 Architecture Review](MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md) (`ADR-011`–`ADR-013`, superseding `ADR-005` and `ADR-007`), [Milestone 3 Stage 2 Architecture & Plan](MILESTONE_3_STAGE_2_ARCHITECTURE.md), [Stage 3.3 Resolution Addendum](MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md) (**D1–D7** frozen), and accepted contract ADRs `ADR-014`–`ADR-018`.
- **Stage 3.3 PR H:** PR #28 was closed without merge; its integration/release-gate work is not part of `main`. PRs #21–#27 remain the merged baseline.\n- **Stage 3.4 Architecture:** [Stage 3.4 Architecture](MILESTONE_3_STAGE_3_4_ARCHITECTURE.md) and [ADR-019](../adr/ADR-019-windows-agent-runtime-enforcement-and-ipc.md) are accepted architecture records. Implementation is separately gated and not authorized.\n- **Stage 3.5:** Dashboard remains separately gated and not authorized.
