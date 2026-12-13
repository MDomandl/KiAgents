"""M2 stage A comparison on explicitly supplied, synthetic XNYS closes."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
import math

from .config import normalize_ticker
from .core_calc import trade_number, weight_turnover
from .market_data_validation import (
    DataQualityError, TRADING_VENUE, daily_bar_available_at, quality_issue, trading_calendar,
)
from .portfolio_accounting import (
    ModelClose, ModelCosts, PortfolioState, RebalancePlan, book_rebalance,
    validate_model_observation_time, value_at_close,
)


QUANTITY_BASIS = "model_unit"
PRICE_BASIS = "synthetic_close_usd_per_model_unit"
_COSTS = ModelCosts(0, 0, 0)
_PENDING_CLOSE = "RESEARCH_CLOSE_NOT_AVAILABLE"
_PENDING_EXECUTION = "RESEARCH_EXECUTION_NOT_AVAILABLE"


@dataclass(frozen=True)
class SyntheticClose:
    session: date
    available_at: datetime
    currency: str
    price_basis: str
    event_coverage: str  # "event_free" covers every fixture instrument for this session.
    prices: Mapping[str, float]  # Stable instrument ID -> close in USD per model unit.
    event_kind: str | None = None


@dataclass(frozen=True)
class SyntheticDataset:
    dataset_id: str
    instruments: Mapping[str, str]  # Stable instrument ID -> canonical model ticker.
    closes: Sequence[SyntheticClose]


def _fail(code, session, field, **details):
    raise DataQualityError([quality_issue(code, session, "strategy_research", field=field, **details)])


def _index_fixture(dataset, start, end):
    if not isinstance(dataset.dataset_id, str) or not dataset.dataset_id.strip():
        _fail("MISSING_DATASET_ID", start, "dataset_id")
    if type(end) is not date or end < start:
        _fail("INVALID_RESEARCH_WINDOW", start, "end")
    if not isinstance(dataset.instruments, Mapping) or not isinstance(dataset.closes, Sequence):
        _fail("INVALID_RESEARCH_DATASET", start, "dataset")

    calendar = trading_calendar(TRADING_VENUE, start, end, "strategy_research")
    sessions = tuple(day.date() for day in calendar.sessions_in_range(start.isoformat(), end.isoformat()))
    if not sessions or sessions[0] != start or sessions[-1] != end:
        _fail("INVALID_RESEARCH_WINDOW", start, "sessions")

    ids_by_ticker = {}
    for instrument_id, ticker in dataset.instruments.items():
        if (not isinstance(instrument_id, str) or not instrument_id.strip()
                or not isinstance(ticker, str) or not ticker or ticker == "CASH"
                or normalize_ticker(ticker) != ticker or ticker in ids_by_ticker):
            _fail("INVALID_RESEARCH_INSTRUMENT", start, "instruments", instrument_id=instrument_id)
        ids_by_ticker[ticker] = instrument_id

    by_session = {}
    expected = set(sessions)
    for row in dataset.closes:
        if not isinstance(row, SyntheticClose):
            _fail("INVALID_RESEARCH_CLOSE", start, "closes")
        day = row.session
        if type(day) is not date or day not in expected or day in by_session:
            _fail("UNEXPECTED_RESEARCH_SESSION", day, "session")
        if row.currency != "USD" or row.price_basis != PRICE_BASIS:
            _fail("INCONSISTENT_RESEARCH_PRICE_BASIS", day, "price_basis")
        if row.event_kind is not None or row.event_coverage == "event_present":
            _fail("UNSUPPORTED_RESEARCH_EVENT", day, "event_coverage", event_kind=row.event_kind)
        if row.event_coverage != "event_free":
            _fail("UNKNOWN_RESEARCH_EVENT_COVERAGE", day, "event_coverage")
        available_at = validate_model_observation_time(row.available_at, day)
        if available_at < daily_bar_available_at(day):
            _fail("RESEARCH_CLOSE_BEFORE_FINALITY", day, "available_at")
        if not isinstance(row.prices, Mapping) or row.prices.keys() - dataset.instruments.keys():
            _fail("INVALID_RESEARCH_PRICE_IDENTITIES", day, "prices")
        by_session[day] = row

    for day in sessions:
        if day not in by_session:
            _fail("MISSING_RESEARCH_SESSION", day, "session")
    return sessions, by_session, ids_by_ticker


def _index_plans(plans, start, end, ids_by_ticker):
    if not isinstance(plans, Sequence):
        _fail("INVALID_RESEARCH_PLANS", start, "plans")
    by_execution = {}
    for plan in plans:
        if not isinstance(plan, RebalancePlan):
            _fail("INVALID_RESEARCH_PLAN", start, "plans")
        signal, execution = plan.event_id
        if not start <= signal < execution <= end:
            _fail("RESEARCH_EVENT_OUTSIDE_WINDOW", execution, "execution_date")
        if execution in by_execution:
            _fail("DUPLICATE_RESEARCH_EVENT", execution, "execution_date")
        unknown = plan.target_weights.keys() - ids_by_ticker.keys() - {"CASH"}
        if unknown:
            _fail("UNKNOWN_RESEARCH_INSTRUMENT", signal, "target_weights", ticker=min(unknown))
        by_execution[execution] = plan
    return dict(sorted(by_execution.items()))


def _model_close(row, ids_by_ticker, required):
    prices = {}
    for ticker in sorted(required):
        instrument_id = ids_by_ticker[ticker]
        price = row.prices.get(instrument_id)
        if price is None:
            _fail("MISSING_RESEARCH_PRICE", row.session, "prices", ticker=ticker, instrument_id=instrument_id)
        try:
            price = trade_number(price, row.session, "prices")
        except DataQualityError:
            _fail("INVALID_RESEARCH_PRICE", row.session, "prices", ticker=ticker, instrument_id=instrument_id)
        if price == 0:
            _fail("INVALID_RESEARCH_PRICE", row.session, "prices", ticker=ticker, instrument_id=instrument_id)
        prices[ticker] = price
    return ModelClose(row.session, row.currency, prices)


def _fixed_mark(nav, weights, previous, close):
    # M1 mark_through uses the last target on every close-to-close return.
    # Cash yield and trade costs are zero throughout stage A.
    try:
        daily_return = math.fsum(
            weight * (close.prices[ticker] / previous.prices[ticker] - 1.0)
            for ticker, weight in weights.items() if ticker != "CASH" and weight > 0
        )
        nav *= 1.0 + daily_return
    except OverflowError:
        nav = math.inf
    if not math.isfinite(nav) or nav <= 0:
        _fail("INVALID_FIXED_WEIGHT_NAV", close.session, "nav")
    return nav


def _daily_model(day, nav, previous_nav, weights):
    daily_return = None if previous_nav is None else nav / previous_nav - 1.0
    if daily_return is not None and not math.isfinite(daily_return):
        _fail("NONFINITE_RESEARCH_RETURN", day, "return")
    return {"nav": nav, "return": daily_return, "weights": dict(weights)}


def _compare(sessions, by_session, ids_by_ticker, by_execution, state, observed_at):
    daily = []
    previous_close = None
    fixed_nav = drift_nav = None
    fixed_weights = {}
    for day in sessions:
        row = by_session[day]
        plan = by_execution.get(day)
        if observed_at < row.available_at:
            code = _PENDING_EXECUTION if plan is not None else _PENDING_CLOSE
            _fail(code, day, "available_at", available_at=row.available_at.isoformat())
        target = plan.target_weights if plan is not None else {}
        stock_targets = {ticker for ticker, weight in target.items() if ticker != "CASH" and weight > 0}
        required = state.quantities.keys() | stock_targets
        close = _model_close(row, ids_by_ticker, required)
        previous_fixed_nav, previous_drift_nav = fixed_nav, drift_nav
        if previous_close is not None:
            fixed_nav = _fixed_mark(fixed_nav, fixed_weights, previous_close, close)

        booking_details = None
        if plan is not None:
            booking = book_rebalance(state, plan, close, observed_at, _COSTS)
            if booking is None:
                _fail(_PENDING_EXECUTION, day, "available_at")
            drift = booking.after
            state = booking.state
            prior_weights = fixed_weights
            if plan.action == "SELL":
                fixed_weights = {"CASH": 1.0}
            elif plan.action == "PROCEED":
                fixed_weights = target
            booking_details = dict(
                signal_as_of=plan.signal_day.isoformat(),
                fixed_pretrade_weights=dict(prior_weights),
                drift_pretrade_weights=dict(booking.before.weights),
                fixed_turnover=weight_turnover(prior_weights, fixed_weights),
                drift_turnover=booking.turnover,
                fees=booking.fees,
                slippage=booking.slippage,
            )
        else:
            drift = value_at_close(state, close, observed_at, _COSTS)
            if previous_close is None:
                fixed_nav, fixed_weights = drift.nav, drift.weights
        drift_nav = drift.nav

        daily.append(dict(
            session=day.isoformat(),
            fixed_weight=_daily_model(day, fixed_nav, previous_fixed_nav, fixed_weights),
            weight_drift=_daily_model(day, drift_nav, previous_drift_nav, drift.weights),
            model_quantities=dict(state.quantities),
            model_cash=drift.cash,
            booking=booking_details,
        ))
        previous_close = close
    return daily


def compare_stage_a(dataset: SyntheticDataset, start: PortfolioState, *, end: date,
                    quantity_basis: str, plans: Sequence[RebalancePlan], observed_at: datetime) -> dict:
    """Replay two models from one snapshot. Pending and blocked results have no NAV series."""
    result = dict(
        kind="strategy_research", binding_eligible=False, stage="A", contract_version="M2.14/A/1",
        model_versions={"fixed_weight": "M1-fixed-weight/1", "weight_drift": "M1.80/1"},
        dataset_id=dataset.dataset_id, calendar=TRADING_VENUE, price_basis=PRICE_BASIS,
        quantity_basis=quantity_basis, instruments=None, end=str(end),
        observed_at=str(observed_at),
        start_state=dict(session=start.as_of.isoformat(), currency=start.currency,
                         cash=start.cash, quantities=dict(start.quantities)),
        costs=dict(fee_bps=_COSTS.fee_bps, slippage_bps=_COSTS.slippage_bps,
                   cash_yield_annual=_COSTS.cash_yield_annual),
        events=[], daily=None, status="blocked", diagnostics=[],
    )
    try:
        validate_model_observation_time(observed_at, start.as_of)
        if start.currency != "USD" or quantity_basis != QUANTITY_BASIS:
            _fail("INCONSISTENT_RESEARCH_START_BASIS", start.as_of, "quantity_basis")
        sessions, by_session, ids_by_ticker = _index_fixture(dataset, start.as_of, end)
        result["instruments"] = dict(dataset.instruments)
        unknown = start.quantities.keys() - ids_by_ticker.keys()
        if unknown:
            _fail("UNKNOWN_RESEARCH_INSTRUMENT", start.as_of, "quantities", ticker=min(unknown))
        by_execution = _index_plans(plans, start.as_of, end, ids_by_ticker)
        result["events"] = [dict(
            signal_as_of=plan.signal_day.isoformat(), decision_time=plan.timing.decision_time.isoformat(),
            execution_date=day.isoformat(), execution_time=plan.timing.execution_time.isoformat(),
            execution_available_at=by_session[day].available_at.isoformat(),
            action=plan.action, target_weights=dict(plan.target_weights),
        ) for day, plan in by_execution.items()]

        result["daily"] = _compare(sessions, by_session, ids_by_ticker, by_execution, start, observed_at)
    except DataQualityError as error:
        result["diagnostics"] = error.diagnostics
        if error.diagnostics[0]["code"] in (_PENDING_CLOSE, _PENDING_EXECUTION):
            result["status"] = "pending"
    else:
        result["status"] = "qualified"
    return result
