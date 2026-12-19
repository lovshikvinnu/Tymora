# ADR-008: Interrupted Focus Session Recovery Triggers and Audit Trail

- **Decision ID:** ADR-008
- **Title:** Interrupted Focus Session Recovery Triggers and Audit Trail
- **Date:** 2026-12-19
- **Status:** accepted

## Context and Problem

[ADR-004](ADR-004-focus-session-segments-and-recovery-review.md) requires interrupted focus sessions to enter `needs_review` rather than silently awarding credits. Exact transition triggers, restart behavior for paused sessions, permitted review actions, and auditability rules needed formal definition.

## Options Considered

1. **Silently auto-complete interrupted sessions** using wall-clock timestamps.
2. **Silently discard interrupted sessions** on restart.
3. **Explicit `needs_review` triggers (server restart with open segment, or active segment open > 4 hours) + audited recovery actions (`adjust_and_complete`, `discard_session`).**

## Decision Taken

1. **Interruption Triggers (`needs_review`):**
   - Server restarts while a `focus_session_segments` row is open (`ended_at IS NULL`).
   - An active segment remains open beyond **4 hours** (`14,400` seconds).
2. **Restart Behavior for Paused Sessions:**
   - Sessions in `paused` status remain `paused` across server restarts because they have no open segment.
3. **Recovery Rules & Auditability:**
   - Sessions in `needs_review` cannot earn credits before review (`complete` rejects with `HTTP 409`).
   - Support two explicit review actions: `adjust_and_complete` (requires explicit user-confirmed active duration and a **mandatory review note**) and `discard_session`.
   - Every review action writes an immutable record to `focus_session_review_audits`.

## Reasoning

- Eliminates phantom multi-hour credit grants caused by laptop sleep, crashes, or forgotten timers while preserving legitimate paused sessions.
- Mandatory review notes and `focus_session_review_audits` create an explicit accountability trail for manual adjustments.

## Consequences and Trade-Offs

- **Positive:** Protects wallet integrity without destroying legitimate interrupted work.
- **Trade-off:** Adds a startup recovery check, a 4-hour segment guard, and an additional audit table (`focus_session_review_audits`).
