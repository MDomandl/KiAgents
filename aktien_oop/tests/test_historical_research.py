"""Contract tests with artificial V1 packages only."""

from dataclasses import replace
from datetime import date, timedelta
import gzip
import json
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from aktien_oop import strategy_research as research
from aktien_oop.core_calc import CalcParams
from aktien_oop.historical_research import (
    AdjustmentReview, HistoricalDataset, HistoricalState, HistoryStartReview, HISTORICAL_PRICE_BASIS,
    HISTORICAL_QUANTITY_BASIS,
)
from aktien_oop.market_data_validation import DataQualityError, daily_bar_available_at
from aktien_oop.portfolio_accounting import PortfolioState, RebalancePlan
from aktien_oop.price_datastore import compute_dataset_id
from aktien_oop.tests.test_sharadar_pilot import fixture_archives
from aktien_oop.tools import sharadar_pilot as pilot


FIRST = date.fromisoformat(pilot.START)
START = date(2020, 10, 29)
END = date.fromisoformat(pilot.END)
OTHER = "sha256:" + "0" * 64
PARAMS = CalcParams("", "365d", True, 63, 10, top_k=2, buffer_k=2)
SECTORS = dict.fromkeys(pilot.SYMBOLS, "test")


@pytest.fixture(scope="module")
def dataset():
    with TemporaryDirectory(dir=Path.cwd()) as temp, pytest.MonkeyPatch.context() as patch:
        root = Path(temp)
        fixture_archives(root, patch)
        path = root / "pilot"
        key, _, _ = pilot.build(root, path)
        review = AdjustmentReview(key, FIRST, END, "fixture audit", "USD", "complete",
                                  ("split", "dividend"), "included_in_adjusted_close_only")
        yield HistoricalDataset(path, key, review)


def snapshot(dataset):
    return HistoricalState(dataset.dataset_id, PortfolioState(START, "USD", 4000, {"AAPL": 2}))


def compare(dataset, state=None, **changes):
    options = dict(end=END, plans=(), quantity_basis=HISTORICAL_QUANTITY_BASIS, observed_at=daily_bar_available_at(END))
    return research.compare_stage_a(dataset, state or snapshot(dataset), **(options | changes))


def replay(dataset, **changes):
    options = dict(history_start=FIRST, end=END, quantity_basis=HISTORICAL_QUANTITY_BASIS,
                   observed_at=daily_bar_available_at(END), params=PARAMS, sectors=SECTORS,
                   profile=research.ResearchProfile("fixture", True, "HOLD", 200))
    return research.run_stage_b(dataset, snapshot(dataset), **(options | changes))


def blocked(result, code):
    assert result["status"] == "blocked" and result["daily"] is None
    assert result["diagnostics"][0]["code"] == code
    assert result["purpose"] == "strategy_research" and result["binding_eligible"] is False


def test_adjusted_marks_no_extra_cash_or_units(dataset):
    result = compare(dataset)
    assert result["status"] == "qualified", result["diagnostics"]
    assert result["price_basis"] == HISTORICAL_PRICE_BASIS
    assert result["purpose"] == "strategy_research" and result["binding_eligible"] is False
    assert result["start_state"]["dataset_id"] == dataset.dataset_id
    assert result["point_in_time_verified"] is result["sector_history_verified"] is False
    assert result["price_history_provenance"] == "provider_point_in_time_unverified"
    assert result["universe_provenance"] == "universe_point_in_time_unverified"
    assert result["source"].startswith("Sharadar")
    assert len(result["daily"]) == 3
    for i, day in enumerate(result["daily"], 566):
        assert day["dataset_id"] == dataset.dataset_id
        assert day["model_cash"] == 4000 and day["model_quantities"] == {"AAPL": 2}
        for method in ("weight_drift", "fixed_weight"):
            assert day[method]["nav"] == pytest.approx(4000 + 2 * (500000 + 100*i), abs=0.1)
    json.dumps(result, allow_nan=False)


