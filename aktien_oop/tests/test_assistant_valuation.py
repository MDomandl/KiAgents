"""MR2: depot valuation, FX rules (F2, F2.1) and display currency."""

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from types import MappingProxyType

import pytest

from aktien_oop.assistant.demo.synthetic_package import OTHER_EUR, OTHER_USD, build_synthetic_package
from aktien_oop.assistant.holdings import HoldingsContent, Position
from aktien_oop.assistant.market_data import (
    EventCoverage, MarketDataUnavailable, MarketSnapshot, PackageMarketData, Quote, Split, Unavailable,
)
from aktien_oop.assistant.money import FxRate, Money
from aktien_oop.assistant import valuation as valuation_module
from aktien_oop.assistant.valuation import CONVERSION_NOTE, display_view, value_depot, value_snapshot
from aktien_oop.market_data_validation import DataQualityError, quality_issue
from aktien_oop.portfolio_accounting import ModelClose, ModelCosts, PortfolioState, value_at_close

V = date(2026, 12, 22)
O = datetime(2026, 12, 23, 5, tzinfo=timezone.utc)
SRC = "package sha256:" + "a" * 64
EVENTS = EventCoverage(date(2026, 1, 2), V)


def quote(symbol, price, currency="USD", session=V, events=EVENTS, source=SRC, calendar="XNYS"):
    return Quote(symbol, price, currency, session, calendar, source, events)


def eur(rate="1.25", as_of=V, source=SRC):
    return FxRate("EUR", "USD", Decimal(rate), as_of, source)


def snapshot(quotes, fx=None, *, valuation_date=V, last=V, target="USD"):
    return MarketSnapshot(SRC, O, valuation_date, last, target, MappingProxyType(quotes),
                          MappingProxyType(fx if fx is not None else {"EUR": eur()}))


def holdings(positions=(), cash=(("USD", "500"),), as_of=V):
    return HoldingsContent(as_of, "listed" if positions else "explicit_empty",
                           tuple(Position.from_input(s, q) for s, q in positions),
                           tuple(Money(Decimal(a), c) for c, a in cash))


def by_key(valuation):
    return {(line.kind, line.key): line for line in valuation.lines}


class FailingPort:
    def snapshot(self, *args, **kwargs):
        raise MarketDataUnavailable("PROVIDER_DOWN", "fake")


# --- analytic ----------------------------------------------------------------------


def test_analytic_valuation_with_weights_and_cash_share():
    result = value_snapshot(holdings([("AAA", "10"), ("BBB", "3")]),
                            snapshot({"AAA": quote("AAA", 100.0), "BBB": quote("BBB", 50.0)}),
                            strategy_currency="USD")
    assert result.status == "complete" and result.summary == "Bewertung vollständig"
    assert result.total == 1650.0
    assert dict(result.weights) == {"AAA": 1000 / 1650, "BBB": 150 / 1650, "CASH": 500 / 1650}
    assert result.valuation_date == V and result.holdings_as_of == V and result.source == SRC
    assert not result.fx_dependent and not result.stale


def test_us_positions_go_through_value_at_close_bit_identically():
    positions = [("AAA", "3.3"), ("BRK.B", "7")]
    prices = {"AAA": 101.37, "BRK-B": 411.13}
    result = value_snapshot(holdings(positions, cash=(("USD", "0.1"),)),
                            snapshot({s: quote(s, p) for s, p in prices.items()}), strategy_currency="USD")
    model = value_at_close(PortfolioState(V, "USD", 0.1, {"AAA": 3.3, "BRK-B": 7.0}),
                           ModelClose(V, "USD", prices), O, ModelCosts(0, 0, 0))
    lines = by_key(result)
    assert lines[("position", "BRK-B")].value == model.position_values["BRK-B"]
    assert lines[("position", "AAA")].value == model.position_values["AAA"]
    assert result.total == model.nav


def test_eur_title_is_valued_with_fx_and_marked():
    result = value_snapshot(holdings([(OTHER_EUR, "4")], cash=()),
                            snapshot({OTHER_EUR: quote(OTHER_EUR, 20.0, "EUR")}), strategy_currency="USD")
    line = by_key(result)[("position", OTHER_EUR)]
    assert line.value == 4 * 20.0 * 1.25 and line.fx == eur() and line.fx_dependent
    assert line.note == f"FX-abhängig, FX EURUSD 1.25 vom {V.isoformat()} ({SRC})"
    assert result.fx_dependent and result.complete and dict(result.fx_rates) == {"EUR": eur()}


