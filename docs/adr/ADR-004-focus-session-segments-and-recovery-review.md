# ADR-004: Single Non-Terminal Focus Session, Segments Table, and Recovery Review

- **Decision ID:** ADR-004
- **Title:** Single Non-Terminal Focus Session, Segments Table, and Recovery Review
- **Date:** 2026-12-19
- **Status:** accepted

## Context and Problem

Manual focus sessions support `start`, `pause`, `resume`, `complete`, and `cancel`. Storing only `started_at` and `ended_at` on `focus_sessions` obscures paused gaps and risks silently awarding credits for hours when a laptop sleeps or the backend restarts unexpectedly.

## Options Considered

1. **Allow multiple concurrent focus sessions** with a single accumulated seconds integer column.
2. **Enforce single open focus session + separate `focus_session_segments` table + `needs_review` recovery flow**.

## Decision Taken

Allow at most **one non-terminal focus session** (`active`, `paused`, or `needs_review`) at a time. Store each continuous active work interval in a separate `focus_session_segments` table so paused periods never create segments and never earn rewards. Require idempotent completion (`Idempotency-Key`) and route interrupted sessions into a recovery review state (`needs_review`) rather than silently granting credits.

## Reasoning

- Explicit segment rows provide a verifiable timeline of active work intervals and prevent paused time from leaking into reward math.
- Recovery review protects wallet integrity against laptop sleep, crashes, or forgotten timers.
- Restricting to one open focus session simplifies UX and eliminates ambiguous overlapping productivity claims.

## Consequences and Trade-Offs

- **Positive:** Auditable active-time accounting and protection against accidental over-rewarding.
- **Trade-off:** Requires defining interruption detection thresholds and a recovery-review UI/endpoint before v0.1 completion (finalized in [ADR-008](ADR-008-interrupted-focus-recovery-and-audit.md)).