def test_stage_a_pinned_booking(dataset):
    result = compare(dataset, plans=[RebalancePlan(START, "PROCEED", {"AAPL": 1})])
    assert result["status"] == "qualified", result["diagnostics"]
    row = result["daily"][1]
    assert row["model_cash"] == pytest.approx(0)
    assert row["model_quantities"]["AAPL"] == pytest.approx(2 + 4000 / 556700)
    assert row["dataset_id"] == dataset.dataset_id


def test_stage_b_pinned_booking(dataset):
    result = replay(dataset)
    assert result["status"] == "qualified", result["diagnostics"]
    event, = result["events"]
    assert event["action"] == "PROCEED" and event["execution_status"] == "booked"
    assert event["target_weights"].keys() <= set(pilot.SYMBOLS) | {"CASH"}
    state = result["daily"][-1]["booking"]["state"]
    assert state == result["final_state"]
    assert state["dataset_id"] == dataset.dataset_id and state["binding_eligible"] is False
    assert state["quantity_basis"] == HISTORICAL_QUANTITY_BASIS
    assert result["effective_parameters"]["adjusted"] is True


def test_foreign_state_cannot_bypass_m180_validation(dataset):
    foreign = SimpleNamespace(as_of=START, currency="USD", cash=-1, quantities={"AAPL": 2})
    with pytest.raises(DataQualityError, match="INVALID_RESEARCH_MODEL_STATE"):
        HistoricalState(dataset.dataset_id, foreign)


def test_state_and_pin(dataset):
    state = snapshot(dataset)
    for wrong in (state.model, replace(state, dataset_id=OTHER)):
        blocked(compare(dataset, wrong), "RESEARCH_STATE_DATASET_MISMATCH")
    for wrong in (replace(state, price_basis="provider_close"), replace(state, quantity_basis="shares")):
        blocked(compare(dataset, wrong), "INCONSISTENT_RESEARCH_START_BASIS")
    blocked(compare(dataset, quantity_basis=research.QUANTITY_BASIS), "INCONSISTENT_RESEARCH_START_BASIS")
    wrong = replace(dataset, dataset_id=OTHER, review=replace(dataset.review, dataset_id=OTHER))
    blocked(compare(wrong), "PACKAGE_DATASET_ID_MISMATCH")
    synthetic = research.SyntheticDataset(dataset.dataset_id, {}, ())
    result = research.compare_stage_a(synthetic, state, end=END, plans=(), quantity_basis=research.QUANTITY_BASIS,
                                      observed_at=daily_bar_available_at(END))
    assert result["diagnostics"][0]["code"] == "RESEARCH_STATE_DATASET_MISMATCH"


@pytest.mark.parametrize("changes", [
    {"coverage": "unknown"}, {"evidence": " "}, {"start": START}, {"end": START}, {"dataset_id": OTHER},
])
def test_review_must_include_warmup_and_match_pin(dataset, changes):
    blocked(replay(replace(dataset, review=replace(dataset.review, **changes))), "UNKNOWN_RESEARCH_EVENT_COVERAGE")


@pytest.mark.parametrize("changes", [
    {"treatment": "credit_dividends"}, {"treatment": "scale_units"}, {"event_kinds": ("dividend", "spinoff")},
    {"event_kinds": ("unknown",)},
])
def test_unsupported_actions(dataset, changes):
    blocked(compare(replace(dataset, review=replace(dataset.review, **changes))), "UNSUPPORTED_RESEARCH_EVENT")


def test_gates(dataset):
    blocked(compare(replace(dataset, review=None)), "UNKNOWN_RESEARCH_EVENT_COVERAGE")
    blocked(compare(replace(dataset, binding_eligible=True)), "RESEARCH_ONLY")
    blocked(compare(replace(dataset, purpose="qualified_model_nav")), "RESEARCH_ONLY")
    blocked(compare(replace(dataset, review=replace(dataset.review, currency="EUR"))),
            "INCONSISTENT_RESEARCH_PRICE_BASIS")
    blocked(replay(dataset, sectors={}), "RESEARCH_SECTOR_MISMATCH")
    blocked(replay(dataset, params=replace(PARAMS, adjusted=False)), "INCONSISTENT_RESEARCH_PRICE_BASIS")
    blocked(compare(dataset, observed_at=daily_bar_available_at(END) - timedelta(microseconds=1)),
            "PACKAGE_CLOSE_NOT_YET_AVAILABLE")
    early = PortfolioState(FIRST, "USD", 100, {})
    blocked(compare(dataset, HistoricalState(dataset.dataset_id, early)), "RESEARCH_FUTURE_UNIVERSE")
    for ticker in ("SPY", "^GSPC"):
        blocked(compare(dataset, plans=[RebalancePlan(START, "PROCEED", {ticker: 1})]),
                "UNKNOWN_RESEARCH_INSTRUMENT")


