"""Task 032 (registry v5.116): finding T031-R1, the recovery of a FOREX trade interrupted inside the book apply.

Owner 2026-11-15: 'Devam', then 'Onay', to the report that asked for approval of this fix.

The recovery tool re-derives such a trade's paper fill, and requires the instrument rule's digest to equal the one
on the trade's own risk approval. It read only the crypto rules, so every forex trade was refused and the runtime
restarted halted with its positions open. ``market="FOREX"`` (``--market FOREX``) makes it read the forex rules the
FOREX runtime loads. Nothing is inferred: without the option the tool behaves exactly as before."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal as D

import pytest

import core.application as application_module
from tests.test_execution_crash_recovery_f1_f6 import SimulatedCrash, _crash_on
from tests.test_task028_forex_exit_e2e import WEDNESDAY, candles_at, decision, open_long_and_short, run_at
from tests.test_task031_depleted_account import close, crash_app, order, started, stored
from tools import reconcile_execution_authorities as tool
from tools.reconcile_execution_authorities import reconcile

CRASHES = {
    "before the applied record": lambda app: (app.portfolio_foundation.applied_archive, "append", False),
    "after the applied record": lambda app: (app.portfolio_foundation.applied_archive, "append", True),
    "after the closed record": lambda app: (app.portfolio_foundation.closed_archive, "append", True),
}


def book_files(directory):
    """The durable figures an uninterrupted run and a recovered one must agree on."""
    risk = json.loads((directory / tool.DEFAULT_RISK_STATE_FILE).read_text(encoding="utf-8"))
    book = json.loads((directory / tool.DEFAULT_FINANCIAL_STATE_FILE).read_text(encoding="utf-8"))
    positions = {s: (p["base_quantity"], p.get("side", "LONG")) for s, p in book["positions"].items()}
    return ({k: D(risk[k]) for k in ("current_equity", "peak_equity", "realized_daily_pnl")}, risk.get("depleted"),
            D(book["cash"]), D(book["realized_gross_pnl"]), D(book["fees"]), positions)


def interrupted(tmp_path, monkeypatch, crash, act):
    """Run ``act`` uninterrupted in one directory and crashed in another; return (reference, crashed directory)."""
    reference_dir, reference = crash_app(tmp_path / "reference", monkeypatch)
    open_long_and_short(reference)
    act(reference)
    reference.stop()
    directory, app = crash_app(tmp_path / "crashed", monkeypatch)
    open_long_and_short(app)
    target, method, after = CRASHES[crash](app)
    with monkeypatch.context() as patch, pytest.raises(SimulatedCrash):
        _crash_on(patch, target, method, after=after)
        act(app)
    return book_files(reference_dir), directory


ACTS = {
    "a close": lambda app: close(app, "GBPUSD", 1.40, "c-1"),
    "a close that depletes the account": lambda app: close(app, "GBPUSD", 13.0, "c-1"),
    "an open": lambda app: app.execution.execute(decision("AUDUSD", "BUY", "o-1", price=0.65, proposed="650")),
}


# an open writes no closed-position record, and before its applied record it is aborted (its own test below)
CASES = [(act, crash) for act in ACTS for crash in CRASHES if act != "an open" or crash == "after the applied record"]


@pytest.mark.parametrize("act,crash", CASES)
def test_a_forex_trade_interrupted_inside_the_apply_recovers_to_the_uninterrupted_state(tmp_path, monkeypatch,
                                                                                         act, crash):
    reference, directory = interrupted(tmp_path, monkeypatch, crash, ACTS[act])

    refused = reconcile(directory, apply=True, execution_mode="PAPER")           # as before: the crypto rules
    assert refused.outcome.value == "RECONCILIATION_REQUIRED"
    assert refused.reason_code == "RECOVERY_DERIVATION_UNAVAILABLE"

    recovered = reconcile(directory, apply=True, execution_mode="PAPER", market="forex")
    assert recovered.outcome.value == "RECOVERED", recovered
    assert recovered.recovery_class == "COMMIT_PAPER_REDERIVATION"
    assert book_files(directory) == reference

    before = {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()}
    again = reconcile(directory, apply=True, execution_mode="PAPER", market="FOREX")
    assert again.outcome.value == "AUTHORITIES_AGREE", again
    assert {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()} == before

    app = started(directory)
    try:
        assert app.execution.execution_halted is False and app.execution.recovery_required is False
        if act == "a close that depletes the account":
            assert stored(app)["depleted"] == "true" and order(app, "BUY", "n-1")["reason"] == "ACCOUNT_DEPLETED"
            later = WEDNESDAY + timedelta(minutes=1)
            candles_at(app, later, {"EURUSD": 1.08, "GBPUSD": 13.0})
            run_at(app, later)                                                   # the stop-out closes what is left
            assert app.portfolio_foundation.snapshot()["positions"] == {}
    finally:
        app.stop()


@pytest.mark.parametrize("market", [None, "FOREX"])
def test_an_open_interrupted_before_its_applied_record_is_aborted_with_or_without_the_option(tmp_path, monkeypatch,
                                                                                             market):
    # nothing of the trade is durable, so no rules are needed: the option changes nothing here
    reference, directory = interrupted(tmp_path, monkeypatch, "before the applied record", ACTS["an open"])
    result = reconcile(directory, apply=True, execution_mode="PAPER", market=market)
    assert (result.outcome.value, result.recovery_class) == ("RECOVERED", "ABORT_NOT_APPLIED")
    assert sorted(book_files(directory)[-1]) == ["EURUSD", "GBPUSD"] and "AUDUSD" in reference[-1]


def test_a_dry_run_reports_the_recovery_and_writes_nothing(tmp_path, monkeypatch):
    _, directory = interrupted(tmp_path, monkeypatch, "after the applied record", ACTS["a close"])
    before = {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()}
    result = reconcile(directory, apply=False, execution_mode="PAPER", market="FOREX")
    assert result.recoverable == 1 and result.recovered == 0
    assert {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()} == before


def test_the_wrong_rules_never_recover_a_trade(tmp_path, monkeypatch):
    _, directory = interrupted(tmp_path, monkeypatch, "after the applied record", ACTS["a close"])
    before = {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()}
    forex_rules = application_module.FOREX_INSTRUMENT_RULES_PATH
    for wrong in (application_module.DEFAULT_INSTRUMENT_RULES_PATH,      # the pair is not in the crypto rules
                  tmp_path / "missing.json"):                            # no forex rules file at all
        monkeypatch.setattr(application_module, "FOREX_INSTRUMENT_RULES_PATH", wrong)
        result = reconcile(directory, apply=True, execution_mode="PAPER", market="FOREX")
        assert (result.outcome.value, result.reason_code) == ("RECONCILIATION_REQUIRED",
                                                               "RECOVERY_DERIVATION_UNAVAILABLE")
    # a rule changed since the trade was approved: its digest no longer equals the approval's
    changed = json.loads(forex_rules.read_text(encoding="utf-8"))
    text = json.dumps(changed)
    assert '"min_notional": "0.01"' in text
    altered = tmp_path / "altered.json"
    altered.write_text(text.replace('"min_notional": "0.01"', '"min_notional": "0.02"'), encoding="utf-8")
    monkeypatch.setattr(application_module, "FOREX_INSTRUMENT_RULES_PATH", altered)
    result = reconcile(directory, apply=True, execution_mode="PAPER", market="FOREX")
    assert result.outcome.value != "RECOVERED"
    assert {p.name: p.read_bytes() for p in sorted(directory.iterdir()) if p.is_file()} == before


@pytest.mark.parametrize("market", ["", "MT5", "forex ", "STOCKS", 5])
def test_an_unknown_market_is_refused_before_anything_is_read(tmp_path, market):
    result = reconcile(tmp_path, apply=True, execution_mode="PAPER", market=market)
    if str(market).strip().upper() == "FOREX":
        assert result.reason_code != "MARKET_INVALID"                   # surrounding blanks are not another market
    else:
        assert (result.outcome.value, result.reason_code) == ("STATE_INVALID", "MARKET_INVALID")
    with pytest.raises(ValueError, match="UNKNOWN_MARKET"):
        tool._load_checked_in_instrument_rules("STOCKS")


def test_without_the_option_the_crypto_rules_are_read_as_before(monkeypatch):
    seen = []
    import core.instrument_rules as rules_module

    monkeypatch.setattr(rules_module, "load_instrument_ruleset", lambda path: seen.append(path) or "ruleset")
    assert tool._load_checked_in_instrument_rules() == "ruleset"
    assert tool._load_checked_in_instrument_rules("CRYPTO") == "ruleset"
    assert tool._load_checked_in_instrument_rules("FOREX") == "ruleset"
    assert seen == [application_module.DEFAULT_INSTRUMENT_RULES_PATH, application_module.DEFAULT_INSTRUMENT_RULES_PATH,
                    application_module.FOREX_INSTRUMENT_RULES_PATH]


def test_the_command_line_takes_the_market(tmp_path, monkeypatch, capsys):
    _, directory = interrupted(tmp_path, monkeypatch, "after the applied record", ACTS["a close"])
    capsys.readouterr()
    assert tool.main(["--state-directory", str(directory), "--apply", "--execution-mode", "paper", "--json"]) != 0
    assert json.loads(capsys.readouterr().out)["reason_code"] == "RECOVERY_DERIVATION_UNAVAILABLE"
    assert tool.main(["--state-directory", str(directory), "--apply", "--execution-mode", "paper",
                      "--market", "forex", "--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["outcome"] == "RECOVERED" and body["recovery_class"] == "COMMIT_PAPER_REDERIVATION"
    with pytest.raises(SystemExit):
        tool.main(["--state-directory", str(directory), "--market", "stocks"])
