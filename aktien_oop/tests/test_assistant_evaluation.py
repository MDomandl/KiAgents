"""MR4: strategy evaluation, timing, measures, cost modes, F3/F3.1, F5 (plan v4 §8)."""

from dataclasses import replace
from datetime import date
from decimal import ROUND_DOWN, Decimal
import math
from pathlib import Path
import re
from types import MappingProxyType

import numpy as np
import pytest

from aktien_oop.assistant.demo.synthetic_package import build_synthetic_package
from aktien_oop.assistant.evaluation import (
    SCOPE_NOTE, FrozenTarget, evaluate_depot, universe_hints,
)
from aktien_oop.assistant.holdings import (
    Depot, DepotSettings, HoldingsContent, HoldingsRevision, Position, StrategyAssignment,
)
from aktien_oop.assistant.market_data import MarketDataUnavailable, PackageMarketData, Unavailable
from aktien_oop.assistant.money import Money
from aktien_oop.assistant.orders import order_costs
from aktien_oop.assistant.strategies import CATALOG, QUALIFICATION
from aktien_oop.assistant.timing import TimingRules, strategy_dates
from aktien_oop.core_calc import calculate_portfolio, transaction_cost_rate, weight_turnover

V = date(2026, 12, 22)
S = date(2026, 11, 30)
DEPOT = Depot("d1", "a1", "Demo", "USD")
ASSIGN = StrategyAssignment("d1", "balanced_v2", "1", date(2026, 1, 1))
DOC = Path(__file__).resolve().parents[1] / "docs" / "m219c-study.md"


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    return build_synthetic_package(tmp_path_factory.mktemp("mr4") / "pkg", end=V)


@pytest.fixture(scope="module")
def after_holiday(tmp_path_factory):
    """Package ending Monday 28.12.2026: p = 24.12., Christmas holiday between p and v."""
    return build_synthetic_package(tmp_path_factory.mktemp("mr4h") / "pkg", end=date(2026, 12, 28))


class Port:
    """The package port with optional overrides of strategy inputs and quotes."""

    def __init__(self, package, *, prices=None, regime=None, drop_quotes=(), strategy_error=None,
                 later_source=None):
        self.base = PackageMarketData(package.path, dataset_id=package.dataset_id,
                                      valuation_sha256=package.valuation_sha256, clock=package.clock)
        self.prices, self.regime, self.drop, self.error = prices, regime, set(drop_quotes), strategy_error
        self.later_source = later_source
        self.strategy_calls = self.snapshot_calls = 0

    def snapshot(self, symbols, **kwargs):
        self.snapshot_calls += 1
        snapshot = self.base.snapshot(symbols, **kwargs)
        if self.later_source and self.snapshot_calls > 1:
            snapshot = replace(snapshot, source=self.later_source)
        if self.drop & set(symbols):
            quotes = dict(snapshot.quotes)
            for symbol in self.drop & set(symbols):
                quotes[symbol] = Unavailable("MISSING_PRICE", symbol)
            snapshot = replace(snapshot, quotes=MappingProxyType(quotes))
        return snapshot

    def strategy_inputs(self, **kwargs):
        self.strategy_calls += 1
        if self.error:
            raise self.error
        inputs = self.base.strategy_inputs(**kwargs)
        changes = {}
        if self.prices:
            changes["prices"] = self.prices(inputs.prices.copy())
        if self.regime:
            changes["regime"] = self.regime(inputs.regime.copy())
        return replace(inputs, **changes)

    def price(self, symbol):
        return self.base.snapshot([symbol], target_currency="USD").quotes[symbol].price


def revision(positions=(), cash=(("USD", "10000"),), no=1):
    content = HoldingsContent(V, "listed" if positions else "explicit_empty",
                              tuple(Position.from_input(s, q) for s, q in positions),
                              tuple(Money(Decimal(a), c) for c, a in cash))
    return HoldingsRevision("d1", no, content, "manual", None if no == 1 else no - 1, "2026-12-22T00:00:00Z")


