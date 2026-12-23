# Tymora Documentation Hub

Welcome to the **Tymora** engineering and product documentation ecosystem.  
Tymora follows **Documentation-First Development**: documentation is part of the definition of done for every milestone and must always reflect the actual state of the repository.

---

## 5-Minute Onboarding Path

New contributors and AI coding agents should read in this order:

1. **Product & Scope:** [Product Vision](planning/PRODUCT_VISION.md) → [Requirements](planning/REQUIREMENTS.md) → [Roadmap (v0.1–v1.0)](planning/ROADMAP.md)
2. **Current State & Active Task:** [Current Handoff](handoffs/CURRENT_HANDOFF.md) → [Implementation Status](implementation/IMPLEMENTATION_STATUS.md)
3. **Architecture & Decisions:** [System Overview](architecture/SYSTEM_OVERVIEW.md) → [Architecture](architecture/ARCHITECTURE.md) → [Security](architecture/SECURITY.md) → [ADR Index](adr/README.md)
4. **Contracts & Setup:** [API Spec](api/API_SPEC.md) → [Database Design](database/DATABASE.md) → [Development Setup](engineering/DEVELOPMENT_SETUP.md) → [Coding Standards](engineering/CODING_STANDARDS.md)

---

## Documentation Map

| Area | Directory / File | Purpose |
| --- | --- | --- |
| **Architecture** | [architecture/SYSTEM_OVERVIEW.md](architecture/SYSTEM_OVERVIEW.md) | Topology, Lovshik Hub independence, future clients |
| | [architecture/ARCHITECTURE.md](architecture/ARCHITECTURE.md) | Modular monolith design, layer boundaries, core principles |
| | [architecture/COMPONENTS.md](architecture/COMPONENTS.md) | Responsibility matrix per backend/frontend module |
| | [architecture/DATA_FLOW.md](architecture/DATA_FLOW.md) | Focus recovery, reward, controlled entertainment leases, explicit extension/debt, and read-only flows |
| | [architecture/SECURITY.md](architecture/SECURITY.md) | Host/Origin/Sec-Fetch-Site/`X-Tymora-Request`/CORS controls & browser vs local service rules |
| | [architecture/STAGE_3_3_SECURITY_ADDENDUM.md](architecture/STAGE_3_3_SECURITY_ADDENDUM.md) | Stage 3.3 route isolation, HMAC and Ed25519 key custody |
| **Planning** | [planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md](planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md) | Stage 3.3 binding decisions and implementation gate |
| | [planning/PRODUCT_VISION.md](planning/PRODUCT_VISION.md) | Philosophy (**Work → Earn → Enjoy**), target users, vision |
| | [planning/ROADMAP.md](planning/ROADMAP.md) | Releases `v0.1` through `v1.0` (Approved vs Planned) |
| | [planning/FEATURE_BACKLOG.md](planning/FEATURE_BACKLOG.md) | Prioritized feature lifecycle tracker |
| | [planning/RELEASE_PLAN.md](planning/RELEASE_PLAN.md) | Release gates and v0.1 milestones (`Stage 3.1` & `Stage 3.2 T1–T5` merged; `3.3–3.5` gated) |
| | [planning/REQUIREMENTS.md](planning/REQUIREMENTS.md) | Functional & non-functional requirements | | Philosophy (**Work → Earn → Enjoy**), target users, vision |
| | [planning/ROADMAP.md](planning/ROADMAP.md) | Releases `v0.1` through `v1.0` (Approved vs Planned) |
| | [planning/FEATURE_BACKLOG.md](planning/FEATURE_BACKLOG.md) | Prioritized feature lifecycle tracker |
| | [planning/RELEASE_PLAN.md](planning/RELEASE_PLAN.md) | Release gates and v0.1 milestones (`Stage 3.1` & `Stage 3.2 T1–T5` merged; `3.3–3.5` gated) |
| | [planning/REQUIREMENTS.md](planning/REQUIREMENTS.md) | Functional & non-functional requirements |
| **Engineering** | [engineering/DEVELOPMENT_SETUP.md](engineering/DEVELOPMENT_SETUP.md) | Python 3.12 setup, `.env`, backend & Vite proxy setup |
| | [engineering/CODING_STANDARDS.md](engineering/CODING_STANDARDS.md) | Layer rules, code standards, permanent documentation rules |
| | [engineering/TESTING_STRATEGY.md](engineering/TESTING_STRATEGY.md) | Unit, integration, security, and E2E test expectations |
| | [engineering/DEPLOYMENT.md](engineering/DEPLOYMENT.md) | Lovshik Hub deployment and mini-PC migration path |
| | [engineering/TROUBLESHOOTING.md](engineering/TROUBLESHOOTING.md) | Python 3.12, SQLite WAL, and CSRF diagnostics |
| **Contracts** | [api/API_SPEC.md](api/API_SPEC.md) | REST `/api/v1` specification |
| | [api/STAGE_3_3_API_ADDENDUM.md](api/STAGE_3_3_API_ADDENDUM.md) | Stage 3.3 owner, device and agent API contracts |
| | [database/STAGE_3_3_DATABASE_ADDENDUM.md](database/STAGE_3_3_DATABASE_ADDENDUM.md) | Stage 3.3 Migration 0007 schema proposal |
| | [database/DATABASE.md](database/DATABASE.md) | SQLite WAL + SQLAlchemy 2.x schema & ledger rules |
| **Decisions** | [adr/README.md](adr/README.md) | Accepted Architecture Decision Records (`ADR-001`–`ADR-018`; `ADR-005` & `ADR-007` superseded; `ADR-014`–`ADR-018` proposed) |
| **Handoffs** | [handoffs/CURRENT_HANDOFF.md](handoffs/CURRENT_HANDOFF.md) | Active context for seamless engineer/agent takeover |
| **Implementation** | [implementation/IMPLEMENTATION_STATUS.md](implementation/IMPLEMENTATION_STATUS.md) | Planned vs Implemented vs Tested vs Released matrix |
| | [implementation/CHANGELOG.md](implementation/CHANGELOG.md) | Concise user-facing change history |
| | [implementation/FEATURE_LOG.md](implementation/FEATURE_LOG.md) | Detailed engineering milestone log |
| **Testing** | [testing/TEST_PLAN.md](testing/TEST_PLAN.md) | Unit, integration, security, and E2E test plan |
| | [testing/TEST_RESULTS.md](testing/TEST_RESULTS.md) | Executed test results ledger |
| | [testing/KNOWN_ISSUES.md](testing/KNOWN_ISSUES.md) | Known issues, environment notes, and limitations |

---

## Documentation as a Development Gate

See [CODING_STANDARDS.md](engineering/CODING_STANDARDS.md) for the 12 permanent documentation rules. No milestone is complete until code, executed tests, schema/API/architecture updates, feature log, known issues, and `CURRENT_HANDOFF.md` are all synchronized.
