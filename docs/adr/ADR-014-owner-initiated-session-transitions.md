# ADR-014: Owner-Initiated Entertainment Session Transitions

- **Decision ID:** ADR-014
- **Title:** Owner-Initiated Entertainment Session Transitions
- **Date:** 2026-12-23
- **Status:** accepted

## Context and Problem

Tymora's controlled entertainment session will be enforced by a separate Windows agent. The dashboard may be closed or disconnected, and the backend cannot assume that a browser-side Pause or Stop action has already stopped local enforcement. A direct backend state change could therefore mark a session paused or completed while the agent continues consuming an outstanding lease.

The system needs a clear boundary between an owner's request, the agent's execution, final usage settlement, and the backend's committed session state.

## Options Considered

1. **Dashboard changes session state immediately:** Rejected. It can leave enforcement running and an outstanding lease unsettled.
2. **Backend treats command delivery or acknowledgement as completion:** Rejected. Delivery/acknowledgement does not prove that enforcement stopped or that final usage was reported.
3. **Durable backend command, agent acknowledgement/execution, final report, then backend finalization:** Selected.
4. **Agent alone owns Pause/Stop:** Rejected as the only control path. The owner must be able to initiate a transition from the control plane.

## Decision Taken

1. The owner/dashboard may initiate Pause and Stop commands for an entertainment session.
2. The backend must durably record the command and immediately prevent further lease renewal for that session.
3. The Windows agent acknowledges the command, executes the requested enforcement transition, and submits the final usage report for the outstanding lease.
4. The backend settles the final report through the existing entitlement-specific accounting service before committing the session's final paused/completed state.
5. Command delivery or acknowledgement alone is not proof of successful execution or session finalization.
6. If the agent is unavailable or the final report cannot be reconciled, the session remains transition-pending/recoverable. The backend must not silently discard the lease or invent a zero-second report.
7. The exact command state machine, timeout/retry protocol, durable schema, and owner recovery procedure are specified as proposals in the Stage 3.3 architecture document and require review before implementation.

## Reasoning

This keeps the backend authoritative without pretending it can synchronously control a separate Windows process. Final settlement is the boundary that makes the session transition trustworthy. Durable commands allow the agent to reconnect and safely retry after transient failures.

## Consequences and Trade-Offs

- **Positive:** Owner-initiated control is supported while enforcement remains agent-driven; final session state follows durable usage settlement.
- **Trade-off:** Pause/Stop may remain pending while the agent is offline. The UI must communicate pending state rather than claiming immediate success.
- **Implementation boundary:** This ADR records the high-level owner-approved direction only. Detailed protocol choices remain subject to Stage 3.3 architecture approval.