def run(port, rev, settings=None, *, frozen=None, v=None, assignment=ASSIGN, depot=DEPOT):
    return evaluate_depot(depot, settings or DepotSettings(), assignment, rev, port, valuation_date=v, frozen=frozen)


def by_symbol(evaluation):
    return {m.symbol: m for m in evaluation.measures}


def costs(fee="10", slip="5", mode="included", tolerance="0.15"):
    return DepotSettings(fee_bps=Decimal(fee), slippage_bps=Decimal(slip), cost_mode=mode,
                         tolerance_pp=Decimal(tolerance))


def selected(evidence, *symbols):
    """Selection evidence for an injected target (tests of the measure layer only)."""
    candidates = {**evidence["candidates"]}
    for symbol in symbols:
        candidates[symbol] = {**candidates[symbol], "status": "selected", "picked": "fill", "position": 1}
    return {**evidence, "candidates": candidates}


# --- timing ----------------------------------------------------------------------------


def test_strategy_dates_follow_d6_and_only_defaults_are_accepted():
    dates = strategy_dates(TimingRules(), V)
    assert (dates.signal_day, dates.execution_day) == (S, date(2026, 12, 1))
    assert (dates.next_signal_day, dates.next_execution_day) == (date(2026, 12, 31), date(2027, 1, 4))
    on_signal = strategy_dates(TimingRules(), date(2026, 12, 31))
    assert on_signal.signal_day == date(2026, 12, 31) and on_signal.execution_day == date(2027, 1, 4)
    with pytest.raises(ValueError):
        TimingRules(interval="weekly")


# --- use cases -------------------------------------------------------------------------


def test_rebuild_from_cash_only_uses_the_unchanged_core(package):
    port = Port(package)
    result = run(port, revision(), costs())
    assert result.status == "action_required" and result.valid
    assert result.frozen.action == "PROCEED" and result.frozen.v0 == V and result.frozen.signal_day == S
    assert {m.action for m in result.measures} == {"neu"} and len(result.measures) == 9
    # The target is exactly what the core returns for the same inputs (no second implementation).
    inputs = port.base.strategy_inputs(signal_day=S, period_days=800)
    weights, _ = calculate_portfolio(list(inputs.universe), CATALOG["balanced_v2"].params(S.isoformat()),
                                     lambda *_: inputs.prices, lambda _: dict(inputs.sectors),
                                     prev_holdings=[], prev_weights={"CASH": 1.0})
    assert dict(result.frozen.target_weights) == weights
    assert math.isclose(math.fsum(m.trade_value for m in result.measures), result.costs.net_nav, rel_tol=1e-12)
    assert result.costs.path == "book_rebalance" and result.costs.total > 0
    assert all(any(r.source == "selection_evidence" for r in m.reasons) for m in result.measures)
    assert result.qualification == QUALIFICATION and result.dates.next_execution_day == date(2027, 1, 4)


def test_rebalance_with_keeper_and_removal_and_two_portfolios_differ(package):
    port = Port(package)
    cash_only = run(port, revision(), costs())
    # Three held Technology titles: the 14-title universe keeps every holding in the buffer,
    # so the sector limit decides which keeper is removed.
    held = run(port, revision([("ZZAA", "20"), ("ZZAB", "10"), ("ZZAC", "5")], cash=(("USD", "2000"),)), costs())
    assert held.status == "action_required"
    measures = by_symbol(held)
    assert measures["ZZAA"].action == "reduzieren" and "Keeper" in measures["ZZAA"].reasons[0].text
    removed = [m for m in held.measures if m.action == "entfernen"]
    assert len(removed) == 1 and removed[0].target_weight == 0 and removed[0].sector == "Technology"
    assert removed[0].reasons[0].source == "selection_evidence" and "Sektorgrenze" in removed[0].reasons[0].text
    assert math.isclose(removed[0].trade_value, -removed[0].current_value, rel_tol=1e-12)
    # Reference path equals the direct formula per title: target weight × net NAV − actual value.
    for measure in held.measures:
        expected = measure.target_weight * held.costs.net_nav - measure.current_value
        assert measure.trade_value == pytest.approx(expected, rel=1e-9, abs=1e-9)
    assert dict(held.frozen.target_weights) != dict(cash_only.frozen.target_weights)
    assert held.frozen.keeper_input == ("ZZAA", "ZZAB", "ZZAC")
    # Cash after the measures: sum of trades = strategic cash − costs.
    cash = held.capital.strategic_capital - sum(m.current_value for m in held.measures)
    assert math.isclose(math.fsum(m.trade_value for m in held.measures), cash - held.costs.total, rel_tol=1e-9)


