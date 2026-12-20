# Tymora Known Issues & Environment Notes

**Last Updated:** 2026-12-20

---

## Active Environment Notes & Limitations

1. **Windows Python Launcher Tag for Python 3.12 (`ENV-001`):**
   - The host has Python `3.14.5` as default (`py -3.14`) and `uv`-managed Python `3.12.13` registered under `-V:Astral/CPython3.12.13` (`py -3.12` returns "No suitable Python runtime found").
   - **Mitigation:** `.venv` was created using `py -V:Astral/CPython3.12.13 -m venv .venv` and confirmed as `Python 3.12.13`. Documented in [DEVELOPMENT_SETUP.md](../engineering/DEVELOPMENT_SETUP.md) and [TROUBLESHOOTING.md](../engineering/TROUBLESHOOTING.md).
2. **Alembic Expression-Index Reflection Warning & Online-Only Migrations (`DB-001`):**
   - `alembic check` / `--autogenerate` emits `UserWarning` / `SAWarning` skipping reflection of the two constant-expression partial unique indexes (`uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open`) because SQLite expression indexes cannot be reflected by SQLAlchemy.
   - Migrations `0002_wallet_tx_sign_invariant`, `0003_focus_policy_reassignment_audit`, and `0004_focus_persisted_duration_bounds` explicitly require online execution because historical-data preflight queries run before schema batch rebuilds (`--sql` raises a clear `RuntimeError`).
   - **Mitigation:** Both indexes are explicitly included in `89e152c6d99e_initial_v0_1_schema.py` and verified directly against `sqlite_master` and `IntegrityError` tests in [test_database.py](../../backend/tests/test_database.py).
3. **Starlette `httpx` Deprecation Warning (`TEST-001`):**
   - `fastapi 0.168.3` / `starlette 1.11.1` emits `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead` when running `TestClient`. Tests run cleanly with `httpx==0.29.0`.
4. **Milestone 2 Complete; Milestone 3 & Dashboard Pending (`IMPL-001`):**
   - Milestone 2 Stages 1–6 are implemented and verified: DB/migration hardening (`0002`, `0003`, `0004`), FastAPI lifespan (with default policy seed and `recover_interrupted_focus_sessions`), `app.state` DB dependencies, 7-day `idempotency_service` infrastructure, wallet repositories, atomic earning (`earn_credits` / `earn_credits_in_tx`), write-path expiry materialization, strictly read-only `/wallet*`, pure `reward_service.calculate_reward()`, `GET`/`PUT /api/v1/policy` (`Q1`–`Q4`), all 9 `/api/v1/sessions*` focus lifecycle, 4h Commit-Before-409 recovery, `ADR-010` mutual exclusion, and review endpoints (`Q1`–`Q6` documented in `docs/planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md`), plus Stage 6 cross-stage integration & regression verification (`test/007-milestone2-stage6-integration`). Milestone 3 (`FEAT-005` FIFO spending & `FEAT-006` entertainment endpoints) and `dashboard/` (`FEAT-007`) remain pending/deferred.
5. **Permanent Wallet Ledger Idempotency & Replay Boundaries (`IMPL-002`):**
   - **Positive-earning permanent replay contract:** `wallet_transactions` permanently enforces one `earn` per `focus_session_id` and unique `(transaction_type, idempotency_key)` for positive earnings even after 7-day `idempotency_records` cache expiry, without permanently storing a full request payload hash or requested/forfeited amounts. When the 7-day cache is unavailable, `wallet_service.earn_credits` replays `credited_seconds` from the ledger and returns `requested_reward_seconds = null` and `forfeited_seconds = null` (`replayed = true`) rather than inventing unavailable historical values.
   - `wallet_transactions` permanent positive-earning protection (`IMPL-002`) still replays `requested_reward_seconds = null` and `forfeited_seconds = null` on direct `wallet_service.earn_credits` calls once the 7-day `idempotency_records` cache expires; **Stage 5 closes the focus-endpoint zero-credit replay gap** by persisting terminal `focus_sessions.status = 'completed'` atomically inside the same `BEGIN IMMEDIATE` transaction so post-7d retries fail cleanly with `409 INVALID_STATE_TRANSITION`.
6. **Git Repository Hash Format & Branch State (`GIT-001`):**
   - The GitHub repository uses `object-format=sha256`.
   - `origin/main` is the default branch (PR `#1` merged at `c91e71a`; PR `#2` merged at `3843e94`; PR `#3` merged at `e14a5dc`; PR `#4` merged at `788a98f`; PR `#5` merged at `16a7a43`; PR `#6` merged at `b0b3912`; PR `#8` merged at `2868078`; PR `#9` merged at `dd6355f`). The accepted Stage 5 architecture decision record is preserved at `docs/planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md`; the former documentation-only PR `#7` was closed after its remaining documentation was integrated into `main`. Milestone 2 is complete; Milestone 3 work remains pending/deferred.
