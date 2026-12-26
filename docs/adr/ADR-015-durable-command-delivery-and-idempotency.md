# ADR-015: Durable Agent Command Delivery and Idempotency

- **Decision ID:** ADR-015
- **Date:** 2026-12-23
- **Status:** accepted (architecture contract frozen in PR A; Stage 3.3 backend implemented through PRs #21–#27, PR #28 closed without merge on 2026-12-25; Stage 3.3 release gate is not merged; Stage 3.4 Windows enforcement agent not implemented; Stage 3.5 dashboard not implemented)

## Context and Problem

Agent polling and HTTP responses can be lost, duplicated, delayed, or replayed. A command may be delivered more than once, and a final usage report may be accepted even if its response never reaches the agent. Exactly-once network delivery cannot be assumed.

## Options Considered

1. Depend on one-time delivery and in-memory command state. Rejected: process restarts and lost responses lose the transition.
2. Retry without durable identity. Rejected: retries can create duplicate commands or accounting.
3. Persist command identity, sequence, state, and report/settlement identity; use at-least-once delivery with idempotent processing. Selected.

## Historical proposal — superseded and completed by the accepted Stage 3.3 binding resolution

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


The preceding outline is retained as design history. The accepted [Stage 3.3 Architecture Resolution Addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md) and [API addendum](../api/STAGE_3_3_API_ADDENDUM.md) are normative and freeze the command states, deadlines, retries, supersession, idempotent completion, and renewal cutoff behavior.

## Stage 3.3 Binding Resolution

The binding command states are `pending`, `acknowledged`, `recovery_required`, `completed`, `waived`, and `superseded`. There is no `executing` state. Acknowledgement deadline is 10 seconds after command creation (moves to `recovery_required` if unacknowledged; no second completion timer while unacknowledged); completion deadline is 30 seconds after acknowledgement. Expiry moves to `recovery_required` and never settles or finalizes. Pause may be superseded by Stop. A single `POST /api/v1/agent/commands/{command_id}/complete` request atomically submits final enforcement-stop confirmation and usage report, settles the bound lease, and finalizes the session. On `POST /api/v1/agent/leases/renew`, an eligible prior lease settlement commits and returns HTTP `200` with `next_lease: null`, `cutoff_required: true`, and `denial_reason` (`INSUFFICIENT_CREDITS` or `EXTENSION_NOT_AVAILABLE`, **D2**) when the next lease cannot be issued. See the [resolution addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md).