def test_eur_cash_is_converted_as_calculation_not_exchange():
    result = value_snapshot(holdings(cash=(("EUR", "100"), ("USD", "10"))), snapshot({}), strategy_currency="USD")
    lines = by_key(result)
    assert lines[("cash", "EUR")].value == 125.0 and lines[("cash", "EUR")].amount == Decimal(100)
    assert CONVERSION_NOTE in lines[("cash", "EUR")].note and "FX-abhängig" in lines[("cash", "EUR")].note
    assert lines[("cash", "EUR")].currency == "EUR"  # the holding stays EUR cash
    assert result.total == 135.0 and result.weights["CASH"] == 1.0


# --- not valued, incomplete --------------------------------------------------------


@pytest.mark.parametrize("fx, code", [
    ({}, "NO_FX_RATE"),
    ({"EUR": Unavailable("NO_FX_SOURCE")}, "NO_FX_SOURCE"),
    ({"EUR": eur(as_of=date(2026, 12, 21))}, "FX_DATE_MISMATCH"),
    ({"EUR": eur(source="package sha256:" + "b" * 64)}, "FX_FOREIGN_SOURCE"),
    ({"EUR": FxRate("USD", "EUR", Decimal("0.8"), V, SRC)}, "FX_PAIR_MISMATCH"),
])
def test_cash_without_valid_fx_is_not_valued(fx, code):
    result = value_snapshot(holdings(cash=(("EUR", "100"), ("USD", "10"))), snapshot({}, fx), strategy_currency="USD")
    line = by_key(result)[("cash", "EUR")]
    assert not line.valued and line.code == code
    assert result.status == "incomplete" and result.summary == "Bewertung unvollständig (1 von 2 bewertet)"
    assert result.weights is None and result.total is None and result.valued_total == 10.0
    assert "EUR" not in result.fx_rates


@pytest.mark.parametrize("item, code", [
    (None, "NO_VALUATION_DECLARATION"),
    (Unavailable("STALE_PRICE", "x"), "STALE_PRICE"),
    (quote("AAA", 10.0, events=None), "EVENTS_UNKNOWN"),
    (quote("AAA", 10.0, events=EventCoverage(date(2026, 12, 1), date(2026, 12, 20))), "EVENTS_NOT_COVERED"),
    (quote("AAA", 10.0, source="other"), "FOREIGN_SOURCE"),
    (quote("AAA", 10.0, session=date(2026, 12, 23)), "PRICE_AFTER_VALUATION_DATE"),
    (quote("AAA", 10.0, currency="GBP"), "FX_CURRENCY_NOT_SUPPORTED"),
    (quote("AAA", 10.0, session=date(2026, 11, 20)), "STALE_PRICE"),
    (quote("AAA", 10.0, session=date(2026, 12, 21)), "STALE_PRICE"),
    (quote("AAA", 10.0, currency="EUR", session=date(2026, 12, 21), calendar="XETR"), "STALE_PRICE"),
    (quote("AAA", 10.0, calendar="NOPE"), "UNKNOWN_CALENDAR"),
])
def test_position_problems_block_only_that_position(item, code):
    quotes = {"BBB": quote("BBB", 5.0)} | ({} if item is None else {"AAA": item})
    result = value_snapshot(holdings([("AAA", "1"), ("BBB", "2")]), snapshot(quotes), strategy_currency="USD")
    lines = by_key(result)
    assert lines[("position", "AAA")].code == code and not lines[("position", "AAA")].valued
    assert lines[("position", "BBB")].value == 10.0
    assert result.summary == "Bewertung unvollständig (2 von 3 bewertet)"
    assert result.total is None and result.valued_total == 510.0


@pytest.mark.parametrize("as_of, split_day, blocked", [
    (date(2026, 12, 10), date(2026, 12, 15), True),   # holdings before, price after split
    (date(2026, 12, 15), date(2026, 12, 15), False),  # holdings already split-adjusted
    (date(2026, 12, 10), date(2026, 12, 10), False),
    (date(2026, 12, 23), date(2026, 12, 23), True),   # split after v, before t_b
])
def test_split_between_holdings_and_price_requires_confirmation(as_of, split_day, blocked):
    events = EventCoverage(date(2026, 1, 2), date(2026, 12, 31), (Split(split_day, Decimal(2)),))
    result = value_snapshot(holdings([("AAA", "10")], as_of=as_of),
                            snapshot({"AAA": quote("AAA", 10.0, events=events)}), strategy_currency="USD")
    line = by_key(result)[("position", "AAA")]
    assert (line.code == "SPLIT_BETWEEN_HOLDINGS_AND_VALUATION") is blocked
    assert line.valued is not blocked
    if blocked:
        assert "Bestand nach Kapitalmaßnahme bestätigen" in line.note


