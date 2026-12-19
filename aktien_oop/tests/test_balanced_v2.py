"""Synthetic M2.18j.1 contract probes without market-data access."""
from dataclasses import replace
from datetime import date

import pandas as pd
import pytest

from aktien_oop import core_calc as core, strategy_research as research
from aktien_oop.market_data_validation import DataQualityError, daily_bar_available_at, trading_calendar
from aktien_oop.portfolio_accounting import ModelCosts, PortfolioState


START, END = date(2025, 6, 30), date(2025, 8, 1)
P = core.balanced_v2_params(str(START), adjusted=False)


def test_keeper_order_sector_competition_and_buffer_boundary():
    scores = pd.Series(dict(zip("ABCDEFGHIJKLMNOPQRS", range(19, 0, -1))), dtype=float)
    scores["A"] = 1.5
    scores["B"] = scores["C"]
    sectors = {t: t for t in scores.index}
    sectors.update(A="Tech", B=" TECH ", C="tech")
    for previous in ("ABCRS", "SRCBA"):
        names = core.select_topk_buffer(scores, scores.index, sectors, P, previous)
        assert names[:4] == ["B", "C", "R", "D"]
        assert len(names) == 15 and "A" not in names and "S" not in names


def test_buffer_includes_rank_18_only():
    scores = pd.Series(range(19, 0, -1), index=list("ABCDEFGHIJKLMNOPQRS"))
    names = core.select_topk_buffer(scores, scores.index, {t: t for t in scores.index}, P, "SR")
    assert names == ["R", *list("ABCDEFGHIJKLMN")]


@pytest.mark.parametrize("delta", [.001499999999, .0015, .001500000001])
def test_symmetric_strict_boundary(delta):
    target = dict(A=.5, B=.5)
    old = dict(A=.5 + delta, B=.5 - delta)
    actual = core._apply_friction_eps(target, old, P)
    assert actual == pytest.approx(old if delta < .0015 else target, abs=1e-14)


def test_continuations_only_then_one_normalization():
    target = dict(A=.25, B=.25, C=.25, D=.25)
    old = dict(A=.251, B=.248, C=.25, X=.001, CASH=.25)
    raw = {}
    actual = core._apply_friction_eps(target, old, P, before_normalization=raw)
    assert raw == dict(A=.251, B=.25, C=.25, D=.25)
    assert actual == pytest.approx({t: w / 1.001 for t, w in raw.items()})
    legacy = core.CalcParams("", "800D", False, 200, 63, friction_eps=.0015)
    assert "X" in core._apply_friction_eps(target, old, legacy)


def test_core_drops_small_exit_and_caps_final_portfolio(monkeypatch):
    tickers = list("ABCDEFGHIJKLMNOPQRS")
    prices = pd.DataFrame(100., index=pd.bdate_range(end=START, periods=300), columns=tickers)
    sectors = {t: t for t in tickers}
    sectors.update(A="tech", B="TECH", S=" tech ")
    monkeypatch.setattr(core, "compute_scores", lambda *_: pd.Series(range(19, 0, -1), index=tickers))
    buffered, _ = core.calculate_portfolio(tickers, P, lambda *_: prices, lambda _: sectors,
                                          prev_weights={"R": 1.0})
    assert set(buffered) == set("ABCDEFGHR")
    old = dict(A=.499, B=.5, S=.001)
    for _ in range(2):
        old, scores = core.calculate_portfolio(tickers, P, lambda *_: prices, lambda _: sectors,
                                               list(reversed(old)), old)
        assert old == pytest.approx(dict.fromkeys("ABCDEFGHI", 1/9))
        assert old.keys() == scores.attrs["candidate_weights"].keys()


