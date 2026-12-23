from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from aktien_oop.assistant.exchange_csv import format_holdings, parse_holdings
from aktien_oop.assistant.holdings import (
    DepotSettings, HoldingsContent, Position, instrument_symbol,
)
from aktien_oop.assistant.money import AssistantInputError, FxRate, Money, decimal_value

DAY = date(2026, 12, 22)


def csv_text(status="listed", rows=("position,AAPL,10,,,",), *, as_of="2026-12-22", currency="USD",
             extra_header=""):
    return (f"format=aktien_oop.holdings.v1\nholdings_status={status}\nas_of={as_of}\ncurrency={currency}\n"
            f"{extra_header}type,symbol,quantity,amount,currency,settlement_currency\n" + "\n".join(rows) + "\n")


def code(excinfo):
    return excinfo.value.code


# -- instrument identity (M330-407) ---------------------------------------
@pytest.mark.parametrize("raw, expected", [
    ("brk.b", "BRK-B"), ("BRK-B", "BRK-B"), (" AAPL ", "AAPL"), ("FB", "META"),
    ("SXR8.DE", "SXR8.DE"), ("sxr8.de", "SXR8.DE"), ("VOD.L", "VOD.L"), ("7203.T", "7203.T"),
    ("RELIANCE.NS", "RELIANCE.NS"), ("BRK.A", "BRK-A"), ("BF.B", "BF-B"), ("SHOP.TO", "SHOP.TO"),
])
def test_instrument_symbol_keeps_venue_suffix_and_normalizes_us_symbols(raw, expected):
    assert instrument_symbol(raw) == expected


@pytest.mark.parametrize("raw", ["", "  ", "CASH", "AA PL", None, 12, "A" * 40])
def test_instrument_symbol_rejects_invalid_input(raw):
    with pytest.raises(AssistantInputError) as excinfo:
        instrument_symbol(raw)
    assert code(excinfo) == "INVALID_SYMBOL"


# -- holdings content -------------------------------------------------------
def test_explicit_empty_depot_with_and_without_cash_is_valid():
    assert HoldingsContent(DAY, "explicit_empty").positions == ()
    content = HoldingsContent(DAY, "explicit_empty", cash=(Money(Decimal("1000"), "USD"),))
    assert content.cash[0].amount == Decimal(1000)


def test_cash_only_without_explicit_empty_is_rejected():
    with pytest.raises(AssistantInputError) as excinfo:
        HoldingsContent(DAY, "listed", cash=(Money(Decimal("1000"), "USD"),))
    assert code(excinfo) == "LISTED_WITHOUT_POSITIONS"


def test_explicit_empty_with_positions_is_rejected():
    with pytest.raises(AssistantInputError) as excinfo:
        HoldingsContent(DAY, "explicit_empty", positions=(Position.from_input("AAPL", Decimal(1)),))
    assert code(excinfo) == "EMPTY_STATUS_WITH_POSITIONS"


def test_alias_duplicates_are_rejected_after_normalization():
    with pytest.raises(AssistantInputError) as excinfo:
        HoldingsContent(DAY, "listed", positions=(Position.from_input("BRK.B", Decimal(1)),
                                                  Position.from_input("BRK-B", Decimal(2))))
    assert code(excinfo) == "DUPLICATE_SYMBOL"
    assert "BRK.B" in excinfo.value.detail


def test_duplicate_cash_currency_and_negative_cash_are_rejected():
    with pytest.raises(AssistantInputError) as excinfo:
        HoldingsContent(DAY, "explicit_empty", cash=(Money(Decimal(1), "USD"), Money(Decimal(2), "USD")))
    assert code(excinfo) == "DUPLICATE_CASH_CURRENCY"
    with pytest.raises(AssistantInputError) as excinfo:
        HoldingsContent(DAY, "explicit_empty", cash=(Money(Decimal(-1), "USD"),))
    assert code(excinfo) == "INVALID_CASH"


@pytest.mark.parametrize("quantity", [Decimal(0), Decimal(-1), "nan", "inf", 1.5, True])
def test_position_quantity_must_be_positive_finite_decimal(quantity):
    with pytest.raises(AssistantInputError):
        Position.from_input("AAPL", quantity)


