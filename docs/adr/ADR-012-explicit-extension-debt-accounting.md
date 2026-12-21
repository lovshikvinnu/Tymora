# ADR-012: Explicit Entertainment Extensions and Separate Debt Accounting

- **Decision ID:** ADR-012
- **Title:** Explicit Entertainment Extensions and Separate Debt Accounting
- **Date:** 2026-12-20
- **Status:** accepted
- **Supersedes:** ADR-007's v0.1 stop-time overdraft settlement

## Context and Problem

ADR-007 preserved a non-negative wallet by deducting the remaining balance at `stop` and recording excess elapsed time as `overdraft_seconds`. That permits an accidental late stop to create an obligation without the user's deliberate approval. Tymora's intended behavior is different: normal entertainment stops at credit exhaustion; only a user-confirmed extension may create debt.

Debt must also remain separate from the wallet ledger. Wallet transaction signs and non-negative balance invariants must not be weakened to represent debt.

## Options Considered

1. **Implicit stop-time overdraft:** Record any uncharged elapsed time as debt. Rejected because late stops and enforcement delays must not create debt.
2. **Negative wallet balance:** Allow the wallet to go below zero and repay it from future rewards. Rejected because it breaks wallet invariants and mixes credit with debt.
3. **Explicit extension authorization and separate append-only debt lots/repayment allocations:** Debt is created only for authorized extension time actually used. Selected.

## Decision Taken

### Explicit extension authorization

1. Extensions are available only after ordinary spendable wallet credit reaches zero.
2. The dashboard uses a two-step flow: create an extension quote/request, then require a separate explicit confirmation of the exact duration before an authorization exists.
3. The confirmation screen shows the added entertainment time, resulting outstanding debt, and productive focus time required to repay it using the reward policy currently in force.
4. The maximum extension is **900 seconds (15 minutes) per authorization**. Maximum outstanding debt is **3,600 seconds (60 minutes)**. These are versioned policy values, not constants embedded in the UI.
5. A request that exceeds either limit is rejected with the allowed maximum shown; it is not silently shortened.
6. Confirming an extension authorizes a bounded amount of additional entertainment time. Unused authorization expires when the entertainment session ends and creates no debt.
7. Debt is created only for actual extension seconds reported against valid ADR-011 leases. A lease overrun, missing report, late stop, backend outage, or agent failure is never automatically converted into debt.
8. At most one extension authorization with unconsumed approved seconds may exist for the single non-terminal entertainment session. Once an authorization is fully consumed, a new quote/confirmation may be used in the same session, subject to the debt-cap check. This prevents stacking unused authorizations without imposing a one-extension-per-session limit.
9. At confirmation, require `outstanding_debt_seconds + active_unconsumed_extension_exposure_seconds + newly_approved_seconds <= 3,600`. Unconsumed authorized extension seconds reserve debt capacity but are **not debt**.
10. When an accepted extension lease report creates a debt lot, the reported seconds are atomically converted from unconsumed authorization exposure into actual debt. When an authorization is fully consumed or the session ends, any unused exposure is reduced to zero/released without creating debt; a new authorization may then be confirmed if limits permit.
11. Extension confirmation and authorization creation are idempotent and atomic under `BEGIN IMMEDIATE`.

### Separate debt ledger

1. Debt is denominated in entertainment seconds and is represented by immutable debt lots created from actual authorized extension usage.
2. Each debt lot is linked to its source extension authorization and the accepted lease-usage report that established the actual amount.
3. Repayments are append-only allocations from a completed focus reward settlement to debt lots, oldest debt first (FIFO).
4. Outstanding debt is derived from debt-lot grants minus repayment allocations. Debt does not expire.
5. Debt does not create `wallet_transactions` rows and never makes the wallet negative.
6. Normal wallet credit lots continue to expire after 48 hours; debt repayment is not reversed by wallet-lot expiry.

### Focus reward settlement

For every completed focus reward, inside the same `BEGIN IMMEDIATE` transaction:

1. Calculate the gross reward using the session's assigned reward policy and existing exact integer-second reward calculation.
2. Apply `min(gross_reward_seconds, outstanding_debt_seconds)` to the oldest debt lots.
3. Only the remainder is eligible for wallet credit.
4. Apply the existing wallet cap to that remainder. The amount actually credited remains `focus_sessions.reward_seconds_granted`; that field is not redefined.
5. Persist a unique focus reward settlement with gross reward, debt repaid, wallet-requested remainder, wallet amount granted, and cap-forfeited remainder. Persist every FIFO debt repayment allocation.
6. When gross reward is smaller than outstanding debt, no wallet credit lot is created. When debt is cleared mid-settlement, only the remaining reward is passed to the existing wallet earn service.
7. Zero-gross-reward completions create no debt repayment and no wallet transaction, while the completed focus-session terminal state continues to prevent duplicate settlement.

### Audit and idempotency

- Extension quotes do not create debt or spend credit.
- Confirmed authorizations are immutable and uniquely tied to the user's idempotent confirmation.
- Actual extension use is derived only from accepted, bounded lease reports.
- Debt lots and repayment allocations are append-only and retain their source links.
- Focus completion and its debt/wallet settlement are one atomic transaction. A retry cannot repay debt or grant wallet credit twice.

## Reasoning

- Explicit confirmation prevents accidental debt.
- Charging only actual authorized extension usage avoids billing for unused time.
- FIFO repayment is deterministic and reconstructable.
- Separate debt records preserve the existing wallet ledger's sign and non-negative-balance guarantees.
- Applying debt before wallet cap ensures productive rewards first honor existing obligations and only residual value can accumulate as spendable entertainment credit.

## Consequences and Trade-Offs

- **Positive:** Clear consent, auditable debt origin and repayment, deterministic settlement, and intact wallet invariants.
- **Trade-off:** Adds extension authorization, debt-lot, reward-settlement, and repayment-allocation records plus new read APIs and dashboard states.
- **Policy defaults:** 900 seconds per extension and 3,600 seconds maximum outstanding debt; later changes require versioned policy updates and audit.
