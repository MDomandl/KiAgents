"""Contract tests with artificial V1 packages only."""

from dataclasses import replace
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from aktien_oop import strategy_research as research
from aktien_oop.core_calc import CalcParams
from aktien_oop.historical_research import (
    AdjustmentReview, HistoricalDataset, HistoricalState, HISTORICAL_PRICE_BASIS, HISTORICAL_QUANTITY_BASIS,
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
    from shutil import copytree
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
