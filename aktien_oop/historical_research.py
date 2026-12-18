"""Pinned V1 inputs for exploratory USD model accounting, never actual executions."""

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Mapping

from .config import normalize_ticker
from .market_data_validation import DataQualityError, TRADING_VENUE, daily_bar_available_at, quality_issue
from .portfolio_accounting import PortfolioState
from .price_datastore import RESEARCH_PURPOSE, STRATEGY_ROLE, load_price_package


HISTORICAL_PRICE_BASIS = "historical_adjusted_close_usd_per_model_unit"
HISTORICAL_QUANTITY_BASIS = "dataset_model_unit"


@dataclass(frozen=True)
class AdjustmentReview:
    """External assessment of ALL strategy names and SPY, including warmup."""

    dataset_id: str
    start: date
    end: date
    evidence: str
    currency: str
    coverage: str
    event_kinds: tuple[str, ...]
    treatment: str


@dataclass(frozen=True)
class HistoricalDataset:
    package_dir: Path
    dataset_id: str
    review: AdjustmentReview | None
    purpose: str = RESEARCH_PURPOSE
    binding_eligible: bool = False


@dataclass(frozen=True)
class HistoricalState:
    dataset_id: str
    model: PortfolioState
    price_basis: str = HISTORICAL_PRICE_BASIS
    quantity_basis: str = HISTORICAL_QUANTITY_BASIS

    def __post_init__(self):
        if type(self.model) is not PortfolioState:
            raise DataQualityError([quality_issue("INVALID_RESEARCH_MODEL_STATE", None, "strategy_research",
                                                  field="start_state")])


@dataclass(frozen=True)
class _HistoricalClose:
    session: date
    available_at: datetime
    prices: Mapping[str, float]
    currency: str = "USD"


def prepare_history(dataset, state, first, end, observed_at, sectors):
    """Load afresh by pin. V1 contains neither a currency field nor a corporate action ledger."""
    def fail(code, field):
        raise DataQualityError([quality_issue(code, first, "strategy_research", field=field)])

    if dataset.purpose != RESEARCH_PURPOSE or dataset.binding_eligible is not False:
        fail("RESEARCH_ONLY", "purpose/binding_eligible")
    if not isinstance(state, HistoricalState) or state.dataset_id != dataset.dataset_id:
        fail("RESEARCH_STATE_DATASET_MISMATCH", "start_state")
    if state.price_basis != HISTORICAL_PRICE_BASIS or state.quantity_basis != HISTORICAL_QUANTITY_BASIS:
        fail("INCONSISTENT_RESEARCH_START_BASIS", "start_state")
    review = dataset.review
    if (not isinstance(review, AdjustmentReview) or review.dataset_id != dataset.dataset_id
            or type(review.start) is not date or type(review.end) is not date
            or review.start > first or review.end < end or review.coverage != "complete"
            or not isinstance(review.evidence, str) or not review.evidence.strip()
            or type(review.event_kinds) is not tuple):
        fail("UNKNOWN_RESEARCH_EVENT_COVERAGE", "review")
    if review.currency != "USD":
        fail("INCONSISTENT_RESEARCH_PRICE_BASIS", "currency")
    if (review.treatment != "included_in_adjusted_close_only"
            or any(kind not in ("dividend", "split") for kind in review.event_kinds)):
        fail("UNSUPPORTED_RESEARCH_EVENT", "review")
    package = load_price_package(dataset.package_dir, expected_dataset_id=dataset.dataset_id)
    if package.universe_as_of > state.model.as_of:
        fail("RESEARCH_FUTURE_UNIVERSE", "universe_as_of")
    if sectors is not None and (not isinstance(sectors, Mapping) or dict(sectors) != package.sectors):
        fail("RESEARCH_SECTOR_MISMATCH", "sectors")
    if any(name in {"SPY", "^GSPC", "CASH"} or name != normalize_ticker(name) for name in package.universe):
        fail("INVALID_RESEARCH_INSTRUMENT", "universe")

    def read(role, basis, tickers):
        window = package.read_prices(role=role, price_basis=basis, tickers=tickers,
                                     start=first, end=end, observed_at=observed_at)
        if window.calendar != TRADING_VENUE:
            fail("INVALID_RESEARCH_CALENDAR", role)
        return window.prices

    prices = read(STRATEGY_ROLE, "adjusted_close", package.universe)
    prices["^GSPC"] = read("regime_close", "provider_close", ("^GSPC",))["^GSPC"]
    read("benchmark_close", "adjusted_close", ("SPY",))
    sessions = tuple(prices.index.date)
    if not sessions or sessions[0] != first or sessions[-1] != end:
        fail("INVALID_RESEARCH_WINDOW", "sessions")
    rows = {day: _HistoricalClose(day, daily_bar_available_at(day), values)
            for day, values in zip(sessions, prices.to_dict("records"), strict=True)}
    return package, sessions, rows, {name: name for name in prices.columns}