def aligned_revision(port, target, nav=10000.0):
    positions, invested = [], Decimal(0)
    for symbol, weight in sorted(target.items()):
        price = port.price(symbol)
        quantity = Decimal(repr(weight * nav / price)).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
        positions.append((symbol, str(quantity)))
        invested += quantity * Decimal(repr(price))
    rest = (Decimal(repr(nav)) - invested).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    return revision(positions, cash=(("USD", str(rest)),))


def test_aligned_depot_needs_no_change_and_tolerance_zero_rebalances(package):
    port = Port(package)
    target = dict(run(port, revision(), costs()).frozen.target_weights)
    aligned = aligned_revision(port, target)
    result = run(port, aligned, costs())
    assert result.status == "no_change" and result.costs is None
    assert {m.action for m in result.measures} == {"halten"}
    assert all(r.source in ("selection_evidence", "friction", "tolerance") for m in result.measures for r in m.reasons)
    strict = run(port, aligned, costs(tolerance="0"))
    assert strict.status == "action_required"


def test_cash_remainder_alone_does_not_trigger_rebalancing(package):
    port = Port(package)
    target = dict(run(port, revision(), costs()).frozen.target_weights)
    aligned = aligned_revision(port, target, nav=9900.0)
    content = replace(aligned.content, cash=(Money(aligned.content.cash[0].amount + Decimal("100"), "USD"),))
    with_cash = replace(aligned, content=content, content_sha256="")
    result = run(port, with_cash, costs())
    cash_share = 1 - math.fsum(m.current_weight for m in result.measures)
    # The cash share is about 1 % (> 0.15 pp), but only title weights count (F5 decision 23.12.2026).
    assert cash_share > 0.009 and result.status == "no_change"
    assert all(abs(m.weight_difference) < 0.0015 for m in result.measures)


def test_hold_keeps_holdings_and_hold_with_limit_violation_is_not_compliant(package):
    falling = Port(package, regime=lambda frame: frame.assign(**{"^GSPC": np.r_[frame["^GSPC"].to_numpy()[:-20],
                                                                              frame["^GSPC"].to_numpy()[-20:] * 0.5]}))
    hold = run(falling, revision([("ZZAA", "20"), ("ZZXU", "3")], cash=(("USD", "1000"),)), costs())
    assert hold.status == "no_change" and hold.code == "REGIME_HOLD" and hold.frozen.action == "HOLD"
    assert hold.costs is None
    cash_only = run(falling, revision(), costs())
    assert cash_only.status == "no_change" and cash_only.code == "REGIME_HOLD" and not cash_only.measures
    assert "Regimeregel HOLD" in cash_only.summary
    assert [(m.symbol, m.action, m.reasons[0].source) for m in hold.measures] == [("ZZAA", "halten", "regime")]
    assert [f.symbol for f in hold.foreign] == ["ZZXU"] and SCOPE_NOTE in hold.notes
    crowded = run(falling, revision([("ZZAA", "5"), ("ZZAB", "5"), ("ZZAC", "5")]), costs())
    assert crowded.status == "not_compliant" and crowded.code == "HOLD_WITH_LIMIT_VIOLATION"
    sector = [c for c in crowded.limits if c.name == "max_per_sector"][0]
    assert not sector.passed and sector.positions == ("ZZAA", "ZZAB", "ZZAC")


