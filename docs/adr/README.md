# Architecture Decision Records (ADR)

This directory contains immutable records of significant architectural decisions for **Tymora**.

## Governance Rules

- Never silently alter an `accepted` ADR. If a decision needs to change or be refined, create a new ADR explaining why and mark the prior one `superseded` if replaced.
- Every ADR must include:
  1. Decision ID
  2. Title
  3. Date
  4. Status (`proposed`, `accepted`, `deprecated`, `superseded`)
  5. Context and problem
  6. Options considered
  7. Decision taken
  8. Reasoning
  9. Consequences and trade-offs

## ADR Index

| Decision ID | Title | Date | Status |
| --- | --- | --- | --- |
| [ADR-001](ADR-001-modular-monolith-and-server-independence.md) | Modular Monolith and Lovshik Hub Server Independence | 2026-12-19 | Accepted |
| [ADR-002](ADR-002-synchronous-sqlalchemy-sqlite-wal.md) | Synchronous SQLAlchemy 2.x, SQLite WAL Mode, and Python 3.12 Baseline | 2026-12-19 | Accepted |
| [ADR-003](ADR-003-ledger-credit-lots-and-fifo-expiry.md) | Transaction Ledger, Credit Lots, and Earliest-Expiring-First Allocation | 2026-12-19 | Accepted |
| [ADR-004](ADR-004-focus-session-segments-and-recovery-review.md) | Single Non-Terminal Focus Session, Segments Table, and Recovery Review | 2026-12-19 | Accepted |
| [ADR-005](ADR-005-timed-entertainment-sessions.md) | Timed Entertainment Sessions as the Spending Model | 2026-12-19 | Superseded by ADR-011 |
| [ADR-006](ADR-006-localhost-security-and-csrf-protection.md) | Localhost Binding, Header Validation, and Secret-Free CSRF Protection | 2026-12-19 | Accepted |
| [ADR-007](ADR-007-entertainment-overdraft-and-session-lifecycle.md) | Entertainment Session Lifecycle and v0.1 Overdraft Settlement | 2026-12-19 | Superseded by ADR-011/012 |
| [ADR-008](ADR-008-interrupted-focus-recovery-and-audit.md) | Interrupted Focus Session Recovery Triggers and Audit Trail | 2026-12-19 | Accepted |
| [ADR-009](ADR-009-dependency-management-and-lockfiles.md) | Dependency Separation, Python 3.12 Pinning, and Lockfile Governance | 2026-12-19 | Accepted |
| [ADR-010](ADR-010-focus-entertainment-mutual-exclusion.md) | Focus and Entertainment Session Mutual Exclusion | 2026-12-19 | Accepted |
| [ADR-011](ADR-011-server-authoritative-entertainment-entitlements.md) | Server-Authoritative Entertainment Entitlements and Automatic Cutoff | 2026-12-20 | Accepted |
| [ADR-012](ADR-012-explicit-extension-debt-accounting.md) | Explicit Entertainment Extensions and Separate Debt Accounting | 2026-12-20 | Accepted |
| [ADR-013](ADR-013-windows-enforcement-agent.md) | Windows Enforcement Agent, Device Authentication, and Failure Boundaries | 2026-12-20 | Accepted |
| [ADR-014](ADR-014-dashboard-controlled-session-transitions.md) | Dashboard-Controlled Entertainment Session Transitions | 2026-12-23 | Accepted (contract frozen; Stage 3.3 backend implemented PRs #21–#27, PR #28 T8 integration/release gate merged (`948e5dd`); Stage 3.4 agent & Stage 3.5 dashboard not implemented) |
| [ADR-015](ADR-015-durable-command-delivery-and-idempotency.md) | Durable Agent Command Delivery and Idempotency | 2026-12-23 | Accepted (contract frozen; Stage 3.3 backend implemented PRs #21–#27, PR #28 T8 integration/release gate merged (`948e5dd`); Stage 3.4 agent & Stage 3.5 dashboard not implemented) |
| [ADR-016](ADR-016-agent-request-authentication-and-replay-protection.md) | Agent Request Authentication and Replay Protection | 2026-12-23 | Accepted (contract frozen; Stage 3.3 backend implemented PRs #21–#27, PR #28 T8 integration/release gate merged (`948e5dd`); Stage 3.4 agent & Stage 3.5 dashboard not implemented) |
| [ADR-017](ADR-017-unresolved-lease-and-command-recovery.md) | Unresolved Lease and Command Recovery | 2026-12-23 | Accepted (contract frozen; Stage 3.3 backend implemented PRs #21–#27, PR #28 T8 integration/release gate merged (`948e5dd`); Stage 3.4 agent & Stage 3.5 dashboard not implemented) |
| [ADR-018](ADR-018-device-hmac-and-ed25519-lease-signing.md) | Device HMAC Credentials and Ed25519 Lease Signing | 2026-12-23 | Accepted (Stage 3.3 contract; PR #28 T8 integration/release gate merged (`948e5dd`)) |
| [ADR-019](ADR-019-windows-agent-runtime-enforcement-and-ipc.md) | Windows Agent Runtime, Enforcement UX, Device Status, and Local IPC | 2026-12-26 | Accepted architecture; Stage 3.4 implementation in progress |
| [ADR-020](ADR-020-windows-agent-local-sqlite-persistence.md) | Standard-Library SQLite WAL Persistence for the Standalone Windows Agent | 2026-12-26 | Proposed (Stage 3.4 Batch 01 — Slice G; does not alter ADR-002) |