def test_content_hash_ignores_input_spelling_and_order():
    a = HoldingsContent(DAY, "listed", positions=(Position.from_input("BRK.B", Decimal("1.50")),
                                                  Position.from_input("AAPL", Decimal(2))),
                        cash=(Money(Decimal("10"), "USD"), Money(Decimal("5"), "EUR")))
    b = HoldingsContent(DAY, "listed", positions=(Position.from_input("AAPL", Decimal("2.0")),
                                                  Position.from_input("BRK-B", Decimal("1.5"))),
                        cash=(Money(Decimal("5.00"), "EUR"), Money(Decimal("10"), "USD")))
    assert a.content_hash() == b.content_hash()
    assert a.record_hash() != b.record_hash()  # the original spelling is part of the stored record
    assert HoldingsContent.from_record(a.as_record()) == a


def test_stored_identity_is_not_re_resolved_through_aliases(monkeypatch):
    from aktien_oop import config
    content = HoldingsContent(DAY, "listed", positions=(Position.from_input("ABC", Decimal(1)),))
    monkeypatch.setitem(config.ALIASES, "ABC", "XYZ")  # alias added later
    rebuilt = HoldingsContent.from_record(content.as_record())
    assert rebuilt.positions[0].symbol == "ABC" and rebuilt.record_hash() == content.record_hash()
    assert Position.from_input("abc", Decimal(1)).symbol == "XYZ"


@pytest.mark.parametrize("value, expected", [
    ("1234567890123456", "NUMBER_TOO_LARGE"), ("1e999999", "NUMBER_TOO_LARGE"),
    ("0.00000000001", "NUMBER_TOO_PRECISE"), ("1e-999999", "NUMBER_TOO_PRECISE"), ("1e-1000029", "NUMBER_TOO_PRECISE"),
    ("1.0000000000000000000000000000001", "NUMBER_TOO_PRECISE"),
])
def test_decimal_limits_reject_instead_of_rounding(value, expected):
    with pytest.raises(AssistantInputError) as excinfo:
        decimal_value(value, "x")
    assert code(excinfo) == expected


def test_decimals_within_limits_stay_exact_and_distinct():
    a = decimal_value("123456789012345.0000000001", "x")
    b = decimal_value("123456789012345.0000000002", "x")
    assert a != b and str(a) == "123456789012345.0000000001"


def test_settings_defaults_and_timing_rules():
    settings = DepotSettings()
    assert (settings.tolerance_pp, settings.cost_mode, settings.quantity_decimals) == (Decimal("0.15"), "included", 0)
    assert DepotSettings.from_record(settings.as_record()) == settings
    assert DepotSettings(tolerance_pp=Decimal(0), fee_bps=Decimal(0)).tolerance_pp == 0
    with pytest.raises(AssistantInputError) as excinfo:
        DepotSettings(interval="weekly")
    assert code(excinfo) == "UNSUPPORTED_TIMING_RULE"
    for kwargs in ({"fee_bps": Decimal(-1)}, {"cost_mode": "free"}, {"quantity_decimals": 9}):
        with pytest.raises(AssistantInputError):
            DepotSettings(**kwargs)


def test_money_and_fx_types_validate_currency_and_source():
    with pytest.raises(AssistantInputError):
        Money(Decimal(1), "usd")
    rate = FxRate("EUR", "USD", Decimal("1.0850"), DAY, "synthetic")
    assert rate.rate == Decimal("1.085")
    for args in (("EUR", "EUR", Decimal(1), DAY, "s"), ("EUR", "USD", Decimal(0), DAY, "s"),
                 ("EUR", "USD", Decimal(1), DAY, " ")):
        with pytest.raises(AssistantInputError):
            FxRate(*args)
    assert decimal_value("1E+2", "x") == Decimal(100)


# -- CSV exchange v1 --------------------------------------------------------
def test_csv_round_trip_keeps_venues_settlement_and_multiple_cash_rows():
    text = csv_text(rows=("position,BRK.B,10,,,EUR", "position,SXR8.DE,2.5,,,EUR", "position,AAPL,3,,,",
                          "cash,,,1000.50,USD,", "cash,,,200,EUR,"))
    content = parse_holdings(text, strategy_currency="USD")
    assert [p.symbol for p in content.positions] == ["AAPL", "BRK-B", "SXR8.DE"]
    assert {p.symbol: p.raw_symbol for p in content.positions}["BRK-B"] == "BRK.B"
    assert {m.currency: m.amount for m in content.cash} == {"EUR": Decimal(200), "USD": Decimal("1000.5")}
    exported = format_holdings(content, strategy_currency="USD")
    again = parse_holdings(exported, strategy_currency="USD")
    assert again.content_hash() == content.content_hash()
    assert format_holdings(again, strategy_currency="USD") == exported
    assert "SXR8.DE" in exported and "1000.5," in exported


