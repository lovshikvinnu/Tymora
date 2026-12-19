# ADR-003: Transaction Ledger, Credit Lots, and Earliest-Expiring-First Allocation

- **Decision ID:** ADR-003
- **Title:** Transaction Ledger, Credit Lots, and Earliest-Expiring-First Allocation
- **Date:** 2026-12-19
- **Status:** accepted

## Context and Problem

Tymora requires wallet balances to be derived from the transaction ledger, credits to expire 48 hours (`172,800`s) after earning, spending to consume earliest-expiring credits first, maximum wallet balance (`10,800`s) enforcement, exact integer-second reward calculation (`1:2` ratio above a `60s` cumulative minimum), and `GET` endpoints that never mutate state.

## Options Considered

1. **Single mutable `balance_seconds` column** on a wallet table.
2. **Ledger-only rows without lot tracking** (recomputing FIFO lot remaining balances by replaying all historical events on every read/spend).
3. **Immutable `wallet_transactions` ledger + `credit_lots` + `wallet_allocations`**, with read-only `GET` queries and atomic write-path expiry materialization.

## Decision Taken

Use a three-table ledger architecture (`wallet_transactions`, `credit_lots`, `wallet_allocations`). Every earning (> 0 credited seconds after `10,800`s cap clamping) creates a `credit_lot` expiring 48 hours later. Spending consumes active non-expired lots ordered by `expires_at ASC, created_at ASC`. `GET` endpoints must never mutate wallet state; they filter out `expires_at <= now_utc` at query time, while write transactions materialize `expire` ledger entries atomically. Insufficient balance and mismatched idempotency keys return `HTTP 409`.

## Reasoning

- Mutable counters lose auditability and cannot enforce per-grant 48-hour expiry cleanly.
- Adding `credit_lots` and `wallet_allocations` preserves full ledger auditability while making earliest-expiring-first deduction O(active lots) inside an atomic transaction.
- Keeping `GET` strictly read-only preserves HTTP safety and avoids unexpected database write locks during dashboard polling.

## Consequences and Trade-Offs

- **Positive:** Complete audit trail of every earned, spent, and expired second; exact integer-second accounting; safe `GET` requests.
- **Trade-off:** Slightly richer schema (three wallet tables instead of one) and explicit reconciliation discipline between write-time expiry sweeps and read-time filtering.