@pytest.mark.parametrize("role", ["strategy_close", "benchmark_close", "regime_close"])
def test_wrong_role_basis_even_with_valid_pin(dataset, role, tmp_path):
    path = copytree(dataset.package_dir, tmp_path / "copy")
    manifest = path / "manifest.json"
    values = json.loads(manifest.read_bytes())
    values["series"][role]["price_basis"] = "adjusted_close" if role == "regime_close" else "provider_close"
    key = values["dataset_id"] = compute_dataset_id(values)
    manifest.write_bytes(pilot.json_bytes(values))
    wrong = HistoricalDataset(path, key, replace(dataset.review, dataset_id=key))
    blocked(compare(wrong), "PACKAGE_PRICE_BASIS_MISMATCH")


def test_noncanonical_names_cannot_collapse_into_one_model_holding(dataset, tmp_path, monkeypatch):
    symbols = ("AAPL", "BRK.B", "BRK-B")
    monkeypatch.setattr(pilot, "SYMBOLS", symbols)
    monkeypatch.setitem(pilot.ROLES, "strategy_close", ("stocks", symbols, "closeadj", "adjusted_close"))
    fixture_archives(tmp_path, monkeypatch)
    path = tmp_path / "ambiguous"
    key, _, _ = pilot.build(tmp_path, path)
    ambiguous = HistoricalDataset(path, key, replace(dataset.review, dataset_id=key))
    blocked(compare(ambiguous), "INVALID_RESEARCH_INSTRUMENT")


def late_package(dataset, root, ticker="AAPL", count=260, gap=None, role="strategy_close"):
    """Keep count observations through signal, plus execution. Re-pin every file change."""
    path = copytree(dataset.package_dir, root / "late")
    file = path / f"prices-{role}.csv.gz"
    header, *rows = [line.split(",") for line in gzip.decompress(file.read_bytes()).decode().splitlines()]
    col = header.index(ticker)
    first = len(rows) - 1 - count
    for row in rows[:first]:
        row[col] = ""
    if gap is not None:
        rows[gap][col] = ""
    file.write_bytes(gzip.compress(pilot.csv_bytes([header, *rows]), mtime=0))
    manifest = path / "manifest.json"
    values = json.loads(manifest.read_bytes())
    values["sha256"][file.name] = pilot.digest(file.read_bytes())
    key = values["dataset_id"] = compute_dataset_id(values)
    manifest.write_bytes(pilot.json_bytes(values))
    starts = HistoryStartReview(key, "fixture firstpricedate", {ticker: date.fromisoformat(rows[first][0])})
    return HistoricalDataset(path, key, replace(dataset.review, dataset_id=key), history_starts=starts)


@pytest.mark.parametrize("count", [259, 260])
def test_history_boundary(dataset, tmp_path, count):
    late = late_package(dataset, tmp_path, "MSFT", count)
    package = pilot.load_price_package(late.package_dir, expected_dataset_id=late.dataset_id)
    with pytest.raises(DataQualityError, match="PACKAGE_MISSING_PRICE"):
        package.read_prices(role="strategy_close", price_basis="adjusted_close", tickers=("MSFT",),
                            start=FIRST, end=END, observed_at=daily_bar_available_at(END))
    blocked(replay(replace(late, history_starts=None)), "PACKAGE_MISSING_PRICE")
    result = replay(late, params=replace(PARAMS, period="800d", min_history_days=260))
    assert result["status"] == "qualified", result["diagnostics"]
    assert set(result["instruments"]) == set(pilot.SYMBOLS) | {"^GSPC"}
    assert result["history_starts"]["dataset_id"] == late.dataset_id
    event, = result["events"]
    exclusions = [d for d in event["signal_diagnostics"] if d["severity"] == "exclusion"]
    assert [(d["ticker"], d["required_rows"]) for d in exclusions] == ([("MSFT", 260)] if count < 260 else [])
    if count < 260:
        assert "MSFT" not in event["target_weights"]
    json.dumps(result, allow_nan=False)


