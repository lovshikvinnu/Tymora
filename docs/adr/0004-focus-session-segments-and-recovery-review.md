# ADR-0004: Focus Session Segments, Single Open Session, and Recovery Review

- **Status:** Accepted
- **Date:** 2026-12-19

## Context

Manual focus sessions support `start`, `pause`, `resume`, `complete`, and `cancel`. Recording only a single start/end timestamp on `focus_sessions` makes pause periods harder to audit and increases risk when sessions are interrupted by laptop sleep, crashes, or unexpected restarts.

## Decision

1. **Single Non-Terminal Focus Session:** At most one non-terminal focus session (`active`, `paused`, or `needs_review`) may exist at a time, enforced in both service logic and database constraints.
2. **Separate `focus_session_segments` Table:** Every continuous active work interval is stored as a row in `focus_session_segments` (`started_at`, `ended_at`, `duration_seconds`). Pausing closes the current open segment; resuming opens a new segment. Paused periods have no segments and never earn rewards.
3. **Idempotent Completion:** Completing a session requires an `Idempotency-Key` and is guarded against duplicate reward grants.
4. **Recovery Review for Interrupted Sessions:** Interrupted sessions (e.g., abandoned across server restarts, exceeding safe session age, or interrupted while active) must enter recovery review (`needs_review`) rather than silently earning credits for unverified wall-clock time.

## Consequences

- Clear, auditable history of active vs paused intervals.
- Protects wallet integrity against accidental multi-hour credit inflation from laptop sleep or forgotten timers.
