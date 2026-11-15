"""Task 031 (registry v5.114): finding T029-F1, closed by the owner's decision.

Owner 2026-11-13, asked how the book should behave when equity falls to zero or below:
'Hepsini kapat, eksiyi kaydet, kilitle (Önerilen)'.

- In a leveraged (margin) book a close that leaves the equity at or below zero is booked as it is; the remaining
  positions still close and the runtime does not halt.
- From then on RiskEngine refuses every new risk with ACCOUNT_DEPLETED, long or short. The record carries a
  ``depleted`` marker that no later close clears (independent audit F2): it is the owner who bootstraps a new book.
- The recovery tool books and reads such a record for a leveraged book too (independent audit F1).
- A cash book (leverage 1, CRYPTO) is unchanged: an equity at or below zero is still not accountable there."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

import core.application as application_module
from atlas_finance.market_data.mt5_provider import Mt5MarketDataProvider
from core.application import AtlasApplication
from core.execution_manager import ExecutionManager
from core.execution_models import ExecutionRequest
from core.risk_engine import PositionExposure, RiskEngine, RiskPolicy, RiskRequest, RiskState
from core.risk_state_store import JsonRiskStateStore, RestoredRiskState
from tests.test_block5c_upstream_sizing_authority import seed_state
from tests.test_execution_crash_recovery_f1_f6 import SimulatedCrash, _crash_on
from tests.test_task018_forex_foundation import NOW, FakeMt5
from tests.test_task028_forex_exit_e2e import (  # noqa: F401  (forex_app is a fixture)
    WEDNESDAY,
    Bus,
    candles_at,
    decision,
    forex_app,
    open_long_and_short,
    run_at,
)
from tests.test_task029_review_fixes import book
from tools.reconcile_execution_authorities import reconcile
from tools.refresh_mt5_instrument_rules import refresh_mt5_instrument_rules

TODAY = datetime.now(UTC).date()


def blow_out(app):
    """A 1000 GBPUSD short opened at 1.30 is stopped out at 13.0: a loss of 11700 on a book of 10000."""
    open_long_and_short(app)
    candles_at(app, WEDNESDAY, {"EURUSD": 1.08, "GBPUSD": 13.0})
    return run_at(app, WEDNESDAY)


def order(app, action, request_id):
    return app.execution.execute({"symbol": "EURUSD", "action": action, "price": 1.08, "amount": 0, "confidence": 80,
                                  "risk": "HIGH", "request_id": request_id, "strategy": "T",
                                  "proposed_quote_allocation": "2000"})


def stored(app):
    return json.loads(app.execution.risk_state_store.path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- the runtime


def test_a_blow_out_closes_everything_and_books_the_negative_equity(forex_app):
    outcomes = blow_out(forex_app)
    assert {o["execution_status"] for o in outcomes.values()} == {"PAPER_EXECUTED"}, outcomes
    snap = forex_app.portfolio_foundation.snapshot()
    assert snap["positions"] == {} and snap["used_margin"] == 0
    assert snap["equity"] == snap["cash"] < 0
    state = stored(forex_app)
    assert D(state["current_equity"]) == snap["equity"]          # booked as it is: never clamped to zero
    assert D(state["peak_equity"]) == D("10000")                  # the peak is not rewritten
    assert D(state["realized_daily_pnl"]) < D("-10000")
    assert forex_app.execution.execution_halted is False


@pytest.mark.parametrize("action", ["BUY", "SELL"])           # SELL of a pair not held opens a short
def test_a_depleted_account_takes_no_new_risk_long_or_short(forex_app, action):
    blow_out(forex_app)
    before = forex_app.portfolio_foundation.snapshot()
    result = order(forex_app, action, "n-1")
    assert result["status"] == "REJECTED" and result["reason"] == "ACCOUNT_DEPLETED"
    assert forex_app.portfolio_foundation.snapshot() == before
    assert forex_app.execution.execution_halted is False


def test_the_lock_survives_the_day_rollover(forex_app):
    blow_out(forex_app)
    equity = stored(forex_app)["current_equity"]
    path = forex_app.execution.risk_state_store.path
    payload = stored(forex_app)
    payload["accounting_day_utc"] = (TODAY - timedelta(days=1)).isoformat()
    path.write_text(json.dumps(payload), encoding="utf-8")
    result = order(forex_app, "BUY", "n-2")
    assert result["status"] == "REJECTED" and result["reason"] == "ACCOUNT_DEPLETED"
    rolled = stored(forex_app)
    assert rolled["accounting_day_utc"] == TODAY.isoformat()     # the day rolled, it was not left behind
    assert rolled["current_equity"] == equity and D(rolled["realized_daily_pnl"]) == 0
    assert D(rolled["peak_equity"]) == D("10000")


def test_the_lock_is_read_back_from_disk(forex_app):
    blow_out(forex_app)
    store = JsonRiskStateStore(forex_app.execution.risk_state_store.path)
    policy = forex_app.execution.risk_engine.policy.version
    with pytest.raises(ValueError, match="current_equity must be positive"):     # a caller that does not know the
        store.load(expected_policy_version=policy, today_utc=TODAY)             # book is leveraged still refuses
    value = store.load(expected_policy_version=policy, today_utc=TODAY, allow_non_positive_equity=True)
    assert value.current_equity < 0 and value.drawdown_pct > 1


# ---------------------------------------------------------------- only a leveraged book


def test_only_a_leveraged_book_may_record_a_non_positive_equity(tmp_path):
    accountable = ExecutionManager._non_positive_equity_accountable
    assert accountable(SimpleNamespace(portfolio_foundation=book(tmp_path, 2))) is True
    assert accountable(SimpleNamespace(portfolio_foundation=book(tmp_path, 1))) is False     # CRYPTO: unchanged
    assert accountable(SimpleNamespace(portfolio_foundation=None)) is False

    class Unreadable:
        def snapshot(self):
            raise RuntimeError("RECOVERY_REQUIRED")

    assert accountable(SimpleNamespace(portfolio_foundation=Unreadable())) is False
    for odd in (True, "2", 2.0, None):
        fake = SimpleNamespace(snapshot=lambda odd=odd: {"leverage": odd})
        assert accountable(SimpleNamespace(portfolio_foundation=fake)) is False


def record(equity, peak="1000"):
    return RestoredRiskState(TODAY, D("0"), D(peak), D(equity), "v")


@pytest.mark.parametrize("equity", ["0", "-0.01", "-1700"])
def test_the_store_refuses_a_non_positive_equity_unless_told_the_book_is_leveraged(tmp_path, equity):
    store = JsonRiskStateStore(tmp_path / "risk.json")
    with pytest.raises(ValueError, match="current_equity must be positive"):
        store.save(record(equity))
    with pytest.raises(ValueError, match="current_equity must be positive"):
        store.initialize(record(equity))
    assert not store.path.exists()
    store.save(record("500"))
    with pytest.raises(ValueError, match="current_equity must be positive"):
        store.rollover(record("500").__class__(TODAY - timedelta(days=1), D("0"), D("1000"), D("500"), "v"),
                       today_utc=TODAY, current_equity=D(equity))
    assert json.loads(store.path.read_text(encoding="utf-8"))["current_equity"] == "500"     # nothing was written
    store.save(record(equity), allow_non_positive_equity=True)
    with pytest.raises(ValueError, match="current_equity must be positive"):
        store.load(expected_policy_version="v", today_utc=TODAY)
    loaded = store.load(expected_policy_version="v", today_utc=TODAY, allow_non_positive_equity=True)
    assert loaded.current_equity == D(equity)


@pytest.mark.parametrize("equity,peak", [("NaN", "1000"), ("-Infinity", "1000"), ("-5", "0"), ("-5", "-1"),
                                         ("1001", "1000")])
def test_a_record_is_still_refused_when_it_is_not_a_figure(equity, peak):
    with pytest.raises(ValueError):
        record(equity, peak)
    with pytest.raises(ValueError):
        RestoredRiskState(TODAY, D("0"), D("1000"), -5.0, "v")


# ---------------------------------------------------------------- RiskEngine


def engine():
    return RiskEngine(RiskPolicy(total_capital=D("10000"), quote_currencies=("USD",), leverage=2, shorts_enabled=True))


def state(equity, positions=()):
    return RiskState(tuple(positions), sum((p.quote_exposure for p in positions), D("0")), D("0"), D("10000"),
                     D(equity), True, TODAY.isoformat(), engine().policy.version, D("0"))


def request(action, side, **kw):
    return RiskRequest(symbol="EURUSD", action=action, position_side=side, confidence=D("0.9"),
                       requested_quote_allocation=D("1000"), execution_price=D("1"), risk_bucket="HIGH", **kw)


@pytest.mark.parametrize("equity", ["0", "-0.00001", "-1700"])
@pytest.mark.parametrize("action,side", [("BUY", "LONG"), ("SELL", "SHORT")])
def test_risk_engine_refuses_new_risk_at_or_below_zero_equity(equity, action, side):
    decision = engine().evaluate(request(action, side), state(equity))
    assert decision.status.value == "REJECT" and decision.reason_code == "ACCOUNT_DEPLETED"


@pytest.mark.parametrize("action,side", [("SELL", "LONG"), ("BUY", "SHORT")])
def test_risk_engine_never_blocks_a_reduction_of_a_depleted_account(action, side):
    held = PositionExposure(symbol="EURUSD", side=side, base_quantity=D("1000"), execution_price=D("1"),
                            quote_exposure=D("1000"))
    decision = engine().evaluate(request(action, side, reduce_only=True), state("-1700", [held]))
    assert decision.status.value == "APPROVE" and decision.reason_code == "RISK_REDUCTION_APPROVED"


def test_a_positive_equity_is_not_called_depleted():
    decision = engine().evaluate(request("BUY", "LONG"), state("10000"))
    assert decision.reason_code != "ACCOUNT_DEPLETED"


@pytest.mark.parametrize("equity", [float("-5"), float("nan"), D("NaN"), D("-Infinity"), True, "x", None])
def test_risk_state_still_refuses_an_equity_that_is_not_a_figure(equity):
    with pytest.raises(ValueError):
        RiskState((), D("0"), D("0"), D("10000"), equity, True, TODAY.isoformat(), "v", D("0"))


def test_risk_state_still_refuses_an_equity_above_its_peak_or_a_peak_that_is_not_positive():
    for peak, current in (("100", "101"), ("0", "-5"), ("0", "0")):
        with pytest.raises(ValueError):
            RiskState((), D("0"), D("0"), D(peak), D(current), True, TODAY.isoformat(), "v", D("0"))


# ---------------------------------------------------------------- the latch (independent audit F2)


def close(app, symbol, price, request_id):
    held = app.portfolio_foundation.snapshot()["positions"][symbol]
    exposure = D(held["base_quantity"]) * D(held["mark_price"])
    action = "BUY" if held.get("side") == "SHORT" else "SELL"
    return app.execution.execute(ExecutionRequest(symbol, action, float(price), format(exposure, "f"), confidence=0,
                                                  risk="HIGH", request_id=request_id, reduce_only=True).to_dict(), None)


def yesterday(app):
    payload = stored(app)
    payload["accounting_day_utc"] = (TODAY - timedelta(days=1)).isoformat()
    app.execution.risk_state_store.path.write_text(json.dumps(payload), encoding="utf-8")


def test_a_later_profit_never_reopens_a_depleted_account(forex_app):
    open_long_and_short(forex_app)
    assert close(forex_app, "GBPUSD", 13.0, "c-1")["status"] == "PAPER_EXECUTED"     # equity -1700, EURUSD still open
    assert stored(forex_app)["depleted"] == "true"
    refused = forex_app.execution.execute(decision("AUDUSD", "BUY", "n-0", price=0.65))
    assert refused["reason"] == "ACCOUNT_DEPLETED"                                   # with a position still open
    assert close(forex_app, "EURUSD", 3.5, "x-1")["status"] == "PAPER_EXECUTED"      # a gain: equity above zero again
    assert D(stored(forex_app)["current_equity"]) > 0
    state = stored(forex_app)
    assert state["depleted"] == "true"                                               # carried by the booking
    yesterday(forex_app)                                                             # a new day: no daily-loss refusal
    result = order(forex_app, "BUY", "n-2")
    assert result["status"] == "REJECTED" and result["reason"] == "ACCOUNT_DEPLETED"
    assert stored(forex_app)["depleted"] == "true"                                   # carried by the rollover
    assert stored(forex_app)["accounting_day_utc"] == TODAY.isoformat()


def test_a_large_gain_after_depletion_still_leaves_the_account_locked(forex_app):
    # independent audit F2, its own scenario: the long is closed at 12.5 and the equity is back near its peak
    open_long_and_short(forex_app)
    close(forex_app, "GBPUSD", 13.0, "c-1")
    assert close(forex_app, "EURUSD", 12.5, "x-1")["status"] == "PAPER_EXECUTED"
    assert forex_app.portfolio_foundation.snapshot()["equity"] > D("9000")
    assert D(stored(forex_app)["current_equity"]) > D("9000") and stored(forex_app)["depleted"] == "true"
    yesterday(forex_app)
    result = order(forex_app, "BUY", "n-2")
    assert result["status"] == "REJECTED" and result["reason"] == "ACCOUNT_DEPLETED"
    assert forex_app.portfolio_foundation.snapshot()["positions"] == {}


def test_the_marker_is_written_only_for_a_depleted_account_and_is_never_cleared(tmp_path):
    assert "depleted" not in record("500").to_dict()                 # every other record is what it always was
    assert record("-1").depleted is True and record("-1").to_dict()["depleted"] == "true"
    latched = RestoredRiskState(TODAY, D("0"), D("1000"), D("900"), "v", True)
    assert latched.to_dict()["depleted"] == "true"
    store = JsonRiskStateStore(tmp_path / "risk.json")
    with pytest.raises(ValueError, match="current_equity must be positive"):        # a cash book never carries it
        store.save(latched)
    store.save(latched, allow_non_positive_equity=True)
    with pytest.raises(ValueError, match="current_equity must be positive"):
        store.load(expected_policy_version="v", today_utc=TODAY)
    loaded = store.load(expected_policy_version="v", today_utc=TODAY, allow_non_positive_equity=True)
    assert loaded.depleted is True and loaded.current_equity == D("900")
    behind = RestoredRiskState(TODAY - timedelta(days=1), D("0"), D("1000"), D("900"), "v", True)
    rolled = store.rollover(behind, today_utc=TODAY, current_equity=D("950"), allow_non_positive_equity=True)
    assert rolled.depleted is True and rolled.current_equity == D("950")


@pytest.mark.parametrize("marker", ["false", "TRUE", True, 1, "", None])
def test_a_marker_the_store_did_not_write_is_refused(tmp_path, marker):
    store = JsonRiskStateStore(tmp_path / "risk.json")
    store.save(record("500"))
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    payload["depleted"] = marker
    store.path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid depleted marker"):
        store.load(expected_policy_version="v", today_utc=TODAY, allow_non_positive_equity=True)
    with pytest.raises(ValueError):
        RestoredRiskState(TODAY, D("0"), D("1000"), D("900"), "v", "true")


def test_risk_engine_refuses_new_risk_for_a_latched_account_whatever_its_equity():
    latched = RiskState((), D("0"), D("0"), D("10000"), D("10000"), True, TODAY.isoformat(), engine().policy.version,
                        D("0"), account_depleted=True)
    for action, side in (("BUY", "LONG"), ("SELL", "SHORT")):
        assert engine().evaluate(request(action, side), latched).reason_code == "ACCOUNT_DEPLETED"
    with pytest.raises(ValueError):
        RiskState((), D("0"), D("0"), D("10000"), D("10000"), True, TODAY.isoformat(), "v", D("0"),
                  account_depleted="true")


# ---------------------------------------------------------------- crash and recovery (independent audit F1)


def crash_app(tmp_path, monkeypatch):
    monkeypatch.delenv("ATLAS_LOG_DIRECTORY", raising=False)
    rules = tmp_path / "instrument_rules_mt5.json"
    refresh_mt5_instrument_rules(destination=rules, now=datetime.now(UTC),
                                 provider=Mt5MarketDataProvider(mt5_module=FakeMt5(), clock=lambda: NOW))
    monkeypatch.setattr(application_module, "FOREX_INSTRUMENT_RULES_PATH", rules)
    directory = seed_state(tmp_path / "forex" / "state", leverage=2)
    return directory, started(directory)


def started(directory):
    app = AtlasApplication(state_directory=directory, evidence_directory=directory.parent / "evidence",
                           market="FOREX")
    app.execution.start()
    app.market_loop.event_bus = Bus()
    return app


def recover_and_restart(directory):
    outcome = reconcile(directory, apply=True, execution_mode="PAPER")
    assert outcome.outcome.value == "RECOVERED", outcome
    app = started(directory)
    assert app.execution.execution_halted is False and app.execution.recovery_required is False
    return outcome, app


@pytest.mark.parametrize("after_the_write", [False, True])
def test_a_crash_around_the_depleting_booking_recovers_to_the_uninterrupted_state(tmp_path, monkeypatch,
                                                                                    after_the_write):
    directory, app = crash_app(tmp_path, monkeypatch)
    open_long_and_short(app)
    with monkeypatch.context() as patch, pytest.raises(SimulatedCrash):
        _crash_on(patch, app.risk_state_store, "save", after=after_the_write)
        close(app, "GBPUSD", 13.0, "c-1")
    outcome, app = recover_and_restart(directory)
    try:
        assert str(getattr(outcome.risk_accounting, "value", outcome.risk_accounting)) == \
            ("ALREADY_RECORDED" if after_the_write else "RECORD")
        state = stored(app)
        assert D(state["current_equity"]) == D("-1700") and state["depleted"] == "true"
        assert D(state["realized_daily_pnl"]) == D("-11700") and D(state["peak_equity"]) == D("10000")
        assert list(app.portfolio_foundation.snapshot()["positions"]) == ["EURUSD"]
        later = WEDNESDAY + timedelta(minutes=1)
        candles_at(app, later, {"EURUSD": 1.08, "GBPUSD": 13.0})
        outcomes = run_at(app, later)                                   # the stop-out closes what is left
        assert {o["execution_status"] for o in outcomes.values()} == {"PAPER_EXECUTED"}, outcomes
        assert app.portfolio_foundation.snapshot()["positions"] == {}
        assert order(app, "BUY", "n-1")["reason"] == "ACCOUNT_DEPLETED"
    finally:
        app.stop()


def test_a_crash_on_a_later_close_of_an_already_depleted_account_recovers(tmp_path, monkeypatch):
    directory, app = crash_app(tmp_path, monkeypatch)
    open_long_and_short(app)
    assert close(app, "GBPUSD", 13.0, "c-1")["status"] == "PAPER_EXECUTED"
    with monkeypatch.context() as patch, pytest.raises(SimulatedCrash):
        _crash_on(patch, app.execution, "_mirror_paper_book")
        close(app, "EURUSD", 1.08, "x-1")
    _, app = recover_and_restart(directory)
    try:
        assert app.portfolio_foundation.snapshot()["positions"] == {}
        assert stored(app)["depleted"] == "true" and D(stored(app)["current_equity"]) == D("-1700")
        assert order(app, "BUY", "n-1")["reason"] == "ACCOUNT_DEPLETED"
    finally:
        app.stop()


def test_recovery_of_a_close_that_does_not_deplete_writes_no_marker(tmp_path, monkeypatch):
    directory, app = crash_app(tmp_path, monkeypatch)
    open_long_and_short(app)
    with monkeypatch.context() as patch, pytest.raises(SimulatedCrash):
        _crash_on(patch, app.risk_state_store, "save")
        close(app, "GBPUSD", 1.40, "c-1")
    _, app = recover_and_restart(directory)
    try:
        assert "depleted" not in stored(app) and D(stored(app)["current_equity"]) == D("9900")
    finally:
        app.stop()


# ---------------------------------------------------------------- the switches main.py turns on (audit F3)


def test_with_the_production_risk_switches_a_blow_out_still_closes_and_locks(tmp_path, monkeypatch):
    directory, first = crash_app(tmp_path, monkeypatch)
    first.stop()
    app = AtlasApplication(state_directory=directory, market="FOREX", count_unrealized_in_daily_loss=True,
                           sleeves_enabled=True, paper_slippage_bps="5")
    app.execution.start()
    app.market_loop.event_bus = Bus()
    marks = {"EURUSD": D("1.08"), "GBPUSD": D("1.30")}
    app.execution.mark_price_provider = lambda: dict(marks)
    try:
        assert app.execution.execute(decision("EURUSD", "BUY", "l-1", price=1.08, proposed="1100"))["success"]
        assert app.execution.execute(decision("GBPUSD", "SELL", "s-1", price=1.30, proposed="1400"))["success"]
        marks["GBPUSD"] = D("13.0")
        refused = app.execution.execute(decision("AUDUSD", "BUY", "n-0", price=0.65))
        assert refused["reason"] == "ACCOUNT_DEPLETED"          # the MARKED equity is already below zero
        candles_at(app, WEDNESDAY, {"EURUSD": 1.08, "GBPUSD": 13.0})
        outcomes = run_at(app, WEDNESDAY)
        assert {o["execution_status"] for o in outcomes.values()} == {"PAPER_EXECUTED"}, outcomes
        assert app.portfolio_foundation.snapshot()["positions"] == {}
        assert D(stored(app)["current_equity"]) < 0 and stored(app)["depleted"] == "true"
        for action, symbol, price in (("BUY", "EURUSD", 1.08), ("SELL", "AUDUSD", 0.65)):
            assert app.execution.execute(decision(symbol, action, f"n-{action}", price=price))["reason"] == \
                "ACCOUNT_DEPLETED"
        assert app.execution.execution_halted is False
    finally:
        app.stop()


def test_a_depleted_book_with_a_position_left_survives_a_restart_and_a_day_rollover(forex_app):
    open_long_and_short(forex_app)
    candles_at(forex_app, WEDNESDAY, {"GBPUSD": 13.0})                 # EURUSD has no price: it stays open
    run_at(forex_app, WEDNESDAY)
    assert list(forex_app.portfolio_foundation.snapshot()["positions"]) == ["EURUSD"]
    yesterday(forex_app)
    directory = forex_app.execution.risk_state_store.path.parent
    forex_app.stop()
    app = AtlasApplication(state_directory=directory, market="FOREX")
    app.execution.start()
    app.market_loop.event_bus = Bus()
    try:
        assert app.execution.execution_halted is False
        later = WEDNESDAY + timedelta(minutes=1)
        candles_at(app, later, {"EURUSD": 1.08, "GBPUSD": 13.0})
        outcomes = run_at(app, later)
        assert {o["execution_status"] for o in outcomes.values()} == {"PAPER_EXECUTED"}, outcomes
        assert app.portfolio_foundation.snapshot()["positions"] == {}
        assert stored(app)["accounting_day_utc"] == TODAY.isoformat() and stored(app)["depleted"] == "true"
    finally:
        app.stop()


# ---------------------------------------------------------------- the dashboard (audit F4)


def test_the_dashboard_names_a_depleted_account_instead_of_calling_its_state_invalid(forex_app):
    import web_app

    runtime = SimpleNamespace(risk_state_store=forex_app.execution.risk_state_store,
                              risk_policy=forex_app.execution.risk_engine.policy,
                              portfolio_foundation=forex_app.portfolio_foundation, audit_store=None)
    _, healthy = web_app._risk_accounting_payload(runtime)
    assert healthy["accounting_day"]["state"] == "CURRENT"
    blow_out(forex_app)
    _, body = web_app._risk_accounting_payload(runtime)
    assert body["accounting_day"]["state"] == "ACCOUNT_DEPLETED"
    runtime.portfolio_foundation = None                      # a book not known to be leveraged: as before
    _, unknown = web_app._risk_accounting_payload(runtime)
    assert unknown["accounting_day"]["state"] == "RISK_STATE_INVALID"


# ---------------------------------------------------------------- mutation survivors, pinned


def test_an_equity_of_exactly_zero_is_depleted():
    assert record("0").depleted is True and record("0.01").depleted is False


def test_the_recovery_tool_passes_the_flag_only_for_a_leveraged_book():
    from tools.reconcile_execution_authorities import _risk_state_key, _risk_store_kwargs

    assert _risk_store_kwargs(2) == {"allow_non_positive_equity": True}
    for leverage in (1, 0, None, True, "2", 2.0):
        assert _risk_store_kwargs(leverage) == {}                 # a cash book's store is called as it always was
    plain = record("900").to_dict()
    latched = RestoredRiskState(TODAY, D("0"), D("1000"), D("900"), "v", True).to_dict()
    assert _risk_state_key(plain) != _risk_state_key(latched)     # the marker is part of what recovery compares
    assert _risk_state_key(latched) == _risk_state_key(dict(latched))


def test_the_dashboard_still_calls_a_cash_book_s_non_positive_equity_invalid(tmp_path):
    import web_app

    store = JsonRiskStateStore(tmp_path / "risk.json")
    store.save(record("-5"), allow_non_positive_equity=True)      # a file a cash book could never have written
    runtime = SimpleNamespace(risk_state_store=store, risk_policy=SimpleNamespace(version="v"),
                              portfolio_foundation=book(tmp_path, 1), audit_store=None)
    _, body = web_app._risk_accounting_payload(runtime)
    assert body["accounting_day"]["state"] == "RISK_STATE_INVALID"
    runtime.portfolio_foundation = book(tmp_path, 2)
    _, leveraged = web_app._risk_accounting_payload(runtime)
    assert leveraged["accounting_day"]["state"] == "ACCOUNT_DEPLETED"


# ---------------------------------------------------------------- re-audit R4: recovery cases not yet pinned


def test_a_crash_on_the_close_that_lifts_a_latched_account_above_zero_keeps_the_latch(tmp_path, monkeypatch):
    # the redo of a write-ahead record whose new state is positive AND carries the marker
    directory, app = crash_app(tmp_path, monkeypatch)
    open_long_and_short(app)
    assert close(app, "GBPUSD", 13.0, "c-1")["status"] == "PAPER_EXECUTED"
    with monkeypatch.context() as patch, pytest.raises(SimulatedCrash):
        _crash_on(patch, app.risk_state_store, "save")
        close(app, "EURUSD", 12.5, "x-1")
    outcome, app = recover_and_restart(directory)
    try:
        assert str(getattr(outcome.risk_accounting, "value", outcome.risk_accounting)) == "RECORD"
        state = stored(app)
        assert D(state["current_equity"]) > D("9000") and state["depleted"] == "true"
        assert app.portfolio_foundation.snapshot()["positions"] == {}
        yesterday(app)
        assert order(app, "BUY", "n-1")["reason"] == "ACCOUNT_DEPLETED"
    finally:
        app.stop()


def test_recovery_run_twice_changes_nothing_the_second_time(tmp_path, monkeypatch):
    directory, app = crash_app(tmp_path, monkeypatch)
    open_long_and_short(app)
    with monkeypatch.context() as patch, pytest.raises(SimulatedCrash):
        _crash_on(patch, app.risk_state_store, "save")
        close(app, "GBPUSD", 13.0, "c-1")
    assert reconcile(directory, apply=True, execution_mode="PAPER").outcome.value == "RECOVERED"
    before = {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()}
    again = reconcile(directory, apply=True, execution_mode="PAPER")
    assert again.outcome.value == "AUTHORITIES_AGREE", again
    assert {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()} == before


def test_a_crash_on_a_losing_close_of_an_already_depleted_account_books_that_loss_once(tmp_path, monkeypatch):
    # the close has a result of its own (EURUSD sold at 1.00, a loss), so a booking that was skipped or doubled shows
    directory, app = crash_app(tmp_path, monkeypatch)
    open_long_and_short(app)
    assert close(app, "GBPUSD", 13.0, "c-1")["status"] == "PAPER_EXECUTED"
    with monkeypatch.context() as patch, pytest.raises(SimulatedCrash):
        _crash_on(patch, app.risk_state_store, "save")
        close(app, "EURUSD", 1.00, "x-1")
    _, app = recover_and_restart(directory)
    try:
        equity = app.portfolio_foundation.snapshot()["equity"]
        assert equity < D("-1700") and D(stored(app)["current_equity"]) == equity
        assert D(stored(app)["realized_daily_pnl"]) == equity - D("10000") and stored(app)["depleted"] == "true"
    finally:
        app.stop()