def test_history_evidence_and_d6(dataset, tmp_path):
    late = late_package(dataset, tmp_path)
    first = late.history_starts.first_prices["AAPL"]
    for change in (dict(dataset_id=OTHER), dict(evidence=" "), dict(first_prices={"SPY": first}),
                   dict(first_prices={"AAPL": first + timedelta(days=1)}),
                   dict(first_prices={"AAPL": first - timedelta(days=1)})):
        blocked(replay(replace(late, history_starts=replace(late.history_starts, **change))),
                "INVALID_RESEARCH_HISTORY_START")
    blocked(replay(late, observed_at=daily_bar_available_at(END) - timedelta(seconds=1)),
            "PACKAGE_CLOSE_NOT_YET_AVAILABLE")
    blocked(replay(replace(late, review=None)), "UNKNOWN_RESEARCH_EVENT_COVERAGE")


def test_held_short_history_blocks_even_with_current_price(dataset, tmp_path):
    late = late_package(dataset, tmp_path, count=259)
    assert compare(late)["status"] == "qualified"
    result = replay(late, params=replace(PARAMS, period="800d", min_history_days=260))
    blocked(result, "NONFINITE_PRICE")
    issue = result["diagnostics"][0]
    assert (issue["severity"], issue["ticker"], issue["required_rows"]) == ("blocking", "AAPL", 260)
    assert result["final_state"] is None


def test_first_price_evidence_is_frozen(dataset):
    supplied = {"AAPL": START}
    review = HistoryStartReview(dataset.dataset_id, "fixture", supplied)
    supplied.clear()
    assert review.first_prices == {"AAPL": START}
    with pytest.raises(TypeError):
        review.first_prices["AAPL"] = END


@pytest.mark.parametrize("gap", [-150, -2, -1])
def test_review_does_not_cover_later_gaps(dataset, tmp_path, gap):
    blocked(replay(late_package(dataset, tmp_path, gap=gap)), "PACKAGE_MISSING_PRICE")


def test_held_or_execution_cannot_use_prefix(dataset, tmp_path):
    late = late_package(dataset, tmp_path, count=0)
    blocked(compare(late), "MISSING_RESEARCH_PRICE")
    cash = HistoricalState(late.dataset_id, PortfolioState(START, "USD", 4000, {}))
    blocked(compare(late, cash, plans=[RebalancePlan(START, "PROCEED", {"AAPL": 1})]),
            "MISSING_RESEARCH_PRICE")


@pytest.mark.parametrize("role,ticker", [("benchmark_close", "SPY"), ("regime_close", "^GSPC")])
def test_reference_prefix_stays_strict(dataset, tmp_path, role, ticker):
    late = late_package(dataset, tmp_path, ticker, role=role)
    blocked(replay(replace(late, history_starts=None)), "PACKAGE_MISSING_PRICE")


@pytest.fixture
def reviewed(dataset, monkeypatch, tmp_path):
    from aktien_oop import historical_research as history

    dataset = late_package(dataset, tmp_path, count=300)
    roles = history.EventRoles(date(2020, 10, 30), 1, 1, 1, 1, 3, ("MSFT",))
    review = replace(dataset.review, roles=roles)
    monkeypatch.setattr(history, "SP500_PILOT_ID", dataset.dataset_id)
    monkeypatch.setattr(history, "SP500_REVIEW", review)
    return replace(dataset, review=review, history_starts=replace(dataset.history_starts, evidence=review.evidence))


