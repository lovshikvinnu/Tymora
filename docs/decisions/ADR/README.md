# Architecture Decision Records (ADR)

This directory contains immutable records of significant architectural decisions for **Tymora**.

## Governance Rules

- Never silently alter an `accepted` ADR. If a decision must change, create a new ADR that supersedes the old one and explain why.
- Every ADR must record:
  1. Decision ID
  2. Title
  3. Date
  4. Status (`proposed`, `accepted`, `deprecated`, `superseded`)
  5. Context and problem
  6. Options considered
  7. Decision taken
  8. Reasoning
  9. Consequences and trade-offs
- Unresolved questions live separately in [Pending Architecture Decisions](../PENDING_DECISIONS.md).

## ADR Index

| Decision ID | Title | Date | Status |
| --- | --- | --- | --- |
| [ADR-001](ADR-001-modular-monolith-and-server-independence.md) | Modular Monolith and Lovshik Hub Server Independence | 2026-12-19 | Accepted |
| [ADR-002](ADR-002-synchronous-sqlalchemy-sqlite-wal.md) | Synchronous SQLAlchemy 2.x, SQLite WAL Mode, and Python 3.12 Baseline | 2026-12-19 | Accepted |
| [ADR-003](ADR-003-ledger-credit-lots-and-fifo-expiry.md) | Transaction Ledger, Credit Lots, and Earliest-Expiring-First Allocation | 2026-12-19 | Accepted |
| [ADR-004](ADR-004-focus-session-segments-and-recovery-review.md) | Single Non-Terminal Focus Session, Segments Table, and Recovery Review | 2026-12-19 | Accepted |
| [ADR-005](ADR-005-timed-entertainment-sessions.md) | Timed Entertainment Sessions as the Spending Model | 2026-12-19 | Accepted |
| [ADR-006](ADR-006-localhost-security-and-csrf-protection.md) | Localhost Binding, Header Validation, and Secret-Free CSRF Protection | 2026-12-19 | Accepted |
