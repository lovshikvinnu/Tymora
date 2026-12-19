# ADR-0003: Immutable Ledger, Credit Lots, and Earliest-Expiring-First Allocation

- **Status:** Accepted
- **Date:** 2026-12-19

## Context

Tymora requires:
- Wallet balance calculated from the transaction ledger
- 1:2 work-to-entertainment ratio (`60s` cumulative minimum threshold, exact active integer seconds above threshold)
- `10,800` seconds (180 minutes) maximum wallet balance with excess forfeited at grant time
- `48`-hour credit expiry (`172,800` seconds)
- Earliest-expiring-first spending
- Read-only `GET` endpoints that never mutate wallet state

## Decision

1. **Three-Part Ledger Model:**
   - `wallet_transactions`: immutable append-only ledger (`earn`, `spend`, `expire`).
   - `credit_lots`: created on every `earn` (> 0 credited seconds) with `initial_seconds`, `remaining_seconds`, and `expires_at = earned_at + 48h`.
   - `wallet_allocations`: bridges each `spend` or `expire` transaction to the exact `credit_lots` deducted.
2. **Earliest-Expiring-First Consumption:** Spending queries active non-expired lots ordered by `expires_at ASC, created_at ASC` inside an atomic write transaction.
3. **Non-Mutating GET Reads:** `GET` endpoints (e.g., `GET /api/v1/wallet`) must **never** write to the database. They compute live spendable balance by filtering out lots with `expires_at <= now_utc` in memory/query. Materialized `expire` ledger entries and lot status transitions occur atomically inside write transactions before earn/spend evaluation (or via dedicated maintenance commands, if added later).
4. **Conflict & Error Semantics:** Insufficient balance returns `HTTP 409`. Reusing an `Idempotency-Key` with a mismatched payload returns `HTTP 409`.

## Consequences

- Full auditability of every earned, spent, and expired second without violating HTTP `GET` idempotency/safety.
- Zero floating-point drift because all arithmetic uses integer seconds.
