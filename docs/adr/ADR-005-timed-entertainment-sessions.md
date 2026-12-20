# ADR-005: Timed Entertainment Sessions as the Spending Model

- **Decision ID:** ADR-005
- **Title:** Timed Entertainment Sessions as the Spending Model
- **Date:** 2026-12-19
- **Status:** superseded

## Context and Problem

Entertainment consumption in Tymora v0.1 could either be recorded as an arbitrary manual point-in-time deduction ("spend 30 minutes") or modeled as a timed entertainment session (`start` and `stop`) that measures actual elapsed time.

## Options Considered

1. **Flat point-in-time credit debit** (`POST /wallet/spend` with user-entered duration).
2. **Timed entertainment sessions** (`start` and `stop` recording actual elapsed duration and deducting credits accordingly).

## Decision Taken

Adopt **timed entertainment sessions** (`entertainment_sessions`) as the spending model. In v0.1, users manually start and stop an entertainment session, and the server records actual elapsed integer seconds and deducts credits using earliest-expiring-first allocation. Automatic application/browser monitoring and blocking remain outside v0.1 scope.

## Reasoning

- Aligns the user experience directly with real-time **Work → Earn → Enjoy** time tracking.
- Provides a natural domain abstraction that future Windows/browser trackers can automate later without changing the core wallet model.

## Consequences and Trade-Offs

- **Positive:** Accurate duration-based spending and seamless path toward future automated tracking.
- **Trade-off:** Requires clear lifecycle and overdraft settlement rules when elapsed time exceeds available balance (finalized in [ADR-007](ADR-007-entertainment-overdraft-and-session-lifecycle.md)).


## Supersession Note (2026-12-20)

This ADR is retained as a historical record. Its former current contract is superseded by ADR-011. Use the newer accepted ADRs for Milestone 3 behavior. No implemented v0.1 application code was changed by this documentation decision.