@pytest.mark.parametrize("names", ["ABC", "ABCDEFGHIJ", "", "AB"])
def test_final_guard_blocks_invalid_outputs(names):
    weights = dict.fromkeys(names, 1/max(1, len(names)))
    sectors = {t: t if len(names) > 3 else "Tech" for t in names}
    with pytest.raises(DataQualityError, match="INVALID_PROCEED_TARGET"):
        core._check_proceed(weights, weights if names != "AB" else {"A": 1}, sectors, P)


def replay(*, falling=False, reverse=False, **changes):
    first = date(2024, 1, 2)
    sessions = trading_calendar("XNYS", first, END, "test").sessions_in_range(str(first), str(END))
    rows = tuple(research.SyntheticClose(
        day.date(), daily_bar_available_at(day.date()), "USD", research.PRICE_BASIS, "event_free",
        {"a": 102 if day.date() == END else 100.4 if day.date() == date(2025, 7, 31) else 100,
         "b": 100, "index": 1000-i if falling or (reverse and day.date() > START) else 1000+i},
    ) for i, day in enumerate(sessions))
    dataset = research.SyntheticDataset("synthetic-v2", {"a": "AAA", "b": "BBB", "index": "^GSPC"}, rows)
    options = dict(history_start=first, end=END, quantity_basis=research.QUANTITY_BASIS,
                   observed_at=daily_bar_available_at(END), params=P, profile=research.BALANCED_V2_PROFILE,
                   sectors={"AAA": "Tech", "BBB": "Tech"})
    return research.run_stage_b(dataset, PortfolioState(START, "USD", 10000, {}), **(options | changes))


def test_stage_b_full_entry_and_drift():
    result = replay()
    assert result["status"] == "qualified", result["diagnostics"]
    assert result["effective_parameters"]["portfolio_contract"] == "balanced_v2"
    assert result["model_versions"]["costs"] == "M1.80/D4-full"
    first, second = [d["booking"] for d in result["daily"] if d["booking"]]
    assert [first[k] for k in ("d4_turnover", "fees", "slippage", "net_nav")] == pytest.approx([1, 10, 5, 9985])
    signal = {"AAA": 100.4/200.4, "BBB": 100/200.4}
    trace = result["events"][1]["friction"]
    assert trace["candidate_weights"] == {"AAA": .5, "BBB": .5}
    assert {t: trace["previous_weights"][t] for t in signal} == pytest.approx(signal)
    assert trace["target_weights"] == pytest.approx(signal)
    assert second["d4_turnover"] == pytest.approx(102/202 - signal["AAA"])
    assert second["fees"] + second["slippage"] == pytest.approx(
        second["pretrade_nav"] * second["d4_turnover"] * .0015)


def test_hold_keeps_invested_units():
    result = replay(reverse=True)
    assert [event["action"] for event in result["events"]] == ["PROCEED", "HOLD"]
    first, second = [d["booking"] for d in result["daily"] if d["booking"]]
    assert first["state"]["quantities"] == second["state"]["quantities"] == {"AAA": 49.925, "BBB": 49.925}
    assert second["d4_turnover"] == second["fees"] == second["slippage"] == 0


def test_hold_does_not_invest():
    result = replay(falling=True)
    assert [event["action"] for event in result["events"]] == ["HOLD", "HOLD"]
    assert result["daily"][-1]["model_cash"] == 10000
    assert all(not day["model_quantities"] for day in result["daily"])


@pytest.mark.parametrize("changes", [
    dict(params=replace(P, friction_eps=.10)), dict(params=replace(P, max_active_names=10)),
    dict(params=replace(P, max_per_sector=3)), dict(params=replace(P, cost_bps=0)),
    dict(costs=ModelCosts(0, 0)), dict(profile=replace(research.BALANCED_V2_PROFILE, name="balanced_v1")),
    dict(params=core.CalcParams("", "800D", False, 200, 63)),
])
def test_version_mismatch_blocks_before_hold(changes):
    result = replay(falling=True, **changes)
    assert result["status"] == "blocked" and not result["events"]
    assert result["diagnostics"][0]["code"] == "INVALID_PORTFOLIO_CONTRACT"