def test_unknown_and_empty_holdings():
    # value_depot handles unknown holdings before any market access.
    result = value_depot(None, FailingPort(), strategy_currency="USD")
    assert result.status == "holdings_unknown" and result.total is None
    empty = value_snapshot(holdings(cash=()), snapshot({}), strategy_currency="USD")
    assert empty.status == "complete" and empty.total == 0.0 and empty.weights is None
    cash_only = value_snapshot(holdings(), snapshot({}), strategy_currency="USD")
    assert cash_only.total == 500.0 and dict(cash_only.weights) == {"CASH": 1.0}


def test_provider_failure_never_looks_like_a_valuation():
    result = value_depot(holdings([("AAA", "1")]), FailingPort(), strategy_currency="USD")
    assert result.status == "unavailable" and result.total is None and result.lines == ()
    assert result.code == "PROVIDER_UNAVAILABLE" and "PROVIDER_DOWN" in result.detail
    assert result.summary.startswith("Nicht bewertbar: Kurslieferant nicht verfügbar")


def test_stale_valuation_date_is_visible_in_the_summary():
    result = value_snapshot(holdings(), snapshot({}, last=date(2026, 12, 23)), strategy_currency="USD")
    assert result.stale and result.complete
    assert result.summary == ("Bewertung vollständig; Datenstand veraltet (Bewertung zum 2026-12-22, "
                              "letzte vollständige Sitzung 2026-12-23)")


def test_xetr_quote_on_us_only_session_is_current():
    v = date(2026, 12, 24)  # XNYS session, XETR closed
    result = value_snapshot(holdings([(OTHER_EUR, "2")], cash=()),
                            snapshot({OTHER_EUR: quote(OTHER_EUR, 10.0, "EUR", date(2026, 12, 23), calendar="XETR",
                                                       events=EventCoverage(date(2026, 1, 2), v))},
                                     {"EUR": eur(as_of=v)}, valuation_date=v, last=v),
                            strategy_currency="USD")
    assert result.complete and result.total == 25.0


def test_value_at_close_is_used_for_us_positions(monkeypatch):
    calls = []
    def spy(state, close, observed_at, costs):
        calls.append((dict(state.quantities), dict(close.prices), state.cash))
        return value_at_close(state, close, observed_at, costs)
    monkeypatch.setattr(valuation_module, "value_at_close", spy)
    value_snapshot(holdings([("AAA", "2"), (OTHER_EUR, "1")], cash=(("USD", "5"), ("EUR", "4"))),
                   snapshot({"AAA": quote("AAA", 10.0), OTHER_EUR: quote(OTHER_EUR, 3.0, "EUR")}),
                   strategy_currency="USD")
    assert calls == [({"AAA": 2.0}, {"AAA": 10.0}, 10.0)]  # 5 USD + 4 EUR * 1.25


def test_model_valuation_failure_is_not_a_valuation(monkeypatch):
    def fail(*args):
        raise DataQualityError([quality_issue("UNREPRESENTABLE_MODEL_WEIGHT", V, "model_accounting")])
    monkeypatch.setattr(valuation_module, "value_at_close", fail)
    result = value_snapshot(holdings([("AAA", "1")]), snapshot({"AAA": quote("AAA", 1.0)}), strategy_currency="USD")
    assert result.status == "unavailable" and result.code == "UNREPRESENTABLE_MODEL_WEIGHT"
    assert result.total is None and result.valued_total is None and result.lines == ()


class InvalidDatePort:
    def snapshot(self, *args, **kwargs):
        from aktien_oop.assistant.market_data import InvalidValuationRequest
        raise InvalidValuationRequest("VALUATION_DATE_NOT_SESSION", "2026-12-19")


def test_invalid_valuation_date_is_not_reported_as_provider_failure():
    result = value_depot(holdings([("AAA", "1")]), InvalidDatePort(), strategy_currency="USD")
    assert result.status == "unavailable" and result.code == "VALUATION_DATE_NOT_SESSION"
    assert "Handelstag" in result.summary and "Kurslieferant" not in result.summary


def test_snapshot_for_other_target_currency_is_rejected():
    result = value_snapshot(holdings(), snapshot({}, target="EUR"), strategy_currency="USD")
    assert result.status == "unavailable" and result.code == "TARGET_CURRENCY_MISMATCH"


# --- display currency --------------------------------------------------------------


def test_display_currency_converts_only_the_presentation():
    valuation = value_snapshot(holdings([("AAA", "10")], cash=(("USD", "250"),)),
                               snapshot({"AAA": quote("AAA", 100.0)}), strategy_currency="USD")
    frozen = replace(valuation)
    assert display_view(valuation, "EUR").currency == "USD"  # value_snapshot carries no display rate
    view = display_view(valuation, "EUR", eur())
    assert view.currency == "EUR" and view.total == 1250.0 / 1.25 and view.values == (800.0, 200.0)
    assert "EURUSD 1.25" in view.note and "nur Darstellung" in view.note
    assert view.status == "complete" and view.summary == "Bewertung vollständig"
    assert valuation == frozen and valuation.total == 1250.0
    assert display_view(valuation, "USD").values == (1000.0, 250.0)