def test_csv_accepts_bom_bytes_and_explicit_empty_cash_only():
    data = ("\ufeff" + csv_text("explicit_empty", rows=("cash,,,500,USD,",))).encode("utf-8")
    content = parse_holdings(data, strategy_currency="USD")
    assert content.status == "explicit_empty" and content.cash == (Money(Decimal(500), "USD"),)


@pytest.mark.parametrize("text, expected", [
    (csv_text("listed", rows=("cash,,,500,USD,",)), "LISTED_WITHOUT_POSITIONS"),
    (csv_text(rows=("position,BRK.B,1,,,", "position,BRK-B,2,,,")), "DUPLICATE_SYMBOL"),
    (csv_text(extra_header="as_of=2026-12-21\n"), "CONFLICTING_HEADER"),
    (csv_text(currency="EUR"), "CURRENCY_MISMATCH"),
    (csv_text(as_of="22.12.2026"), "INVALID_DATE"),
    (csv_text().replace("aktien_oop.holdings.v1", "other.v9"), "UNSUPPORTED_FORMAT"),
    (csv_text().replace("currency=USD\n", ""), "MISSING_HEADER"),
    (csv_text(extra_header="owner=me\n"), "UNKNOWN_HEADER"),
    (csv_text(rows=("position,AAPL,1,100,USD,",)), "INVALID_ROW"),
    (csv_text(rows=("cash,AAPL,,100,USD,",)), "INVALID_ROW"),
    (csv_text(rows=("position,AAPL,1,5",)), "INVALID_ROW"),
    (csv_text(rows=("stock,AAPL,1,,,",)), "INVALID_ROW_TYPE"),
    (csv_text(rows=("position,AAPL,\"1,5\",,,",)), "INVALID_NUMBER"),
    (csv_text(rows=("position,AAPL,0,,,",)), "NONPOSITIVE_NUMBER"),
    (csv_text(rows=("cash,,,-1,USD,",)), "NEGATIVE_NUMBER"),
    (csv_text(rows=("position,AAPL,1,,,", "cash,,,1,USD,EUR")), "INVALID_ROW"),
    (csv_text(rows=("cash,,,500,USD,",)).replace("holdings_status=listed\n", ""), "MISSING_HEADER"),
    (csv_text(rows=("position,AAPL,1,,,", "position,MSFT,1,,,")).replace("settlement_currency", "x"),
     "INVALID_COLUMNS"),
])
def test_csv_rejects_invalid_or_contradictory_files(text, expected):
    with pytest.raises(AssistantInputError) as excinfo:
        parse_holdings(text, strategy_currency="USD")
    assert code(excinfo) == expected


def test_csv_sums_cash_rows_of_one_currency_exactly():
    content = parse_holdings(csv_text("explicit_empty", rows=("cash,,,0.1,USD,", "cash,,,0.2,USD,",
                                                              "cash,,,5,EUR,")), strategy_currency="USD")
    assert {m.currency: m.amount for m in content.cash} == {"EUR": Decimal(5), "USD": Decimal("0.3")}


def test_cash_sum_is_independent_of_the_ambient_decimal_context():
    from decimal import localcontext
    with localcontext() as context:
        context.prec = 6
        content = parse_holdings(csv_text("explicit_empty", rows=("cash,,,10000,USD,", "cash,,,0.01,USD,")),
                                 strategy_currency="USD")
    assert content.cash[0].amount == Decimal("10000.01")


def test_csv_settlement_column_is_optional():
    text = csv_text(rows=("position,SXR8.DE,2,,", "cash,,,10,EUR")).replace(
        "type,symbol,quantity,amount,currency,settlement_currency", "type,symbol,quantity,amount,currency")
    content = parse_holdings(text, strategy_currency="USD")
    assert content.positions[0].symbol == "SXR8.DE" and content.positions[0].settlement_currency is None
    with pytest.raises(AssistantInputError) as excinfo:
        parse_holdings(text.replace("position,SXR8.DE,2,,", "position,SXR8.DE,2,,,EUR"), strategy_currency="USD")
    assert code(excinfo) == "INVALID_ROW"


def test_csv_rejects_oversized_and_non_utf8_files():
    with pytest.raises(AssistantInputError) as excinfo:
        parse_holdings(b"x" * (1024 * 1024 + 1), strategy_currency="USD")
    assert code(excinfo) == "FILE_TOO_LARGE"
    with pytest.raises(AssistantInputError) as excinfo:
        parse_holdings(csv_text().encode("utf-16"), strategy_currency="USD")
    assert code(excinfo) == "INVALID_ENCODING"
