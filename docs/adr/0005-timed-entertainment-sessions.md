# ADR-0005: Timed Entertainment Sessions as the Spending Model

- **Status:** Accepted
- **Date:** 2026-12-19

## Context

Entertainment credit consumption could be modeled either as an immediate flat deduction (`spend N minutes`) or as a timed entertainment session (`start` and `stop` tracking actual elapsed duration).

## Decision

1. **Timed Entertainment Sessions:** Tymora v0.1 uses **timed entertainment sessions** (`entertainment_sessions`) as the spending model.
2. **Manual Start/Stop in v0.1:** Users manually start and stop an entertainment session via the dashboard/API. Upon stopping, the server computes actual elapsed integer seconds and atomically deducts credits from the wallet using earliest-expiring-first lot allocation.
3. **Out of Scope for v0.1:** Automatic app/browser detection and blocking remain outside v0.1 scope.

## Consequences

- Mirrors the real-time nature of entertainment consumption (`Work → Earn → Enjoy`) and aligns cleanly with future automated Windows/browser trackers.
- Introduces an edge case when an active entertainment session runs past the available wallet balance (flagged in pending decisions for exact stop-time settlement policy).