def test_actual_limit_violation_is_shown_and_rebalanced(package):
    result = run(Port(package), revision([("ZZAA", "5"), ("ZZAB", "5"), ("ZZAC", "5")]), costs())
    assert result.status == "action_required"
    checks = {(c.scope, c.name): c for c in result.limits}
    assert not checks["actual", "max_per_sector"].passed and checks["target", "max_per_sector"].passed
    assert checks["target", "max_titles"].value == "9" and checks["target", "budget"].passed


def test_contract_violation_of_an_injected_target_is_not_compliant(package):
    port = Port(package)
    rev = revision()
    first = run(port, rev, costs())
    ten = {symbol: 0.1 for symbol in first.frozen.universe[:10]}
    result = run(port, rev, costs(), frozen=replace(first.frozen, target_weights=MappingProxyType(ten)))
    assert result.status == "not_compliant" and result.code == "TARGET_LIMIT_VIOLATED" and not result.valid


def test_missing_reason_blocks_a_valid_proposal(package):
    port = Port(package)
    rev = revision()
    first = run(port, rev, costs())
    result = run(port, rev, costs(), frozen=replace(first.frozen, selection_evidence=None))
    assert result.status == "not_computable" and result.code == "REASON_MISSING"


# --- timing rules and frozen target ----------------------------------------------------


def test_price_update_reuses_the_frozen_target_and_reports_drift(package, after_holiday):
    rev = revision([("ZZAA", "20")], cash=(("USD", "5000"),))
    first = run(Port(package), rev, costs())
    assert first.status == "action_required" and not first.frozen.provisional and first.frozen.v0 == V
    later_port = Port(after_holiday)
    later = run(later_port, rev, costs(), frozen=first.frozen)
    assert later.frozen_reused and later.frozen is first.frozen and later_port.strategy_calls == 0
    assert later.status == "action_required" and later.valuation.valuation_date == date(2026, 12, 28)
    texts = [r.text for r in by_symbol(later)["ZZAA"].reasons]
    assert any(text.startswith("Drift seit v₀ 2026-12-22") for text in texts)
    # Never reused backwards in time.
    backwards = run(Port(package), rev, costs(), frozen=replace(first.frozen, v0=date(2026, 12, 23)))
    assert not backwards.frozen_reused


def test_stale_evaluation_is_not_frozen(package):
    """Decision 23.12.2026 (MR4-04): v0 only from an evaluation with current prices."""
    port = Port(package)
    rev = revision([("ZZAA", "20")], cash=(("USD", "5000"),))
    early = run(port, rev, costs(), v=date(2026, 12, 18))
    assert early.status == "stale" and early.code == "STALE_VALUATION" and not early.valid
    assert early.frozen.provisional and early.measures
    current = run(port, rev, costs(), frozen=early.frozen)
    assert not current.frozen_reused and current.frozen.v0 == V and not current.frozen.provisional


def test_frozen_evidence_is_read_only(package):
    frozen = run(Port(package), revision(), costs()).frozen
    with pytest.raises(TypeError):
        frozen.selection_evidence["candidates"]["ZZAA"]["status"] = "selected"
    with pytest.raises(TypeError):
        frozen.target_weights["ZZAA"] = 1.0


def test_correction_after_signal_freezes_a_new_target(package):
    port = Port(package)
    first = run(port, revision([("ZZAA", "20")], cash=(("USD", "5000"),)), costs())
    corrected = revision([("ZZAA", "10")], cash=(("USD", "5000"),), no=2)
    result = run(port, corrected, costs(), frozen=first.frozen)
    assert not result.frozen_reused and result.frozen.revision_no == 2 and result.frozen.v0 == V


