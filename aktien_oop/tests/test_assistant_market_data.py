"""MR2: synthetic package, valuation contract and package market-data adapter."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import gzip
from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree

import pytest

from aktien_oop.assistant.demo.synthetic_package import (
    FX, OTHER_EUR, OTHER_USD, UNIVERSE, build_synthetic_package,
)
from aktien_oop.assistant.market_data import (
    ContractError, InvalidValuationRequest, MarketDataUnavailable, PackageMarketData, Quote, Unavailable,
    fx_decimal, last_complete_session, parse_valuation_contract,
)
from aktien_oop.price_datastore import compute_dataset_id, load_price_package

END = date(2026, 12, 22)  # Tuesday; XNYS and XETR session
TICKERS = [ticker for ticker, _ in UNIVERSE]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    return build_synthetic_package(tmp_path_factory.mktemp("pkg") / "base", end=END, sessions=30)


@pytest.fixture
def pkg(base, tmp_path):
    """A private copy that a test may change."""
    path = copytree(base.path, tmp_path / "copy")
    return type(base)(path, base.dataset_id, base.valuation_sha256, base.observed_at)


def port(pkg, *, sha=None, dataset_id=None, clock=None):
    return PackageMarketData(pkg.path, dataset_id=dataset_id or pkg.dataset_id,
                             valuation_sha256=sha or pkg.valuation_sha256, clock=clock or pkg.clock)


def snap(adapter, symbols=("ZZAA",), **options):
    return adapter.snapshot(list(symbols), target_currency="USD", **options)


def csv_price(path, role, ticker, day):
    rows = gzip.decompress((path / f"prices-{role}.csv.gz").read_bytes()).decode().splitlines()
    header = rows[0].split(",")
    for row in rows[1:]:
        cells = row.split(",")
        if cells[0] == day.isoformat():
            return cells[header.index(ticker)]
    raise KeyError(day)


def rewrite_contract(pkg, change):
    file = pkg.path / "valuation.json"
    contract = json.loads(file.read_bytes())
    change(contract)
    data = json.dumps(contract).encode()
    file.write_bytes(data)
    return sha256(data).hexdigest()


def rewrite_matrix(pkg, role, change):
    """Change one price matrix, re-pin manifest and contract; returns (dataset_id, sha)."""
    file = pkg.path / f"prices-{role}.csv.gz"
    rows = [line.split(",") for line in gzip.decompress(file.read_bytes()).decode().splitlines()]
    change(rows)
    file.write_bytes(gzip.compress(("\n".join(",".join(r) for r in rows) + "\n").encode(), mtime=0))
    manifest_file = pkg.path / "manifest.json"
    manifest = json.loads(manifest_file.read_bytes())
    manifest["sha256"][file.name] = sha256(file.read_bytes()).hexdigest()
    manifest["dataset_id"] = compute_dataset_id(manifest)
    manifest_file.write_bytes(json.dumps(manifest).encode())
    sha = rewrite_contract(pkg, lambda c: c.update(dataset_id=manifest["dataset_id"]))
    return manifest["dataset_id"], sha


# --- generator ---------------------------------------------------------------------


def test_generator_is_deterministic_and_loads_with_shared_reader(base, tmp_path):
    again = build_synthetic_package(tmp_path / "again", end=END, sessions=30)
    assert (again.dataset_id, again.valuation_sha256, again.observed_at) == (
        base.dataset_id, base.valuation_sha256, base.observed_at)
    for file in base.path.iterdir():
        assert (again.path / file.name).read_bytes() == file.read_bytes()
    package = load_price_package(base.path, expected_dataset_id=base.dataset_id)
    assert set(package.series) == {"strategy_close", "regime_close", "valuation_close",
                                   "valuation_close_xetr", "fx_close"}
    assert package.series["strategy_close"].price_basis == "adjusted_close"
    assert package.series["valuation_close_xetr"].calendar == "XETR"
    assert package.universe == tuple(TICKERS) and package.sectors["ZZCB-B"] == "Financials"
    assert package.series["valuation_close"].end == END
    assert base.observed_at == datetime(2026, 12, 23, 5, tzinfo=timezone.utc)
    assert "synthetic" in package.source


def test_generator_refuses_non_empty_target_and_non_session_end(base, tmp_path):
    with pytest.raises(FileExistsError):
        build_synthetic_package(base.path, end=END, sessions=30)
    with pytest.raises(ValueError):
        build_synthetic_package(tmp_path / "x", end=date(2026, 12, 25), sessions=30)


def test_split_changes_only_unadjusted_closes(tmp_path):
    split_day = date(2026, 12, 15)
    split = build_synthetic_package(tmp_path / "s", end=END, sessions=30, splits={"ZZAB": (split_day, 4)})
    before = date(2026, 12, 14)
    assert float(csv_price(split.path, "valuation_close", "ZZAB", before)) == pytest.approx(
        4 * float(csv_price(split.path, "strategy_close", "ZZAB", before)), rel=1e-4)
    assert csv_price(split.path, "valuation_close", "ZZAB", split_day) == csv_price(
        split.path, "strategy_close", "ZZAB", split_day)


# --- contract parser ---------------------------------------------------------------


def contract_bytes(base, change=None):
    contract = json.loads((base.path / "valuation.json").read_bytes())
    if change:
        change(contract)
    return json.dumps(contract).encode()


def parse(data, base):
    return parse_valuation_contract(data, expected_sha256=sha256(data).hexdigest(), dataset_id=base.dataset_id)


def test_contract_parses_declarations(base):
    data = (base.path / "valuation.json").read_bytes()
    contract = parse_valuation_contract(data, expected_sha256=base.valuation_sha256, dataset_id=base.dataset_id)
    assert contract.instruments[OTHER_EUR].currency == "EUR"
    assert contract.instruments["ZZAA"].events.start <= END
    assert contract.instruments["ZZAA"].events.end == base.observed_at.date()
    assert contract.fx[("EUR", "USD")].ticker == FX


@pytest.mark.parametrize("change", [
    lambda c: c.update(extra=1),
    lambda c: c.update(format="aktien_oop.valuation.v2"),
    lambda c: c["instruments"].append(dict(c["instruments"][0])),
    lambda c: c["instruments"][0].update(currency="usd"),
    lambda c: c["instruments"][0].update(symbol="zzaa"),
    lambda c: c["instruments"][0]["events"].update(coverage="partial"),
    lambda c: c["instruments"][0]["events"].update(splits=[{"date": "2020-01-02", "ratio": "2"}]),
    lambda c: c["instruments"][0]["events"].update(splits=[{"date": END.isoformat(), "ratio": "1"}]),
    lambda c: c["instruments"][0]["events"].update(splits=[{"date": END.isoformat(), "ratio": 2}]),
    lambda c: c["fx"].append(dict(c["fx"][0])),
    lambda c: c["fx"][0].update(quote="EUR"),
], ids=["extra-key", "format", "dup-symbol", "currency", "symbol", "coverage", "split-outside",
        "ratio-one", "ratio-number", "dup-fx", "fx-same"])
def test_contract_rejects_invalid_structure(base, change):
    with pytest.raises(ContractError) as error:
        parse(contract_bytes(base, change), base)
    assert error.value.code == "VALUATION_CONTRACT_INVALID"


def test_contract_rejects_duplicate_keys_nan_and_pin(base):
    data = contract_bytes(base)
    for bad in (data.replace(b'"fx":', b'"fx": [], "fx":', 1), data.replace(b'"instruments":', b'"n": NaN, "instruments":', 1)):
        with pytest.raises(ContractError, match="VALUATION_CONTRACT_INVALID"):
            parse(bad, base)
    with pytest.raises(ContractError, match="HASH_MISMATCH"):
        parse_valuation_contract(data, expected_sha256="0" * 64, dataset_id=base.dataset_id)
    with pytest.raises(ContractError, match="PIN_INVALID"):
        parse_valuation_contract(data, expected_sha256="", dataset_id=base.dataset_id)
    with pytest.raises(ContractError, match="FOREIGN_DATASET"):
        parse_valuation_contract(data, expected_sha256=sha256(data).hexdigest(), dataset_id="sha256:" + "1" * 64)


# --- adapter -----------------------------------------------------------------------


def test_snapshot_returns_unadjusted_close_with_currency_session_and_source(base):
    snapshot = snap(port(base), ["ZZAA", OTHER_USD, OTHER_EUR], extra_currencies=["EUR"])
    quote = snapshot.quotes["ZZAA"]
    assert isinstance(quote, Quote) and quote.currency == "USD" and quote.session == END
    assert quote.calendar == "XNYS" and snapshot.quotes[OTHER_EUR].calendar == "XETR"
    assert quote.price == float(csv_price(base.path, "valuation_close", "ZZAA", END))
    assert snapshot.quotes[OTHER_EUR].currency == "EUR"
    assert snapshot.valuation_date == snapshot.last_complete_session == END and not snapshot.stale
    rate = snapshot.fx["EUR"]
    assert (rate.base, rate.quote, rate.as_of) == ("EUR", "USD", END)
    assert rate.rate == Decimal(csv_price(base.path, "fx_close", FX, END))
    assert rate.source == quote.source == snapshot.source == f"package {base.dataset_id}"


def test_last_complete_session_follows_daily_bar_availability():
    assert last_complete_session(datetime(2026, 12, 23, 4, 59, tzinfo=timezone.utc)) == date(2026, 12, 21)
    assert last_complete_session(datetime(2026, 12, 23, 5, 0, tzinfo=timezone.utc)) == END
    with pytest.raises(MarketDataUnavailable, match="INVALID_OBSERVATION_TIME"):
        last_complete_session(datetime(2026, 12, 23))


def test_no_fallback_to_adjusted_close(pkg):
    sha = rewrite_contract(pkg, lambda c: c["instruments"][0].update(role="strategy_close"))
    snapshot = snap(port(pkg, sha=sha))
    assert snapshot.quotes["ZZAA"] == Unavailable("PRICE_BASIS_NOT_PROVIDER_CLOSE", "strategy_close: adjusted_close")


@pytest.mark.parametrize("change, code", [
    (lambda i: i.update(role="valuation_close_missing"), "VALUATION_ROLE_MISSING"),
    (lambda i: i.update(ticker="ZZZZ"), "TICKER_NOT_IN_ROLE"),
    (lambda i: i.update(quantity_basis="lot"), "QUANTITY_BASIS_NOT_SHARE"),
])
def test_wrongly_declared_instrument_is_unavailable(pkg, change, code):
    sha = rewrite_contract(pkg, lambda c: change(c["instruments"][0]))
    assert snap(port(pkg, sha=sha)).quotes["ZZAA"].code == code


def test_undeclared_instrument_and_unknown_fx_pair(base):
    snapshot = snap(port(base), ["ZZQQ"], extra_currencies=["GBP", "USD"])
    assert snapshot.quotes["ZZQQ"].code == "NO_VALUATION_DECLARATION"
    assert snapshot.fx["GBP"].code == "NO_FX_SOURCE" and "USD" not in snapshot.fx


def test_missing_price_at_valuation_date(pkg):
    def blank(rows):
        rows[-1][rows[0].index("ZZAA")] = ""
    dataset_id, sha = rewrite_matrix(pkg, "valuation_close", blank)
    assert snap(port(pkg, sha=sha, dataset_id=dataset_id)).quotes["ZZAA"].code == "MISSING_PRICE"


def test_stale_package_is_never_valued_with_old_prices(base):
    later = lambda: datetime(2027, 1, 6, 12, tzinfo=timezone.utc)
    snapshot = snap(port(base, clock=later), ["ZZAA"], extra_currencies=["EUR"])
    assert snapshot.valuation_date == date(2027, 1, 5)
    assert snapshot.quotes["ZZAA"].code == "STALE_PRICE"
    assert snapshot.fx["EUR"].code == "STALE_PRICE"


def test_explicit_older_valuation_date_is_marked_stale(base):
    later = lambda: datetime(2027, 1, 6, 12, tzinfo=timezone.utc)
    snapshot = snap(port(base, clock=later), valuation_date=END)
    assert snapshot.stale and isinstance(snapshot.quotes["ZZAA"], Quote)
    for bad, code in ((date(2027, 1, 7), "VALUATION_DATE_NOT_COMPLETE"),
                      (date(2026, 12, 25), "VALUATION_DATE_NOT_SESSION"),
                      ("2026-12-22", "INVALID_VALUATION_DATE")):
        with pytest.raises(InvalidValuationRequest) as error:
            snap(port(base, clock=later), valuation_date=bad)
        assert error.value.code == code


def test_xetr_holiday_uses_last_xetr_session(tmp_path):
    eve = build_synthetic_package(tmp_path / "eve", end=date(2026, 12, 24), sessions=30)
    snapshot = snap(port(eve), [OTHER_EUR, "ZZAA"], extra_currencies=["EUR"])
    assert snapshot.valuation_date == date(2026, 12, 24)
    assert snapshot.quotes[OTHER_EUR].session == date(2026, 12, 23)
    assert snapshot.quotes["ZZAA"].session == date(2026, 12, 24)
    assert snapshot.fx["EUR"].as_of == date(2026, 12, 24)


def test_fx_rate_must_be_dated_v_and_unadjusted(tmp_path):
    eve = build_synthetic_package(tmp_path / "eve", end=date(2026, 12, 24), sessions=30)
    copy = type(eve)(copytree(eve.path, tmp_path / "copy"), eve.dataset_id, eve.valuation_sha256, eve.observed_at)
    # An FX series on the XETR calendar has no close on 24 Dec: never take the 23 Dec close.
    sha = rewrite_contract(copy, lambda c: c["fx"][0].update(role="valuation_close_xetr", ticker=OTHER_EUR))
    assert snap(port(copy, sha=sha), extra_currencies=["EUR"]).fx["EUR"] == Unavailable(
        "FX_DATE_MISMATCH", "2026-12-23")
    sha = rewrite_contract(copy, lambda c: c["fx"][0].update(role="strategy_close", ticker="ZZAA"))
    assert snap(port(copy, sha=sha), extra_currencies=["EUR"]).fx["EUR"].code == "PRICE_BASIS_NOT_PROVIDER_CLOSE"


def test_fx_decimal_rounds_provider_floats_to_ten_places():
    assert fx_decimal(1.0423611402511597) == Decimal("1.0423611403")
    assert fx_decimal(1.25) == Decimal("1.25")
    assert fx_decimal(1.00000000005) == Decimal("1.0000000000")  # half-even


@pytest.mark.parametrize("prepare, code", [
    (lambda pkg: ((pkg.path / "valuation.json").unlink(), pkg.valuation_sha256)[1], "VALUATION_CONTRACT_MISSING"),
    (lambda pkg: "0" * 64, "VALUATION_CONTRACT_HASH_MISMATCH"),
    (lambda pkg: rewrite_contract(pkg, lambda c: c.update(dataset_id="sha256:" + "1" * 64)),
     "VALUATION_CONTRACT_FOREIGN_DATASET"),
])
def test_contract_problems_make_every_instrument_and_rate_unavailable(pkg, prepare, code):
    sha = prepare(pkg)
    snapshot = snap(port(pkg, sha=sha), ["ZZAA", OTHER_EUR], extra_currencies=["EUR"])
    assert {q.code for q in snapshot.quotes.values()} == {code}
    assert snapshot.fx["EUR"].code == code


def test_unknown_event_coverage_is_carried_to_the_quote(pkg):
    sha = rewrite_contract(pkg, lambda c: c["instruments"][0].update(events={"coverage": "unknown"}))
    quote = snap(port(pkg, sha=sha)).quotes["ZZAA"]
    assert isinstance(quote, Quote) and quote.events is None


@pytest.mark.parametrize("dataset_id", ["sha256:" + "2" * 64, "not-an-id"])
def test_wrong_package_pin_is_a_provider_failure(base, dataset_id):
    with pytest.raises(MarketDataUnavailable) as error:
        snap(port(base, dataset_id=dataset_id))
    assert error.value.code in {"PACKAGE_DATASET_ID_MISMATCH", "PACKAGE_INVALID_DATASET_ID"}


def test_missing_package_is_a_provider_failure(base, tmp_path):
    adapter = PackageMarketData(tmp_path / "absent", dataset_id=base.dataset_id,
                                valuation_sha256=base.valuation_sha256, clock=base.clock)
    with pytest.raises(MarketDataUnavailable):
        snap(adapter)