def test_partial_display_keeps_status_and_has_no_total():
    valuation = value_snapshot(holdings(cash=(("EUR", "100"), ("USD", "10"))), snapshot({}, {}),
                               strategy_currency="USD")
    view = display_view(valuation, "EUR", eur())
    assert view.currency == "EUR" and view.total is None and view.valued_total == 8.0
    assert view.status == "incomplete" and view.summary == "Bewertung unvollständig (1 von 2 bewertet)"


@pytest.mark.parametrize("rate, text", [
    (eur(as_of=date(2026, 12, 21)), "passt nicht zum Bewertungsstichtag"),
    (eur(source="other"), "fremder Quelle"),
    (FxRate("GBP", "USD", Decimal(1), V, SRC), "falsches Währungspaar"),
])
def test_display_falls_back_to_strategy_currency(rate, text):
    valuation = value_snapshot(holdings(), snapshot({}), strategy_currency="USD")
    view = display_view(valuation, "EUR", rate)
    assert view.currency == "USD" and view.total == 500.0 and text in view.note
    no_rate = display_view(value_snapshot(holdings(), snapshot({}, {}), strategy_currency="USD"), "EUR")
    assert no_rate.currency == "USD" and "kein FX-Kurs" in no_rate.note


# --- end to end with the synthetic package -----------------------------------------


@pytest.fixture(scope="module")
def pkg(tmp_path_factory):
    return build_synthetic_package(tmp_path_factory.mktemp("val") / "p", end=V, sessions=30)


def test_display_currency_does_not_change_the_record_for_usd_only_holdings(pkg):
    adapter = PackageMarketData(pkg.path, dataset_id=pkg.dataset_id, valuation_sha256=pkg.valuation_sha256,
                                clock=pkg.clock)
    usd_only = holdings([("ZZAA", "4")])
    plain = value_depot(usd_only, adapter, strategy_currency="USD")
    shown = value_depot(usd_only, adapter, strategy_currency="USD", display_currency="EUR")
    assert plain == shown and dict(shown.fx_rates) == {} and plain.display_rate is None
    assert shown.display_rate.base == "EUR" and display_view(shown, "EUR").currency == "EUR"


def test_holdings_entered_on_observation_day_are_valued(pkg):
    adapter = PackageMarketData(pkg.path, dataset_id=pkg.dataset_id, valuation_sha256=pkg.valuation_sha256,
                                clock=pkg.clock)
    today = holdings([("ZZAA", "4"), (OTHER_EUR, "1")], as_of=pkg.observed_at.date())
    result = value_depot(today, adapter, strategy_currency="USD")
    assert pkg.observed_at.date() > result.valuation_date and result.complete


def test_end_to_end_two_depots_and_display_invariance(pkg):
    adapter = PackageMarketData(pkg.path, dataset_id=pkg.dataset_id, valuation_sha256=pkg.valuation_sha256,
                                clock=pkg.clock)
    first = holdings([("ZZAA", "10"), ("ZZCB.B", "3"), (OTHER_EUR, "5")], cash=(("USD", "1000"), ("EUR", "500")))
    second = holdings([("ZZAA", "1"), (OTHER_USD, "2"), ("ZZQQ", "1")])
    plain = value_depot(first, adapter, strategy_currency="USD")
    shown = value_depot(first, adapter, strategy_currency="USD", display_currency="EUR")
    assert plain == shown and plain.complete and plain.fx_dependent
    assert by_key(plain)[("position", "ZZCB-B")].valued
    view = display_view(shown, "EUR")
    assert view.currency == "EUR" and view.total == pytest.approx(plain.total / float(shown.display_rate.rate))
    other = value_depot(second, adapter, strategy_currency="USD")
    assert other.status == "incomplete" and other.summary.endswith("(3 von 4 bewertet)")
    assert by_key(other)[("position", "ZZAA")].value == pytest.approx(by_key(plain)[("position", "ZZAA")].value / 10)


def test_unresolvable_calendar_is_a_provider_failure(pkg):
    adapter = PackageMarketData(pkg.path, dataset_id=pkg.dataset_id, valuation_sha256=pkg.valuation_sha256,
                                clock=lambda: datetime(2300, 1, 5, tzinfo=timezone.utc))
    result = value_depot(holdings([("ZZAA", "1")]), adapter, strategy_currency="USD")
    assert result.status == "unavailable" and result.code == "PROVIDER_UNAVAILABLE"
