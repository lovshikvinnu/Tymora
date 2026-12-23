# ADR-017: Unresolved Lease and Command Recovery

- **Decision ID:** ADR-017
- **Date:** 2026-12-23
- **Status:** proposed

## Context and Problem

An agent may disappear after receiving a lease or a Pause/Stop command. The backend may not know the exact final usage. Automatically treating a missing report as zero usage would fabricate a result; automatically treating it as extension usage would fabricate debt.

## Options Considered

1. Automatically settle missing reports as zero. Rejected: zero usage is not evidence.
2. Automatically convert uncertain extension usage into debt. Rejected: debt requires accepted actual usage under a valid extension lease.
3. Keep the lease unresolved until evidence-backed reconciliation or explicit audited owner waiver. Proposed.

## Proposed Decision

- A missing report remains unresolved and blocks further lease issuance for the session.
- No timeout creates a synthetic zero-second report or debt.
- Evidence-backed recovery accepts the original report from the bound device and uses the ordinary entitlement-specific settlement service.
- If evidence cannot be recovered, an authenticated owner may explicitly waive/resolve the uncertainty through a dedicated audited operation.
- A waiver preserves the original lease, command, and report history; records owner identity, reason, and timestamp; and uses a purpose-built service operation to release reservations or extension exposure without inventing usage.
- Extension authorization release/revocation remains blocked while an associated lease is unresolved.
- Recovery and normal settlement serialize under `BEGIN IMMEDIATE`; duplicate recovery requests are idempotent and stale reports cannot overwrite a resolved lease.
- Server restart does not auto-finalize a pending command or unresolved lease.

## Open Decisions

The exact waiver accounting representation, audit schema, owner confirmation UX, and policy for a revoked device submitting an already-issued lease report require owner review.

## Consequences and Trade-Offs

- Uncertainty remains visible and may require owner action.
- No false usage, credit consumption, or debt is created.
- Recovery requires durable audit records and careful transactional design.


## Stage 3.3 Binding Resolution

Owner waiver requires explicit confirmation and a mandatory review note. Wallet waiver releases active reservations, materializes expired lots in the same transaction, and creates no report/spend. Extension waiver creates no DebtLot and does not increase consumed seconds; Pause retains unused authorization, Stop releases it. Waived leases reject late reports. A revoked device may submit only the exact final report for a lease issued before revocation. Startup recovery is read-only and never auto-settles or finalizes. See the [resolution addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md).