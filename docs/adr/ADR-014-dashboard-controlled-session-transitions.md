# ADR-014: Dashboard-Controlled Entertainment Session Transitions

- **Decision ID:** ADR-014
- **Date:** 2026-12-23
- **Status:** accepted (architecture contract frozen in PR A; Stage 3.3 backend implemented through PRs #21–#27, PR #28 closed without merge on 2026-12-25; Stage 3.3 release gate is not merged; Stage 3.4 Windows enforcement agent not implemented; Stage 3.5 dashboard not implemented)

## Context and Problem

The dashboard may be closed or disconnected while the Windows enforcement agent continues to own the active local enforcement boundary. A dashboard Pause or Stop action must not make the backend claim that enforcement has stopped before the agent has stopped it and reported final usage.

## Options Considered

1. Finalize the session immediately when the owner clicks Pause/Stop. Rejected: this can discard active lease usage and falsely claim enforcement stopped.
2. Let the agent autonomously decide all session transitions. Rejected: owner intent and session state would be difficult to audit and control.
3. Persist an owner command, require agent acknowledgement and final report, then finalize after settlement. Selected.

## Historical proposal — superseded by the accepted Stage 3.3 binding resolution

1. The authenticated owner/dashboard may request Pause or Stop.
2. The backend persists a command and marks the session transition pending in the same transaction.
3. Pending transition blocks further lease issuance/renewal immediately.
4. The agent acknowledges the command, executes the enforcement stop, and submits the final usage report.
5. The backend settles the persisted lease using the existing wallet or extension service selected by lease entitlement type.
6. The backend finalizes the session only after settlement succeeds.
7. A dashboard request is initially reported as pending; the UI must not show confirmed paused/completed until backend finalization.
8. If the agent disappears or a report is unresolved, the session remains pending/recovery-required. No timeout is a successful transition.

The preceding outline records the original proposal and is retained for decision history only. Its incomplete details are superseded by the accepted [Stage 3.3 Architecture Resolution Addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md), which freezes the command states, acknowledgement/completion deadlines, retry policy, persistence constraints, Pause-to-Stop supersession, atomic completion, and audited recovery semantics. Those contracts are accepted; when this ADR was frozen in PR A, implementation was gated to PR B–H pending separate owner authorization. For current implementation status, see the Status line above and the [Stage 3.3 Architecture Resolution Addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md).

## Consequences and Trade-offs

- Preserves the backend as the source of truth and prevents lease issuance after owner intent.
- Requires durable command storage, polling/retry, idempotency, and an owner recovery path.
- A dashboard action is asynchronous and may remain pending when the agent is offline.
- No false session completion is shown when enforcement or accounting is uncertain.


## Stage 3.3 Binding Resolution

See [Stage 3.3 Architecture Resolution Addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md). Owner routes are `POST /api/v1/entertainment-sessions/{session_id}/pause` and `/stop`; the session remains `active` until the agent's atomic completion or explicit audited waiver. Clean Stop on an already-paused session completes synchronously. Resume (`POST /api/v1/entertainment-sessions/{session_id}/resume`) accepts optional `device_id` (mandatory for legacy `device_id IS NULL` paused sessions; mismatch returns `409 INVALID_STATE_TRANSITION`; atomic bind + resume + ADR-010 check inside `BEGIN IMMEDIATE`, **D1**). Detailed state and API semantics in the addendum are normative and frozen for Stage 3.3 implementation.