def test_settings_change_recomputes_measures_with_the_same_target(package):
    port = Port(package)
    rev = revision([("ZZAA", "20")], cash=(("USD", "5000"),))
    included = run(port, rev, costs())
    shown = run(port, rev, costs(mode="display_only"), frozen=included.frozen)
    assert shown.frozen_reused and dict(shown.frozen.target_weights) == dict(included.frozen.target_weights)
    assert shown.cost_mode == "display_only" and shown.costs.mode == "display_only"
    assert by_symbol(shown)["ZZAC"].trade_value != by_symbol(included)["ZZAC"].trade_value
    # Same D4 formula on both paths.
    assert math.isclose(shown.costs.total, included.costs.total, rel_tol=1e-12)


def test_entry_and_assignment_after_signal_use_the_last_signal(package):
    late = StrategyAssignment("d1", "balanced_v2", "1", date(2026, 12, 10))
    result = run(Port(package), revision(), costs(), assignment=late)
    assert result.status == "action_required" and result.frozen.signal_day == S
    assert result.frozen.assignment_valid_from == date(2026, 12, 10)
    codes = [c.code for c in result.conventions]
    assert "ENTRY_ACTUAL_HOLDINGS" in codes and all(c.qualification == "wirtschaftlich nicht qualifiziert"
                                                    for c in result.conventions)
    future = StrategyAssignment("d1", "balanced_v2", "1", date(2026, 12, 23))
    assert run(Port(package), revision(), costs(), assignment=future).code == "STRATEGY_NOT_YET_ASSIGNED"


def test_display_currency_never_changes_the_evaluation(package):
    port = Port(package)
    rev = revision([("ZZAA", "20")], cash=(("USD", "5000"), ("EUR", "300")))
    usd = run(port, rev, costs(), depot=replace(DEPOT, display_currency="USD"))
    eur = run(port, rev, costs(), depot=DEPOT)
    assert usd.measures == eur.measures and usd.capital == eur.capital and usd.costs == eur.costs
    assert eur.valuation.display_rate is not None and usd.valuation.display_rate is None


# --- F3 / F3.1 -------------------------------------------------------------------------


def test_foreign_titles_stay_outside_the_strategy_nav(package):
    result = run(Port(package), revision([("ZZAA", "20"), ("ZZXU", "5"), ("ZZXE.DE", "3")],
                                         cash=(("USD", "2000"), ("EUR", "500"))), costs())
    assert result.status == "action_required"
    capital = result.capital
    assert capital.strategic_symbols == ("ZZAA",) and capital.cash_currencies == ("EUR", "USD")
    foreign = {f.symbol: f for f in result.foreign}
    assert set(foreign) == {"ZZXU", "ZZXE.DE"} and "Fremdtitel" in foreign["ZZXU"].reason
    assert math.isclose(capital.other_assets, foreign["ZZXU"].value + foreign["ZZXE.DE"].value)
    assert math.isclose(capital.depot_total, capital.strategic_capital + capital.other_assets, rel_tol=1e-12)
    assert "ZZXU" not in by_symbol(result) and SCOPE_NOTE in result.notes
    assert any("kein Währungstausch" in note for note in result.notes)
    unvalued = run(Port(package, drop_quotes=("ZZXU",)), revision([("ZZAA", "20"), ("ZZXU", "5")]), costs())
    assert unvalued.status == "action_required" and unvalued.capital.depot_total is None
    assert not unvalued.capital.other_assets_complete and "nicht bewertbar" in unvalued.foreign[0].reason


def test_gap_excluded_held_universe_title_is_removed_with_rule_reason(package):
    def gap(frame):
        frame.iloc[-1, frame.columns.get_loc("ZZAA")] *= 1.2
        return frame
    result = run(Port(package, prices=gap), revision([("ZZAA", "20")], cash=(("USD", "5000"),)), costs())
    assert result.status == "action_required"
    measure = by_symbol(result)["ZZAA"]
    assert measure.action == "entfernen" and measure.reasons[0].text.startswith("Gap-Filter")


@pytest.mark.parametrize("sessions, held, expected", [(259, True, "not_computable"), (260, True, "action_required"),
                                                       (259, False, "action_required")])
