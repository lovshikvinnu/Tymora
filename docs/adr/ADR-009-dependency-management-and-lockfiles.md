# ADR-009: Dependency Separation, Python 3.12 Pinning, and Lockfile Governance

- **Decision ID:** ADR-009
- **Title:** Dependency Separation, Python 3.12 Pinning, and Lockfile Governance
- **Date:** 2026-12-19
- **Status:** accepted

## Context and Problem

Backend runtime and test/development dependencies were initially listed together in `backend/requirements.txt` without a pinning strategy, and frontend dependency lockfile rules were not yet formally recorded.

## Options Considered

1. **Single unpinned `requirements.txt`** mixing runtime and dev tools.
2. **Separate `backend/requirements.txt` (runtime) and `backend/requirements-dev.txt` (dev + test, including `-r requirements.txt`) with exact version pinning validated under Python 3.12, plus committed frontend `package-lock.json`.**

## Decision Taken

1. **Backend:** Maintain `backend/requirements.txt` strictly for runtime dependencies and `backend/requirements-dev.txt` (referencing `-r requirements.txt`) for development/testing dependencies. Pin exact versions (`==`) only after validating compatibility in a **Python 3.12** virtual environment.
2. **Frontend:** Commit the npm lockfile (`dashboard/package-lock.json`) once `dashboard/` is scaffolded and avoid unnecessary dependencies.

## Reasoning

- Separates production runtime footprint from test tooling (`pytest`, `httpx`).
- Prevents Python 3.14 host assumptions from breaking Python 3.12 deployments and guarantees reproducible installs via exact pins and committed lockfiles.

## Consequences and Trade-Offs

- **Positive:** Reproducible builds across developer laptops and future Lovshik Hub servers.
- **Trade-off:** Requires running a Python 3.12 validation/pinning pass when `FEAT-001` environment setup begins.
