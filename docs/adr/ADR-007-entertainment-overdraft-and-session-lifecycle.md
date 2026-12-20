# ADR-007: Entertainment Session Lifecycle and v0.1 Overdraft Settlement

- **Decision ID:** ADR-007
- **Title:** Entertainment Session Lifecycle and v0.1 Overdraft Settlement
- **Date:** 2026-12-19
- **Status:** superseded

## Context and Problem

[ADR-005](ADR-005-timed-entertainment-sessions.md) established manually controlled timed entertainment sessions as the v0.1 spending model. Two operational questions remained: (1) what lifecycle operations and concurrency constraints apply to entertainment sessions, and (2) how to settle a session at `stop` time if elapsed entertainment time exceeds the user's remaining wallet balance.

## Options Considered

1. **Reject `stop` with `HTTP 409` on overdraft**, leaving the session open until more credits are earned.
2. **Allow negative wallet balances** on `stop`.
3. **Single non-terminal entertainment session (`start`, `pause`, `resume`, `stop` without `cancel`) + non-negative overdraft settlement at `stop`.**

## Decision Taken

1. **Lifecycle & Concurrency:**
   - Only **one non-terminal entertainment session** (`active` or `paused`) may exist at a time.
   - Support `start`, `pause`, `resume`, and `stop` using `entertainment_session_segments` so paused periods never consume credits.
   - Do **not** implement a separate `cancel` operation in v0.1; previous consumption must never be erased.
   - Starting a new session requires `available_unexpired_balance > 0` (returns `HTTP 409` otherwise).
2. **v0.1 Overdraft Settlement at `stop`:**
   - Deduct only the available unexpired wallet balance (`min(total_active_seconds, available_balance)`).
   - Close the entertainment session successfully (`completed`).
   - Record actual elapsed duration (`total_active_seconds`), amount successfully deducted (`credits_deducted_seconds`), and excess duration (`overdraft_seconds`).
   - Never allow a negative wallet balance and never leave the session trapped open due to insufficient credits.

## Reasoning

- Blocking `stop` when credits run out would trap the active session open while continuing to accumulate elapsed time.
- Allowing negative balances would break ledger invariants and undermine the **Work → Earn → Enjoy** constraint.
- Disallowing `cancel` in v0.1 prevents erasing real entertainment time already spent; future automatic enforcement (post-v0.1) will prevent entertainment usage from continuing once credits hit zero.

## Consequences and Trade-Offs

- **Positive:** Wallet balance remains strictly non-negative (`>= 0`), sessions always settle cleanly on `stop`, and `overdraft_seconds` preserves full accountability.
- **Trade-off:** In manual v0.1 (without automatic blocking), users can accumulate `overdraft_seconds` if they stop late; automatic cutoff enforcement is planned for future releases.


## Supersession Note (2026-12-20)

This ADR is retained as a historical record. Its former current contract is superseded by ADR-011 and ADR-012. Use the newer accepted ADRs for Milestone 3 behavior. No implemented v0.1 application code was changed by this documentation decision.