def test_history_259_260_for_held_and_non_held_universe_titles(package, sessions, held, expected):
    # The gap is injected behind the package adapter: the adapter itself blocks any unevidenced
    # leading gap (F7, MR4-08); evidenced short histories come with MR7.
    def short(frame):
        frame.iloc[:-sessions, frame.columns.get_loc("ZZAB")] = np.nan
        return frame
    rev = revision([("ZZAB", "5")] if held else [("ZZAA", "5")], cash=(("USD", "5000"),))
    result = run(Port(package, prices=short), rev, costs())
    assert result.status == expected
    if expected == "not_computable":
        assert result.code == "STRATEGY_NOT_COMPUTABLE" and "ZZAB" in result.detail
    elif not held:
        assert result.frozen.selection_evidence["candidates"]["ZZAB"]["status"] == "data_excluded"


def test_universe_hints_for_adding_and_import(package):
    inputs = Port(package).base.strategy_inputs(signal_day=S, period_days=800)
    hints = universe_hints(["ZZAA", "ZZXU", "SXR8.DE"], inputs.universe, {**inputs.sectors})
    assert [h.symbol for h in hints] == ["ZZXU", "SXR8.DE"]
    assert "außerhalb des Strategieuniversums" in hints[0].reason


# --- costs (F4, S-11) ------------------------------------------------------------------


def test_reduction_only_from_costs(package):
    port = Port(package)
    price = port.price("ZZAA")
    quantity = (Decimal(500) / Decimal(repr(price))).quantize(Decimal("1e-10"))
    rev = revision([("ZZAA", str(quantity))], cash=(("USD", "500"),))
    settings = costs(fee="200", slip="0")
    first = run(port, rev, settings)
    frozen = replace(first.frozen, target_weights=MappingProxyType({"ZZAA": 0.5, "ZZAB": 0.5}),
                     selection_evidence=selected(first.frozen.selection_evidence, "ZZAA", "ZZAB"))
    result = run(port, rev, settings, frozen=frozen)
    measure = by_symbol(result)["ZZAA"]
    assert result.costs.total == pytest.approx(10, abs=1e-6) and result.costs.net_nav == pytest.approx(990, abs=1e-6)
    assert measure.action == "reduzieren" and measure.trade_value == pytest.approx(-5, abs=1e-6)
    assert any(r.source == "cost_projection" and "ausschließlich aus Kosten" in r.text for r in measure.reasons)


def test_capital_requirement_990_15_1000_in_display_mode(package):
    port = Port(package)
    rev = revision(cash=(("USD", "1000"),))
    fee = (Decimal(15) / Decimal("990") * 10000).quantize(Decimal("1e-10"))
    first = run(port, rev, costs(fee=str(fee), slip="0", mode="display_only"))
    frozen = replace(first.frozen, target_weights=MappingProxyType({"ZZAA": 0.99, "CASH": 0.01}),
                     selection_evidence=selected(first.frozen.selection_evidence, "ZZAA"))
    shown = run(port, rev, costs(fee=str(fee), slip="0", mode="display_only"), frozen=frozen)
    assert by_symbol(shown)["ZZAA"].trade_value == pytest.approx(990)
    assert shown.costs.total == pytest.approx(15) and shown.costs.cash_after == pytest.approx(10)
    assert shown.costs.additional_capital == pytest.approx(5) and shown.costs.net_nav == 1000
    included = run(port, rev, costs(fee=str(fee), slip="0"), frozen=frozen)
    assert included.costs.additional_capital == 0 and included.costs.net_nav == pytest.approx(985)
    assert "CASH" not in by_symbol(included)


def test_holiday_between_p_and_v_in_the_reference_path(after_holiday):
    result = run(Port(after_holiday), revision([("ZZAA", "20")], cash=(("USD", "5000"),)), costs())
    assert result.valuation.valuation_date == date(2026, 12, 28) and result.status == "action_required"
    assert result.costs.path == "book_rebalance" and result.costs.total > 0