def role_replay(dataset, holdings=None, day=date(2020, 10, 30), cash=10000, **changes):
    state = HistoricalState(dataset.dataset_id, PortfolioState(day, "USD", cash, holdings or {}))
    options = dict(history_start=FIRST, end=END, quantity_basis=HISTORICAL_QUANTITY_BASIS,
                   observed_at=daily_bar_available_at(END), params=PARAMS, sectors=SECTORS,
                   profile=research.ResearchProfile("fixture", True, "HOLD", 200))
    return research.run_stage_b(dataset, state, **(options | changes))


def test_parent_never_reaches_selection(reviewed, monkeypatch):
    calculate = research.calculate_portfolio
    inputs = []

    def observe(universe, *args, **kwargs):
        inputs.append(set(universe))
        return calculate(universe, *args, **kwargs)

    monkeypatch.setattr(research, "calculate_portfolio", observe)
    result = role_replay(reviewed)
    assert result["status"] == "qualified", result["diagnostics"]
    assert inputs and all(names == set(SECTORS) - {"MSFT"} for names in inputs)
    assert result["original_universe_size"] == len(SECTORS)
    assert result["adjustment_review"]["roles"]["excluded_spinoff_parents"] == ("MSFT",)
    event, = result["events"]
    assert event["signal_as_of"] == "2020-10-30" and event["execution_date"] == "2020-11-02"
    assert "MSFT" not in event["target_weights"]
    json.dumps(result, allow_nan=False)


def test_held_parent_and_injected_target_block(reviewed, monkeypatch):
    blocked(role_replay(reviewed, {"MSFT": 2}), "UNRESOLVED_HELD_RESEARCH_EVENT")
    monkeypatch.setattr(research, "calculate_portfolio", lambda *_a, **_kw: ({"MSFT": 1}, None))
    blocked(role_replay(reviewed), "INVALID_RESEARCH_TARGET")


def test_friction_control_rejects_parent_in_second_call(reviewed, monkeypatch):
    calculate = research.calculate_portfolio
    calls = []

    def inject(universe, params, *args, **kwargs):
        calls.append(params.friction_eps)
        if len(calls) == 2:
            return {"MSFT": 1}, None
        return calculate(universe, params, *args, **kwargs)

    monkeypatch.setattr(research, "calculate_portfolio", inject)
    blocked(role_replay(reviewed, params=replace(PARAMS, friction_eps=0.1)), "INVALID_RESEARCH_TARGET")
    assert calls == [0.1, 0.0]


def test_pilot_cash_and_history_source(reviewed):
    blocked(role_replay(reviewed, {"AAPL": 1}), "INVALID_RESEARCH_PILOT_CASH_START")
    blocked(role_replay(reviewed, cash=9999), "INVALID_RESEARCH_PILOT_CASH_START")
    for starts in (None, replace(reviewed.history_starts, evidence="unrelated")):
        blocked(role_replay(replace(reviewed, history_starts=starts)), "INVALID_RESEARCH_HISTORY_START")


def test_role_evidence_is_mandatory_and_exact(reviewed):
    review = reviewed.review
    for change in (dict(roles=None), dict(evidence="other"), dict(start=FIRST - timedelta(days=1)),
                   dict(end=END + timedelta(days=1)), dict(roles=replace(review.roles, acquirer_only=2)),
                   dict(roles=replace(review.roles, excluded_spinoff_parents=())),
                   dict(roles=replace(review.roles, signal=END))):
        blocked(role_replay(replace(reviewed, review=replace(review, **change))), "INVALID_RESEARCH_EVENT_ROLES")
    blocked(role_replay(reviewed, day=START), "INVALID_RESEARCH_EVENT_ROLES")
    blocked(role_replay(reviewed, history_start=START), "INVALID_RESEARCH_EVENT_ROLES")
    blocked(role_replay(replace(reviewed, review=replace(review, dataset_id=OTHER))), "UNKNOWN_RESEARCH_EVENT_COVERAGE")
    blocked(role_replay(replace(reviewed, review=replace(review, event_kinds=("unknown",)))), "UNSUPPORTED_RESEARCH_EVENT")
    blocked(compare(reviewed), "INVALID_RESEARCH_EVENT_ROLES")
