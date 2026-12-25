# Tymora Known Issues & Environment Notes

**Last Updated:** 2026-12-25

---

## Active Environment Notes & Limitations

1. **Windows Python Launcher Tag for Python 3.12 (`ENV-001`):**
   - The host has Python `3.14.5` as default (`py -3.14`) and `uv`-managed Python `3.12.13` registered under `-V:Astral/CPython3.12.13` (`py -3.12` returns "No suitable Python runtime found").
   - **Mitigation:** `.venv` was created using `py -V:Astral/CPython3.12.13 -m venv .venv` and confirmed as `Python 3.12.13`. Documented in [DEVELOPMENT_SETUP.md](../engineering/DEVELOPMENT_SETUP.md) and [TROUBLESHOOTING.md](../engineering/TROUBLESHOOTING.md).
2. **Alembic Expression-Index Reflection Warning & Online-Only Migrations (`DB-001`):**
   - `alembic check` / `--autogenerate` emits `UserWarning` / `SAWarning` skipping reflection of the two constant-expression partial unique indexes (`uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open`) because SQLite expression indexes cannot be reflected by SQLAlchemy.
   - Migrations `0002_wallet_tx_sign_invariant`, `0003_focus_policy_reassignment_audit`, `0004_focus_persisted_duration_bounds`, `0005_wallet_fifo_and_lease_reservations`, and `0006_debt_accounting_and_extensions` explicitly require online execution because historical-data preflight (and `0005`/`0006` index verification & downgrade safety checks) run before schema batch rebuilds (`--sql` raises a clear `RuntimeError`).
   - **Mitigation:** Both indexes are explicitly included in `89e152c6d99e_initial_v0_1_schema.py` and verified directly against `sqlite_master` and `IntegrityError` tests in [test_database.py](../../backend/tests/test_database.py).
3. **Starlette `httpx` Deprecation Warning (`TEST-001`):**
   - `fastapi 0.168.3` / `starlette 1.11.1` emits `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead` when running `TestClient`. Tests run cleanly with `httpx==0.29.0`.
4. **Milestone 3 Stage 3.3 PR A–F Merged; PR G (T7) Open for Review; PR H Pending Gate (`IMPL-001`):**
   - Milestone 2 (`PR #9`), Stage 0 (`PR #11`), Stage 3.1 (`PR #12`), Stage 3.2 `T1`–`T6` (`PRs #14`–`#19`), Stage 3.3 architecture baseline (`PR #20`), PR A (`#21`, `e7026ddd`), PR B (`#22`, `a230614`), PR C (`#23`, `b0cb31d`), PR D (`#24`, `0e96818`), PR E (`#25`, `09c2c85`), and PR F (`#26`, `d1e6a2a`) are merged into `main`. PR G (`feat/m3-stage-3-3-pr-g-recovery-reconciler`) passed `447` backend tests locally (**no GitHub Actions CI is configured**).
   - **Deferred scope still unimplemented:** PR H (integration/release gate), Stage 3.4 (`FEAT-103` Windows enforcement agent), and Stage 3.5 (`FEAT-007` dashboard) remain unimplemented and gated on stage-by-stage review and owner authorization.
   - **PR G operational notes:** The startup integrity scan verifies table-level `UNIQUE` constraints on `lease_recovery_audits` via `PRAGMA index_list`/`PRAGMA index_info` (since SQLite stores `UniqueConstraint(...)` entries as `sqlite_autoindex_*`) alongside the 6 named partial unique indexes in `sqlite_master`. Normal lifespan shutdown signals `stop_event` and awaits the reconciler task without cancelling an in-flight worker-thread DB tick before `engine.dispose()`.
   - **Focus completion overflow rollback (`IMPL-004`):** `focus_service._settle_completion_reward_in_tx()` validates `raw_reward_seconds <= 2,147,483,647` before settlement, allocation, wallet, or session completion writes and rolls back with `422 VALIDATION_ERROR` on overflow rather than silently truncating rewards.
5. **Permanent Wallet Ledger Idempotency & Replay Boundaries (`IMPL-002`):**
   - **Positive-earning permanent replay contract:** `wallet_transactions` permanently enforces one `earn` per `focus_session_id` and unique `(transaction_type, idempotency_key)` for positive earnings even after 7-day `idempotency_records` cache expiry, without permanently storing a full request payload hash or requested/forfeited amounts. When the 7-day cache is unavailable, `wallet_service.earn_credits` replays `credited_seconds` from the ledger and returns `requested_reward_seconds = null` and `forfeited_seconds = null` (`replayed = true`) rather than inventing unavailable historical values.
   - `wallet_transactions` permanent positive-earning protection (`IMPL-002`) still replays `requested_reward_seconds = null` and `forfeited_seconds = null` on direct `wallet_service.earn_credits` calls once the 7-day `idempotency_records` cache expires; **Stage 5 closes the focus-endpoint zero-credit replay gap** by persisting terminal `focus_sessions.status = 'completed'` atomically inside the same `BEGIN IMMEDIATE` transaction so post-7d retries fail cleanly with `409 INVALID_STATE_TRANSITION`.
6. **Git Repository Hash Format & Branch State (`GIT-001`):**
   - The GitHub repository uses `object-format=sha256`.
   - `origin/main` is the default branch (latest merged: `d1e6a2ae4ae80488ada3033f8484e2020f7bad3d9f649e85d862cc6412715f5c`, `PR #26`). Active branch `feat/m3-stage-3-3-pr-g-recovery-reconciler` holds Stage 3.3 PR G (T7) awaiting independent review; `main` is never modified directly. Pre-existing untracked directories `graphify-out/` and `scripts/` are intentionally preserved untracked.