def test_missing_entry_price_and_changed_observation_are_not_computable(package):
    target = dict(run(Port(package), revision(), costs()).frozen.target_weights)
    entry = sorted(target)[0]
    missing = run(Port(package, drop_quotes=(entry,)), revision(), costs())
    assert missing.status == "not_computable" and missing.code == "TARGET_PRICE_MISSING" and entry in missing.detail
    changed = run(Port(package, later_source="package other"), revision(), costs())
    assert changed.status == "not_computable" and changed.code == "OBSERVATION_CHANGED"


def test_technical_cost_projection_failure_is_not_computable(package, monkeypatch):
    from aktien_oop.assistant import evaluation as module
    from aktien_oop.market_data_validation import DataQualityError, quality_issue

    def broken(*args, **kwargs):
        raise DataQualityError([quality_issue("MISSING_MODEL_PRICE", V, "test")])
    monkeypatch.setattr(module, "book_rebalance", broken)
    result = run(Port(package), revision(), costs())
    assert result.status == "not_computable" and result.code == "COST_PROJECTION_FAILED"


def test_no_strategic_capital_is_explained_and_never_valid_when_stale(package):
    rev = revision([("ZZXU", "5")], cash=())
    current = run(Port(package), rev, costs())
    assert current.status == "no_change" and current.code == "NO_STRATEGIC_CAPITAL"
    stale = run(Port(package), rev, costs(), v=date(2026, 12, 18))
    assert stale.status == "stale" and not stale.valid


def test_zero_costs_and_excessive_costs(package):
    port = Port(package)
    free = run(port, revision([("ZZAA", "20")], cash=(("USD", "5000"),)), costs(fee="0", slip="0"))
    assert free.costs.total == 0 and free.costs.net_nav == pytest.approx(free.costs.gross_nav, rel=1e-12)
    excessive = run(port, revision(), costs(fee="20000", slip="0"))
    assert excessive.status == "not_compliant" and excessive.code == "INSUFFICIENT_NAV_AFTER_COSTS"


def test_order_cost_function_matches_d4_analytically():
    rebuild = order_costs({}, 1000.0, {"A": 600.0, "B": 400.0}, 0.0, fee_bps=10, slippage_bps=5)
    assert rebuild.turnover == 1 and rebuild.total == pytest.approx(1.5)
    shift = order_costs({"A": 1000.0}, 0.0, {"B": 1000.0}, 0.0, fee_bps=10, slippage_bps=5)
    assert shift.turnover == 1 and shift.total == pytest.approx(1.5)
    mixed = order_costs({"A": 500.0}, 500.0, {"A": 250.0, "B": 750.0}, 0.0, fee_bps=10, slippage_bps=5)
    expected = 1000 * transaction_cost_rate(weight_turnover({"A": .5, "CASH": .5}, {"A": .25, "B": .75, "CASH": 0}),
                                            10, 5)
    assert mixed.total == pytest.approx(expected) and mixed.turnover == pytest.approx(0.75)


# --- errors and invalid input ----------------------------------------------------------


def test_invalid_inputs_and_unavailable_data(package):
    port = Port(package)
    assert run(port, revision(), assignment=None).code == "NO_STRATEGY_ASSIGNED"
    unknown = StrategyAssignment("d1", "balanced_v2", "9", date(2026, 1, 1))
    assert run(port, revision(), assignment=unknown).code == "UNKNOWN_STRATEGY_VERSION"
    assert run(port, None).code == "HOLDINGS_UNKNOWN"
    assert run(port, revision(), depot=Depot("d1", "a1", "Demo", "EUR")).code == "STRATEGY_CURRENCY_MISMATCH"
    failing = Port(package, strategy_error=MarketDataUnavailable("PROVIDER_DOWN", "fake"))
    down = run(failing, revision())
    assert down.status == "not_computable" and down.code == "STRATEGY_DATA_UNAVAILABLE" and not down.valid
    held_unvalued = run(Port(package, drop_quotes=("ZZAA",)), revision([("ZZAA", "5")]))
    assert held_unvalued.status == "not_computable" and held_unvalued.code == "STRATEGIC_PART_NOT_VALUED"
    before_signal = run(port, revision(), v=date(2026, 11, 27))
    assert before_signal.status == "stale" and before_signal.code == "VALUATION_BEFORE_SIGNAL"


