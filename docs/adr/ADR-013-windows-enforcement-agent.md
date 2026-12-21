# ADR-013: Windows Enforcement Agent, Device Authentication, and Failure Boundaries

- **Decision ID:** ADR-013
- **Title:** Windows Enforcement Agent, Device Authentication, and Failure Boundaries
- **Date:** 2026-12-20
- **Status:** accepted

## Context and Problem

Tymora's backend is independent of the monitored Windows laptop. Automatic app cutoff therefore requires a local enforcement process that can continue operating when the dashboard is closed and can safely enforce only server-authorized time.

The existing localhost security model distinguishes browser requests from trusted local services, but `X-Tymora-Request` is a CSRF marker, not an agent identity or credential.

## Options Considered

1. **Dashboard-only enforcement:** Rejected because the browser can be closed and does not reliably control native Windows apps.
2. **Backend directly controls the user's Windows processes:** Rejected because the backend may move to a separate Lovshik Hub server.
3. **Separate least-privilege Windows agent with per-device credentials and bounded server leases:** Selected.
4. **Kernel/administrator-level tamper-resistant enforcement:** Deferred; too broad for the first Windows release and carries elevated privilege and recovery risks.

## Decision Taken

### Responsibility and scope

1. Build a separate Windows user-space enforcement agent. It is not part of the FastAPI backend process and does not require the dashboard to remain open.
2. Milestone 3 scope is explicitly configured Windows desktop applications only. Website/browser blocking and Android enforcement are later milestones.
3. The user chooses the exact application targets. The agent observes only the configured executable/process identities and whether they are running; it does not collect titles, page contents, screenshots, keystrokes, messages, or documents.
4. If several configured applications run concurrently, they share one entertainment allowance; elapsed time is counted once.
5. The backend owns policy, session state, wallet, extension approval, and debt. The agent only enforces leases issued by the backend and reports bounded usage.

### Device authentication

1. Each enrolled agent receives a distinct, high-entropy device credential through a one-time enrollment flow. The owner generates a short-lived enrollment token using a trusted local administrative bootstrap command and provides it to the agent; Milestone 3 does not expose a browser API that returns reusable enrollment secrets.
2. The backend stores only the enrollment-token verifier/hash and, after redemption, the device-credential verifier/hash. It never stores reusable plaintext tokens or credentials.
3. The Windows agent stores its credential using Windows-protected local storage (DPAPI or an equivalently protected facility).
4. Device credentials support owner-authorized revocation and rotation. Revocation is performed by the dashboard/owner control plane, not by an agent credential. A revoked or unknown device receives no new lease.
5. Agent write requests require device authentication, request replay protection, lease identity, and idempotency where applicable. `X-Tymora-Request` alone never authenticates an agent. An agent cannot revoke another device or elevate its own scope.
6. The browser dashboard never receives or embeds the agent credential.
7. Future remote Lovshik Hub deployment requires authenticated encrypted transport (TLS over the approved private-network boundary) and device-specific authorization.

### Lease, outage, and restart behavior

1. The agent enforces the server-signed/bound lease contract in ADR-011 and may never extend a lease locally.
2. If the backend is unavailable, the agent honors only the remaining part of the last valid lease. It blocks configured apps when that lease expires.
3. No extension can be approved offline.
4. When the agent starts or restarts, it reconciles device, session, and lease state with the backend before allowing configured entertainment apps.
5. Lease usage is persisted locally until acknowledged by the backend. The agent retries the same report idempotently.
6. If a lease cannot be reconciled, the backend fails closed: no new lease or entertainment session is issued until an audited recovery action resolves it. Missing/uncertain usage is not converted into debt.

### Cutoff behavior and privilege

1. At exhaustion, request graceful application close, then enter the configured blocked state and prevent relaunch/continued interaction.
2. Force-termination is opt-in for each app and off by default to protect unsaved work.
3. The agent runs with least privilege. It does not install a kernel driver or silently elevate privileges.
4. This is best-effort user-space enforcement, not tamper-proof system policy. A user with sufficient privileges may stop or bypass the agent. Product messaging must disclose this limitation.

## Reasoning

- A local agent can enforce time limits without coupling the server to the user's desktop.
- Per-device credentials prevent arbitrary local processes from impersonating the agent.
- A bounded lease plus fail-closed expiry prevents offline extension or unbounded local time grants.
- User-selected process allowlists support the intended feature without private-content surveillance.
- Least privilege reduces the risks of a background enforcement service.

## Consequences and Trade-Offs

- **Positive:** Dashboard-independent Windows enforcement, per-device revocation, explicit scope, and well-defined offline behavior.
- **Trade-off:** A user-space agent can be disabled by a sufficiently privileged user and requires an auditable recovery path for missing lease reports.
