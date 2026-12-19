# ADR-010: Focus and Entertainment Session Mutual Exclusion

- **Decision ID:** ADR-010
- **Title:** Focus and Entertainment Session Mutual Exclusion
- **Date:** 2026-12-19
- **Status:** accepted

## Context and Problem

Tymora enforces the **Work → Earn → Enjoy** loop. While [ADR-004](ADR-004-focus-session-segments-and-recovery-review.md) restricts concurrent focus sessions and [ADR-007](ADR-007-entertainment-overdraft-and-session-lifecycle.md) restricts concurrent entertainment sessions, nothing previously prevented a user from having an `active` focus session and an `active` entertainment session running simultaneously (earning credits and spending credits at the exact same moment).

## Options Considered

1. **Allow simultaneous active focus and entertainment sessions** (relying on user self-discipline).
2. **Prevent even paused coexistence** across focus and entertainment sessions.
3. **Service-layer mutual exclusion for actively running (`active`) sessions, allowing paused coexistence.**

## Decision Taken

Enforce **Focus and Entertainment Mutual Exclusion** in the **backend service layer** (never relying solely on frontend UI disabling):

1. Only one focus session may be running at a time.
2. Only one entertainment session may be running at a time.
3. A running (`active`) focus session prevents starting or resuming an entertainment session.
4. A running (`active`) entertainment session prevents starting or resuming a focus session.
5. `paused` sessions do **not** count as actively running.
6. Resuming a `paused` session (either focus or entertainment) must check for an active conflicting session.
7. A `paused` session of one type may coexist with a running session of the other type, but cannot resume until the conflict is resolved.
8. Conflicting requests must return **`HTTP 409 Conflict`**.
9. **Atomic Transaction Requirement (`BEGIN IMMEDIATE`):** Both `start` and `resume` operations for focus and entertainment sessions **must** perform the cross-session conflict query (`SELECT ... WHERE status = 'active'`) and the session/segment state transition within the **exact same** `BEGIN IMMEDIATE` transaction boundary (`immediate_transaction` in [session.py](../../backend/app/database/session.py)).

## Reasoning

- Simultaneous focus and entertainment contradicts the core **Work → Earn → Enjoy** separation and creates ambiguous time accounting.
- Allowing a `paused` session of one type to coexist with an `active` session of the other preserves realistic workflows (e.g., pausing a focus session, taking an entertainment break, stopping entertainment, then resuming focus).
- **Concurrency Race Prevented:** Without `BEGIN IMMEDIATE`, two simultaneous requests (e.g., `POST /sessions` and `POST /entertainment-sessions`, or concurrent `resume` calls) running in `DEFERRED` or separate transactions could both execute their conflict-check `SELECT`, observe no active opposing session before either commits, and then both transition to `active` simultaneously (a check-then-act / TOCTOU race). Acquiring SQLite's write lock upfront via `BEGIN IMMEDIATE` serializes writers so the second transaction only reads after the first has committed or rolled back.

## Consequences and Trade-Offs

- **Positive:** Clean temporal separation between earning and spending; realistic pause/switch workflows remain supported.
- **Trade-off:** Focus and entertainment services must query each other's active-session state inside the same atomic write transaction before `start` or `resume` transitions.
