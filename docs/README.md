# Tymora Documentation Hub

Welcome to the **Tymora** engineering and product documentation ecosystem.  
Tymora follows **Documentation-First Development**: documentation is maintained alongside code and must always reflect the actual state of the repository.

---

## 5-Minute Onboarding Path

New contributors and AI coding agents should read in this order:

1. **Product & Scope:** [Product Vision](planning/PRODUCT_VISION.md) → [Requirements](planning/REQUIREMENTS.md) → [Roadmap](planning/ROADMAP.md)
2. **Current State & Active Task:** [Current Handoff](handoffs/CURRENT_HANDOFF.md) → [Implementation Status](implementation/IMPLEMENTATION_STATUS.md)
3. **Architecture & Decisions:** [System Overview](architecture/SYSTEM_OVERVIEW.md) → [Architecture](architecture/ARCHITECTURE.md) → [ADR Index](decisions/ADR/README.md) → [Pending Decisions](decisions/PENDING_DECISIONS.md)
4. **Specs & Environment:** [API Spec](api/API_SPEC.md) → [Database Design](database/DATABASE.md) → [Development Setup](engineering/DEVELOPMENT_SETUP.md) → [Coding Standards](engineering/CODING_STANDARDS.md)

---

## Documentation Map

| Area | Directory / File | Purpose |
| --- | --- | --- |
| **Architecture** | [architecture/SYSTEM_OVERVIEW.md](architecture/SYSTEM_OVERVIEW.md) | High-level topology, Lovshik Hub independence, future clients |
| | [architecture/ARCHITECTURE.md](architecture/ARCHITECTURE.md) | Modular monolith design, layer boundaries, core principles |
| | [architecture/COMPONENTS.md](architecture/COMPONENTS.md) | Detailed responsibility matrix per backend/frontend module |
| | [architecture/DATA_FLOW.md](architecture/DATA_FLOW.md) | Session, reward, entertainment spend, and expiry flows |
| | [architecture/SECURITY.md](architecture/SECURITY.md) | Localhost threat model, Host/Origin/CORS/CSRF controls |
| **Planning** | [planning/PRODUCT_VISION.md](planning/PRODUCT_VISION.md) | Philosophy (**Work → Earn → Enjoy**) and long-term vision |
| | [planning/ROADMAP.md](planning/ROADMAP.md) | Release milestones (v0.1 vs future scope) |
| | [planning/FEATURE_BACKLOG.md](planning/FEATURE_BACKLOG.md) | Feature lifecycle tracker (with standardized statuses) |
| | [planning/RELEASE_PLAN.md](planning/RELEASE_PLAN.md) | Release gates and v0.1 readiness checklist |
| | [planning/REQUIREMENTS.md](planning/REQUIREMENTS.md) | Functional & non-functional requirements |
| **Engineering** | [engineering/DEVELOPMENT_SETUP.md](engineering/DEVELOPMENT_SETUP.md) | Local Python 3.12, `.env`, backend & Vite setup |
| | [engineering/CODING_STANDARDS.md](engineering/CODING_STANDARDS.md) | Code quality, layer rules, documentation-first policy |
| | [engineering/TESTING_STRATEGY.md](engineering/TESTING_STRATEGY.md) | Test expectations and verification discipline |
| | [engineering/DEPLOYMENT.md](engineering/DEPLOYMENT.md) | Lovshik Hub deployment and future mini-PC migration |
| | [engineering/TROUBLESHOOTING.md](engineering/TROUBLESHOOTING.md) | Common environment and SQLite/Vite diagnostics |
| **Contracts** | [api/API_SPEC.md](api/API_SPEC.md) | REST `/api/v1` specification |
| | [database/DATABASE.md](database/DATABASE.md) | SQLite WAL + SQLAlchemy 2.x schema & ledger rules |
| **Decisions** | [decisions/ADR/README.md](decisions/ADR/README.md) | Accepted Architecture Decision Records (immutable) |
| | [decisions/PENDING_DECISIONS.md](decisions/PENDING_DECISIONS.md) | Unresolved edge decisions awaiting sign-off |
| **Handoffs** | [handoffs/CURRENT_HANDOFF.md](handoffs/CURRENT_HANDOFF.md) | Active context for seamless engineer/agent takeover |
| **Implementation** | [implementation/IMPLEMENTATION_STATUS.md](implementation/IMPLEMENTATION_STATUS.md) | Planned vs Implemented vs Tested vs Released matrix |
| | [implementation/CHANGELOG.md](implementation/CHANGELOG.md) | Concise user-facing change history |
| | [implementation/FEATURE_LOG.md](implementation/FEATURE_LOG.md) | Detailed engineering milestone log |
| **Testing** | [testing/TEST_PLAN.md](testing/TEST_PLAN.md) | Test plan mapped to v0.1 acceptance criteria |
| | [testing/TEST_RESULTS.md](testing/TEST_RESULTS.md) | Executed test results ledger |
| | [testing/KNOWN_ISSUES.md](testing/KNOWN_ISSUES.md) | Known gaps, limitations, and environment notes |

---

## Documentation as a Development Gate

No implementation milestone is complete until:
1. Code implementation is finished.
2. Automated tests are executed and recorded honestly in [testing/TEST_RESULTS.md](testing/TEST_RESULTS.md).
3. Affected architecture, API, database, implementation status, and feature log docs are synchronized.
4. Known issues and [handoffs/CURRENT_HANDOFF.md](handoffs/CURRENT_HANDOFF.md) are updated.
