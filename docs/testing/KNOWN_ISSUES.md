# Tymora Known Issues & Environment Notes

**Last Updated:** 2026-12-19

---

## Active Environment Notes & Limitations

1. **Windows Python Launcher Tag for Python 3.12 (`ENV-001`):**
   - The host has Python `3.14.5` as default (`py -3.14`) and `uv`-managed Python `3.12.13` registered under `-V:Astral/CPython3.12.13` (`py -3.12` returns "No suitable Python runtime found").
   - **Mitigation:** `.venv` was created using `py -V:Astral/CPython3.12.13 -m venv .venv` and confirmed as `Python 3.12.13`. Documented in [DEVELOPMENT_SETUP.md](../engineering/DEVELOPMENT_SETUP.md) and [TROUBLESHOOTING.md](../engineering/TROUBLESHOOTING.md).
2. **Alembic Expression-Index Reflection Warning (`DB-001`):**
   - `alembic check` / `--autogenerate` emits `UserWarning` / `SAWarning` skipping reflection of the two constant-expression partial unique indexes (`uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open`) because SQLite expression indexes cannot be reflected by SQLAlchemy.
   - **Mitigation:** Both indexes are explicitly included in `89e152c6d99e_initial_v0_1_schema.py` and verified directly against `sqlite_master` and `IntegrityError` tests in [test_database.py](../../backend/tests/test_database.py).
3. **Starlette `httpx` Deprecation Warning (`TEST-001`):**
   - `fastapi 0.168.3` / `starlette 1.11.1` emits `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead` when running `TestClient`. Tests run cleanly with `httpx==0.29.0`.
4. **Domain Services & Dashboard Not Yet Implemented (`IMPL-001`):**
   - Milestone 2 Stages 1–3 implement DB/migration hardening, FastAPI lifespan, `app.state` DB dependencies, startup default `RewardPolicy` initialization, 7-day `idempotency_service` infrastructure, wallet repositories, atomic earning (`earn_credits` / `earn_credits_in_tx` with permanent ledger key protection), write-path expiry materialization (`materialize_expired_lots`), and strictly read-only `GET /api/v1/wallet` & `GET /api/v1/wallet/transactions`. Remaining Stage 4–6 domain services/APIs (`FEAT-004` reward calculator & `/policy` routes, `FEAT-003` focus lifecycle/recovery/audit) remain pending; FIFO spending (`FEAT-005`), `FEAT-006`, and `dashboard/` (`FEAT-007`) are deferred to Milestone 3+.
5. **Permanent Wallet Ledger Idempotency & Replay Boundaries (`IMPL-002`):**
   - **Positive-earning permanent replay contract:** `wallet_transactions` permanently enforces one `earn` per `focus_session_id` and unique `(transaction_type, idempotency_key)` for positive earnings even after 7-day `idempotency_records` cache expiry, without permanently storing a full request payload hash or requested/forfeited amounts. When the 7-day cache is unavailable, `wallet_service.earn_credits` replays `credited_seconds` from the ledger and returns `requested_reward_seconds = null` and `forfeited_seconds = null` (`replayed = true`) rather than inventing unavailable historical values.
   - **Zero-credit idempotency boundary:** Zero-credit earning operations intentionally do **not** create zero-value `wallet_transactions` or `credit_lots`. Their replay protection therefore relies on the 7-day `idempotency_records` response cache until Stage 5 makes focus-session completion terminal and persists completion/idempotency state atomically in the same transaction so completed sessions cannot be rewarded again after cache expiry.
6. **Git Repository Hash Format & Branch State (`GIT-001`):**
   - The GitHub repository uses `object-format=sha256`.
   - `origin/main` is the default branch (PR `#1` merged at `c91e71a`; PR `#2` merged at `3843e94`; PR `#3` merged at `e14a5dc`). Milestone 2 Stage 3 work is isolated on `feat/004-milestone2-stage3-wallet-ledger`.
