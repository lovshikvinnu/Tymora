# ADR-015: Durable Agent Command Delivery and Idempotency

- **Decision ID:** ADR-015
- **Date:** 2026-12-23
- **Status:** proposed

## Context and Problem

Agent polling and HTTP responses can be lost, duplicated, delayed, or replayed. A command may be delivered more than once, and a final usage report may be accepted even if its response never reaches the agent. Exactly-once network delivery cannot be assumed.

## Options Considered

1. Depend on one-time delivery and in-memory command state. Rejected: process restarts and lost responses lose the transition.
2. Retry without durable identity. Rejected: retries can create duplicate commands or accounting.
3. Persist command identity, sequence, state, and report/settlement identity; use at-least-once delivery with idempotent processing. Proposed.

## Proposed Decision

- Every owner transition command has a durable UUID, session binding, device binding, per-session sequence, type, status, and timestamps.
- At most one unresolved transition command may exist per session.
- Repeated delivery returns the same command identity and payload.
- Duplicate acknowledgement and execution notifications are idempotent.
- Final reports reference both the command and the persisted lease.
- An identical report replay returns the original settlement. A different report for an already-settled lease is rejected with conflict.
- Stale command responses cannot override a later committed state.
- Command attempts/events should be retained separately from the current command projection.
- Delivery is at-least-once; correctness comes from durable identity, database constraints, and transactional state transitions.

## Consequences and Trade-offs

- Requires command and attempt/event persistence plus cleanup/retention policy.
- The system can recover after process restarts and lost responses.
- The protocol is more complex than a synchronous dashboard request but avoids false finalization and duplicate accounting.