def test_evaluation_never_changes_the_holdings(package):
    rev = revision([("ZZAA", "20")], cash=(("USD", "5000"),))
    before = rev.content.record_hash()
    run(Port(package), rev, costs())
    assert rev.content.record_hash() == before


# --- strategy evidence (M-17) ----------------------------------------------------------


def _number(text):
    text = text.strip().replace("−", "-").replace("+", "").replace(".", "").replace(",", ".")
    return None if text == "–" else float(text.rstrip(" %"))


def test_strategy_evidence_matches_the_documented_source():
    rows = {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 9 and cells[1] == "balanced_v2" and re.fullmatch(r"20\d\d", cells[0]):
            rows[int(cells[0])] = cells
    entry = CATALOG["balanced_v2"]
    assert entry.evidence.binding_eligible is False and (entry.evidence.fee_bps, entry.evidence.slippage_bps) == (10, 5)
    assert [y.year for y in entry.evidence.years] == sorted(rows)
    for year in entry.evidence.years:
        cells = rows[year.year]
        assert year.status == cells[2]
        assert year.proceed_hold_sell == (None if cells[3] == "–" else cells[3])
        for value, cell, scale in ((year.d4_turnover, cells[4], 100), (year.costs_usd, cells[5], 1),
                                   (year.net_return, cells[6], 100), (year.spy_return, cells[7], 100),
                                   (year.max_drawdown, cells[8], 100)):
            documented = _number(cell)
            assert (value is None) == (documented is None)
            if value is not None:
                assert value * scale == pytest.approx(documented)
    assert any("Volatilität" in gap for gap in entry.evidence.gaps)
    # Window and benchmark per year (D1/D2 table of the same document).
    windows = {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 10 and re.fullmatch(r"20\d\d", cells[0]):
            windows[int(cells[0])] = cells
    for year in entry.evidence.years:
        cells = windows[year.year]
        assert year.signal_start.strftime("%d.%m.%Y") == cells[3] and year.end.strftime("%d.%m.%Y") == cells[5]
        for value, cell in ((year.spy_window_return, cells[7]), (year.spy_max_drawdown, cells[8]),
                            (year.spy_volatility, cells[9])):
            assert value * 100 == pytest.approx(_number(cell))


# --- market-data port: strategy inputs -------------------------------------------------


def test_package_strategy_inputs_cover_the_signal_with_provenance(package):
    inputs = Port(package).base.strategy_inputs(signal_day=S, period_days=800)
    assert inputs.prices.index[-1].date() == S and inputs.regime.index[-1].date() == S
    assert list(inputs.prices.columns) == list(inputs.universe) and list(inputs.regime.columns) == ["^GSPC"]
    assert set(inputs.sectors) == set(inputs.universe) and inputs.source == f"package {package.dataset_id}"
    assert "nicht als historischer Sektorstand belegt" in inputs.sector_provenance


def test_package_strategy_inputs_refuse_uncovered_or_unavailable_signals(package):
    port = Port(package).base
    with pytest.raises(MarketDataUnavailable) as beyond:
        port.strategy_inputs(signal_day=date(2026, 12, 31), period_days=800)
    assert beyond.value.code == "STRATEGY_DATA_NOT_COVERED"
    early = PackageMarketData(package.path, dataset_id=package.dataset_id, valuation_sha256=package.valuation_sha256,
                              clock=lambda: package.observed_at.replace(year=2026, month=11, day=30))
    with pytest.raises(MarketDataUnavailable) as pending:
        early.strategy_inputs(signal_day=S, period_days=800)
    assert pending.value.code == "PACKAGE_CLOSE_NOT_YET_AVAILABLE"
