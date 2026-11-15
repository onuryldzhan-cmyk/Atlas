# ATLAS CHECKPOINT — Task 031: the depleted account (T029-F1), Task 030 extension, dashboard proposal

## Objective
Close finding T029-F1 as the owner decided on 2026-11-13: 'Hepsini kapat, eksiyi kaydet, kilitle (Önerilen)'
(grant GRANT-TASK-031-DEPLETED-ACCOUNT, registry v5.114; result in v5.115). The same owner message ('Devam onay
hepsi') also covered a MetaTrader 5 history reader for the forex replay and the re-audit of the Task 030 fixes.
A later message asked for dashboard work.

Authority is unchanged: live DENIED, production NONE, PAPER only.

## Completed
- **Depleted account (FOREX margin book only).**
  - A close that leaves the equity at or below zero is booked as it is. The remaining positions still close and the
    runtime does not halt.
  - RiskEngine refuses every new risk with `ACCOUNT_DEPLETED`, long or short. A reduction or cover is never blocked.
  - The risk-accounting record carries a `depleted` marker. No later close and no day rollover clears it.
  - Crash recovery (`tools/reconcile_execution_authorities.py`) reads and books such a state.
  - The dashboard's Risk Accounting panel shows `ACCOUNT_DEPLETED`.
  - The cash book (CRYPTO) is unchanged: its store is called exactly as before and still refuses such a record.
- **Task 030 extension.**
  - `tools/forex_replay.py` reads MetaTrader 5 "Export Bars" M1 files (`--mt5-dir`, `--mt5-server-time`).
  - Re-audit fixes: the drawdown is no longer overstated at each entry; the entry fee leaves the equity at entry;
    nine pinning tests.
- **Dashboard.** Research only: `proposals/20261113T105300Z_dashboard-forex-operator-panels.md`. No dashboard code
  was written beyond the `ACCOUNT_DEPLETED` state.

## Files changed
- `core/risk_state_store.py`, `core/risk_engine.py`, `core/execution_manager.py`,
  `tools/reconcile_execution_authorities.py`, `web_app.py`
- `tools/forex_replay.py`
- `tests/test_task031_depleted_account.py` (new, 54 tests), `tests/test_task030_forex_replay.py` (79 tests)
- `tests/test_task029_review_fixes.py`: the strict expected-failure marker was removed from
  `test_open_finding_a_blow_out_past_zero_equity_should_still_close_everything`; name and body unchanged.
- Registries v5.114 and v5.115, the packaging maps, the proposal, this checkpoint.

## Architecture decisions
- Only a leveraged book may record a non-positive equity. The store refuses it unless the caller passes
  `allow_non_positive_equity`; callers pass it only when the durable book's leverage is above 1.
- The marker is written only when set, so records of an account that was never depleted are byte-for-byte
  unchanged and the schema name stays the same.
- **Rollback constraint:** never run pre-Task-031 code on a FOREX state directory whose risk record carries
  `depleted`; that code would drop the marker.

## Tests
- Full suite (Python 3.13) on the tree of commit 4b18539, before its last three tests: 11793 passed, 12 skipped,
  0 failed.
- After the last additions: `tests/test_task031_depleted_account.py` 54 passed.
- Mutation check: 28 planted bugs; 24 caught at first, 28 of 28 after four added tests.
- Independent audit of the first version: 1 HIGH, 2 MEDIUM, 2 LOW; all fixed. Re-audit: the three fixes hold;
  its test gaps were closed with three tests.
- Task 030 re-audit: 0 HIGH, 1 MEDIUM, 3 LOW; fixed or disclosed.

## Known issues / Risks
- **T031-R1 (HIGH, OPEN, predates this task).** The recovery tool cannot recover a FOREX trade interrupted inside
  the book apply: it uses the crypto instrument ruleset and has no option for another. The runtime restarts halted
  with its positions open. Fail-closed, PAPER only. Recorded in v5.115; needs its own grant.
- **No reset procedure for a depleted book.** Bootstrap verification calls such a directory `INVALID_EXISTING`.
  A new book means a new, empty FOREX state directory.
- **MetaTrader 5 export layout is UNKNOWN** until a file from the owner's terminal is read. The meaning of its
  SPREAD column is UNKNOWN too.
- **The forex strategy comparison has NOT been run.** Dukascopy rate-limits this environment; 36 of about 520 day
  files arrived.
- Whether the owner's broker applies negative-balance protection is UNKNOWN.

## Remaining work
1. Owner: authorize the fix for T031-R1.
2. Owner: export M1 history from MetaTrader 5, then run the comparison (results are EXPLORATORY).
3. Owner: answer the three questions in the dashboard proposal; then the panels can be built in small steps.
4. Owner: the MT5 test on Windows (commission, swap, December hours, crypto removal).

## Next exact action
On the owner's go-ahead, open a task for T031-R1: let `tools/reconcile_execution_authorities.py` take the forex
instrument ruleset (the auditor showed that passing it recovers all 12 cases), with re-derivation tests.
