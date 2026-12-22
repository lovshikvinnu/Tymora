# Tymora Known Issues & Environment Notes

**Last Updated:** 2026-12-22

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
4. **Milestone 3 Stage 3.2 `T1`–`T5` Merged (`T6` Closeout Open); Stages 3.3+ Pending Gate (`IMPL-001`):**
   - Milestone 2 Stages 1–6 (`PR #9`), Milestone 3 Stage 0 (`PR #11`), Milestone 3 Stage 3.1 (`PR #12` @ `ebeda64`), and Milestone 3 Stage 3.2 `T1`–`T5` (`PR #14` @ `e0dfeba`, `PR #15` @ `c3f7cf3`, `PR #16` @ `8ac3cce`, `PR #17` @ `a036878`, `PR #18` @ `7b3a471`) are merged into `main`. Latest `T6` verification passed `324` backend tests locally (**no GitHub Actions CI is configured**).
   - **Deferred scope still unimplemented:** Stage 3.3 (`FEAT-006` controlled entertainment HTTP lifecycle `/api/v1/entertainment-sessions*`, agent lease HTTP APIs `/api/v1/agent/leases/*`, `unsettled_missing` recovery endpoints, and `enforcement_devices`), Stage 3.4 (`FEAT-103` Windows enforcement agent), and Stage 3.5 (`FEAT-007` dashboard) remain unimplemented and gated on stage-by-stage review and owner authorization.
   - **Internal service boundary (`IMPL-003`):** Extension lease issuance (`debt_service.issue_extension_lease`), settlement (`debt_service.settle_extension_lease_report`), release (`debt_service.release_extension_authorization`), and revocation (`debt_service.revoke_extension_authorization`) remain strictly service-internal primitives in Stage 3.2 (exposed over HTTP only in Stage 3.3); replay of an extension lease report returns original immutable report/debt-lot identity (`replayed=True`) while authorization/ledger summary fields reflect current database state at replay time.
   - **Focus completion overflow rollback (`IMPL-004`):** `focus_service._settle_completion_reward_in_tx()` validates `raw_reward_seconds <= 2,147,483,647` before settlement, allocation, wallet, or session completion writes and rolls back with `422 VALIDATION_ERROR` on overflow rather than silently truncating rewards.
5. **Permanent Wallet Ledger Idempotency & Replay Boundaries (`IMPL-002`):**
   - **Positive-earning permanent replay contract:** `wallet_transactions` permanently enforces one `earn` per `focus_session_id` and unique `(transaction_type, idempotency_key)` for positive earnings even after 7-day `idempotency_records` cache expiry, without permanently storing a full request payload hash or requested/forfeited amounts. When the 7-day cache is unavailable, `wallet_service.earn_credits` replays `credited_seconds` from the ledger and returns `requested_reward_seconds = null` and `forfeited_seconds = null` (`replayed = true`) rather than inventing unavailable historical values.
   - `wallet_transactions` permanent positive-earning protection (`IMPL-002`) still replays `requested_reward_seconds = null` and `forfeited_seconds = null` on direct `wallet_service.earn_credits` calls once the 7-day `idempotency_records` cache expires; **Stage 5 closes the focus-endpoint zero-credit replay gap** by persisting terminal `focus_sessions.status = 'completed'` atomically inside the same `BEGIN IMMEDIATE` transaction so post-7d retries fail cleanly with `409 INVALID_STATE_TRANSITION`.
6. **Git Repository Hash Format & Branch State (`GIT-001`):**
   - The GitHub repository uses `object-format=sha256`.
   - `origin/main` is the default branch (`PR #1`–`#12`, `PR #13` @ `ca78609`, `PR #14` @ `e0dfeba`, `PR #15` @ `c3f7cf3`, `PR #16` @ `8ac3cce`, `PR #17` @ `a036878`, `PR #18` @ `7b3a471`). Closeout branch `docs/m3-stage-3-2-t6-closeout` holds Stage 3.2 T6 concurrency/HTTP tests and documentation closeout awaiting review; `main` is never modified directly. Pre-existing untracked directories `graphify-out/` and `scripts/` are intentionally preserved untracked.
