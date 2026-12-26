# ADR-017: Unresolved Lease and Command Recovery

- **Decision ID:** ADR-017
- **Date:** 2026-12-23
- **Status:** accepted (architecture contract frozen in PR A; Stage 3.3 backend implemented through PRs #21–#27, PR #28 closed without merge on 2026-12-25; Stage 3.3 release gate is not merged; Stage 3.4 Windows enforcement agent not implemented; Stage 3.5 dashboard not implemented)

## Context and Problem

An agent may disappear after receiving a lease or a Pause/Stop command. The backend may not know the exact final usage. Automatically treating a missing report as zero usage would fabricate a result; automatically treating it as extension usage would fabricate debt.

## Options Considered

1. Automatically settle missing reports as zero. Rejected: zero usage is not evidence.
2. Automatically convert uncertain extension usage into debt. Rejected: debt requires accepted actual usage under a valid extension lease.
3. Keep the lease unresolved until evidence-backed reconciliation or explicit audited owner waiver. Selected.

## Historical proposal — superseded by the accepted Stage 3.3 recovery contract

- A missing report remains unresolved and blocks further lease issuance for the session.
- No timeout creates a synthetic zero-second report or debt.
- Evidence-backed recovery accepts the original report from the bound device and uses the ordinary entitlement-specific settlement service.
- If evidence cannot be recovered, an authenticated owner may explicitly waive/resolve the uncertainty through a dedicated audited operation.
- A waiver preserves the original lease, command, and report history; records owner identity, reason, and timestamp; and uses a purpose-built service operation to release reservations or extension exposure without inventing usage.
- Extension authorization release/revocation remains blocked while an associated lease is unresolved.
- Recovery and normal settlement serialize under `BEGIN IMMEDIATE`; duplicate recovery requests are idempotent and stale reports cannot overwrite a resolved lease.
- Server restart does not auto-finalize a pending command or unresolved lease.

## Historical open questions — resolved by the accepted Stage 3.3 recovery contract

These questions were open in the original proposal and are now resolved by the accepted [Stage 3.3 Architecture Resolution Addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md), [database addendum](../database/STAGE_3_3_DATABASE_ADDENDUM.md), and [API addendum](../api/STAGE_3_3_API_ADDENDUM.md). D3 freezes explicit `target_action` for command-less waiver, immutable audit constraints, confirmation and review-note requirements, wallet/extension accounting behavior, and late-report rejection. Revocation policy is also frozen: decommission permits only the exact pre-revocation final completion with same-key idempotent replay; compromise blocks all post-revocation requests and requires owner waiver for unresolved leases.

## Consequences and Trade-Offs

- Uncertainty remains visible and may require owner action.
- No false usage, credit consumption, or debt is created.
- Recovery requires durable audit records and careful transactional design.


The preceding proposal and open-question list are retained as historical context only; they are not current requirements. The accepted binding documents cited above are normative.

## Stage 3.3 Binding Resolution

Owner waiver requires explicit confirmation and a mandatory trimmed review note (1–1000 characters). A command-less waiver requires explicit `target_action: "pause" | "stop"` (no inference; contradiction with an active command returns `409`; enforced by `ck_lease_recovery_audits_action`, `ck_lease_recovery_audits_target_action`, and `ck_lease_recovery_audits_action_target_consistency`, **D3**). Wallet waiver releases active reservations, calls `wallet_service.materialize_expired_lots()` in the same transaction, and creates no report/spend. Extension waiver creates no DebtLot and does not increase consumed seconds; Pause retains unused authorization, Stop releases it via `debt_service.release_extension_authorization_in_tx()`. Waived leases reject late reports. Revoked-device handling distinguishes reason: `decommission` permits only the exact pre-revocation final report/completion with same-key idempotent replay, while `compromise` hard-blocks all post-revocation requests and requires owner waiver. Startup recovery is read-only and never auto-settles or finalizes. See the [resolution addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md).
