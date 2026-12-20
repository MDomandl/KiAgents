"""M2 strategy research on synthetic or pinned historical XNYS closes."""

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
import math
from types import SimpleNamespace

import pandas as pd

from .config import normalize_ticker
from .core_calc import (
    BALANCED_V2, BalancedV2Params, balanced_v2_params,
    CalcParams, _period_to_days, calculate_portfolio, require_confirmed_regime, trade_number, weight_turnover,
)
from .data_client import decide_regime, regime_above_sma
from .historical_research import (
    HISTORICAL_PRICE_BASIS, HISTORICAL_QUANTITY_BASIS, HistoricalDataset, HistoricalState, _HistoricalClose,
    SEQUENCE_DATES, SEQUENCE_ID, YEAR_DATES, YEAR_ID, SPIN_HASH, prepare_history,
    STUDY_CONTRACT, study_pin, study_window,
)
from .market_data_validation import (
    DataQualityError, TRADING_VENUE, daily_bar_available_at, quality_issue, trading_calendar,
)
from .portfolio_accounting import (
    ModelClose, ModelCosts, PortfolioState, RebalancePlan, book_rebalance,
    validate_model_observation_time, value_at_close,
)
from .rebalance import rebalance_time, scheduled_signal_days


QUANTITY_BASIS = "model_unit"
PRICE_BASIS = "synthetic_close_usd_per_model_unit"
_COSTS = ModelCosts(0, 0, 0)
_PENDING_CLOSE = "RESEARCH_CLOSE_NOT_AVAILABLE"
_PENDING_EXECUTION = "RESEARCH_EXECUTION_NOT_AVAILABLE"
_REGIME_TICKER = "^GSPC"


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


@dataclass(frozen=True)
class ResearchProfile:
    """Effective profile identity and D1 settings supplied with a research run."""

    name: str
    require_above_sma: bool
    regime_below_action: str
    regime_sma_days: int


BALANCED_V2_PROFILE = ResearchProfile(BALANCED_V2, True, "HOLD", 200)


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
    return sessions, {day: by_session[day] for day in sessions}, ids_by_ticker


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


def _require_available(row, observed_at, *, execution):
    if observed_at < row.available_at:
        code = _PENDING_EXECUTION if execution else _PENDING_CLOSE
        _fail(code, row.session, "available_at", available_at=row.available_at.isoformat())


def _compare(sessions, by_session, ids_by_ticker, by_execution, state, observed_at):
    daily = []
    previous_close = None
    fixed_nav = drift_nav = None
    fixed_weights = {}
    for day in sessions:
        row = by_session[day]
        plan = by_execution.get(day)
        _require_available(row, observed_at, execution=plan is not None)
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


def _state_evidence(state):
    return dict(session=state.as_of.isoformat(), currency=state.currency, cash=state.cash,
                quantities=dict(state.quantities))


def _result(dataset, start, end, quantity_basis, observed_at, stage, model_versions, costs):
    model = start.model if isinstance(start, HistoricalState) else start
    result = dict(
        kind="strategy_research", binding_eligible=False, stage=stage, contract_version=f"M2.14/{stage}/1",
        model_versions=model_versions,
        dataset_id=dataset.dataset_id, calendar=TRADING_VENUE, price_basis=PRICE_BASIS,
        quantity_basis=quantity_basis, instruments=None, end=str(end),
        observed_at=str(observed_at),
        start_state=_state_evidence(model), costs=asdict(costs) if costs is not None else None,
        events=[], daily=None, status="blocked", diagnostics=[],
    )
    if isinstance(dataset, HistoricalDataset):
        result.update(purpose="strategy_research", contract_version=f"M2.18e/{stage}/1",
                      price_basis=HISTORICAL_PRICE_BASIS, point_in_time_verified=False,
                      execution_basis="hypothetical_model_only")
    if isinstance(start, HistoricalState):
        result["start_state"].update(dataset_id=start.dataset_id, price_basis=start.price_basis,
                                     quantity_basis=start.quantity_basis)
    return result


def _bind_history(result):
    if result["price_basis"] == HISTORICAL_PRICE_BASIS:
        identity = {key: result[key] for key in ("dataset_id", "quantity_basis", "price_basis",
                                                 "purpose", "binding_eligible")}
        for day in result["daily"]:
            day.update(identity)
            if day["booking"] and "state" in day["booking"]:
                day["booking"]["state"].update(identity)
        if result.get("final_state"):
            result["final_state"].update(identity)


def _prepare_fixture(result, dataset, snapshot, history_start, end, quantity_basis, observed_at, sectors=None):
    start = snapshot.model if isinstance(snapshot, HistoricalState) else snapshot
    validate_model_observation_time(observed_at, start.as_of)
    historical = isinstance(dataset, HistoricalDataset)
    expected = HISTORICAL_QUANTITY_BASIS if historical else QUANTITY_BASIS
    if start.currency != "USD" or quantity_basis != expected:
        _fail("INCONSISTENT_RESEARCH_START_BASIS", start.as_of, "quantity_basis")
    if type(history_start) is not date or history_start > start.as_of:
        _fail("INVALID_RESEARCH_WINDOW", start.as_of, "history_start")
    if historical:
        if type(end) is not date or end < start.as_of:
            _fail("INVALID_RESEARCH_WINDOW", start.as_of, "end")
        package, sessions, by_session, ids_by_ticker = prepare_history(
            dataset, snapshot, history_start, end, observed_at, sectors)
        sectors = package.sectors
        review = dataset.review
        evidence = dict(asdict(review), start=str(review.start), end=str(review.end))
        if review.roles is None:
            evidence.pop("roles")
        else:
            evidence["roles"]["signal"] = str(review.roles.signal)
            result["contract_version"] = f"M2.18h.3/{result['stage']}/1"
            result["original_universe_size"] = len(package.universe)
        result.update(instruments=ids_by_ticker.copy(), source=package.source,
                      retrieved_at=package.retrieved_at.isoformat(), universe_as_of=package.universe_as_of.isoformat(),
                      price_history_provenance=package.price_history_provenance,
                      universe_provenance=package.universe_provenance, sector_history_verified=False,
                      regime="^GSPC/provider_close", benchmark="SPY/adjusted_close",
                      adjustment_review=evidence)
        pin = study_pin(dataset.dataset_id)
        if pin or dataset.dataset_id == YEAR_ID:
            contract = "M2.19b/B/2" if dataset.spin_proof_dir is not None else "M2.19b/B/1"
            result.update(contract_version=STUDY_CONTRACT if pin else contract, union_size=len(package.universe))
            if dataset.spin_proof_dir is not None:
                evidence.update(spins_sha256=pin.spin_hash if pin else SPIN_HASH, spinoffs="adjusted_parent_reinvestment_only",
                                separate_child_booking=False, additional_event_costs_usd=0)
        elif dataset.dataset_id == SEQUENCE_ID:
            result.update(contract_version="M2.18i.1/B/1", union_size=len(package.universe))
        if dataset.history_starts is not None:
            starts = dataset.history_starts
            result["history_starts"] = dict(dataset_id=starts.dataset_id, evidence=starts.evidence,
                                           first_prices={k: str(v) for k, v in starts.first_prices.items()})
        if _REGIME_TICKER in start.quantities:
            _fail("RESEARCH_REGIME_IN_HOLDINGS", start.as_of, "quantities")
    else:
        if isinstance(snapshot, HistoricalState):
            _fail("RESEARCH_STATE_DATASET_MISMATCH", start.as_of, "start_state")
        sessions, by_session, ids_by_ticker = _index_fixture(dataset, history_start, end)
        result["instruments"] = dict(dataset.instruments)
    if start.as_of not in by_session:
        _fail("INVALID_RESEARCH_WINDOW", start.as_of, "start_state")
    unknown = start.quantities.keys() - ids_by_ticker.keys()
    if unknown:
        _fail("UNKNOWN_RESEARCH_INSTRUMENT", start.as_of, "quantities", ticker=min(unknown))
    return sessions, by_session, ids_by_ticker, start, sectors


def _event_evidence(plan, execution_row):
    return dict(
        signal_as_of=plan.signal_day.isoformat(), decision_time=plan.timing.decision_time.isoformat(),
        execution_date=plan.timing.execution_date.date().isoformat(),
        execution_time=plan.timing.execution_time.isoformat(),
        execution_available_at=execution_row.available_at.isoformat() if execution_row is not None else None,
        action=plan.action, target_weights=dict(plan.target_weights),
    )


def _record_failure(result, error):
    result["diagnostics"] = error.diagnostics
    if error.diagnostics[0]["code"] in (_PENDING_CLOSE, _PENDING_EXECUTION):
        result["status"] = "pending"


def compare_stage_a(dataset: SyntheticDataset | HistoricalDataset, start: PortfolioState | HistoricalState, *, end: date,
                    quantity_basis: str, plans: Sequence[RebalancePlan], observed_at: datetime) -> dict:
    """Replay two models from one snapshot. Pending and blocked results have no NAV series."""
    result = _result(dataset, start, end, quantity_basis, observed_at, "A",
                     {"fixed_weight": "M1-fixed-weight/1", "weight_drift": "M1.80/1"}, _COSTS)
    try:
        first = start.model.as_of if isinstance(start, HistoricalState) else start.as_of
        sessions, by_session, ids_by_ticker, start, _ = _prepare_fixture(
            result, dataset, start, first, end, quantity_basis, observed_at,
        )
        if isinstance(dataset, HistoricalDataset):
            ids_by_ticker.pop(_REGIME_TICKER)
        by_execution = _index_plans(plans, start.as_of, end, ids_by_ticker)
        result["events"] = [_event_evidence(plan, by_session[day]) for day, plan in by_execution.items()]
        result["daily"] = _compare(sessions, by_session, ids_by_ticker, by_execution, start, observed_at)
        _bind_history(result)
    except DataQualityError as error:
        _record_failure(result, error)
    else:
        result["status"] = "qualified"
    return result


def _signal_frame(by_session, ids_by_ticker, timing, tickers, period):
    signal = timing.signal_as_of.date()
    first_ordinal = signal.toordinal() - _period_to_days(period)
    rows = {}
    for day, row in by_session.items():
        if day > signal:
            break
        if day.toordinal() < first_ordinal:
            continue
        if row.available_at > timing.decision_time:
            _fail("RESEARCH_SIGNAL_PRICE_UNAVAILABLE_AT_DECISION", day, "available_at",
                  signal_as_of=signal.isoformat(), available_at=row.available_at.isoformat())
        # Only the historical reader can omit verified pre-history. Keep every
        # session and column for core validation, including entirely empty rows.
        required = tickers
        if isinstance(row, _HistoricalClose):
            required = [t for t in tickers if ids_by_ticker[t] in row.prices]
        rows[day] = dict(_model_close(row, ids_by_ticker, required).prices)
    frame = pd.DataFrame(list(rows.values()), index=list(rows), columns=tickers)
    return frame.set_axis(pd.DatetimeIndex(frame.index))


def _freeze_signal(timing, state, valuation, params, profile, sectors, by_session, ids_by_ticker):
    signal = timing.signal_as_of.date()
    effective = replace(params, as_of=signal.isoformat())
    gate = SimpleNamespace()

    def above_sma(*, as_of, sma_days, period):
        if _REGIME_TICKER not in ids_by_ticker:
            _fail("MISSING_RESEARCH_REGIME_SERIES", signal, "instruments", ticker=_REGIME_TICKER)
        frame = _signal_frame(by_session, ids_by_ticker, timing, (_REGIME_TICKER,), period)
        above, gate.regime_diagnostics = regime_above_sma(frame, as_of, sma_days, "research_regime_close")
        return above

    gate.sp500_above_200dma = above_sma
    regime_config = SimpleNamespace(**asdict(profile), period=effective.period)
    regime = decide_regime(gate, regime_config, effective.as_of)
    action = require_confirmed_regime(regime, effective.as_of)
    holdings = sorted(state.quantities)
    signal_weights = dict(valuation.weights)
    target = {}
    friction = None
    diagnostics = list(getattr(gate, "regime_diagnostics", ()))
    view = getattr(by_session[signal], "universe", None)
    if action == "PROCEED":
        universe = sorted(view.members - view.unresolved if view else ids_by_ticker.keys() - {_REGIME_TICKER})
        if view:
            sectors = {t: sectors[t] for t in universe}
        frame = _signal_frame(by_session, ids_by_ticker, timing, universe, effective.period)

        def calculate(at_signal):
            weights, scores = calculate_portfolio(
                universe, at_signal, lambda *_: frame, lambda _: sectors,
                prev_holdings=holdings, prev_weights=signal_weights,
            )
            if isinstance(by_session[signal], _HistoricalClose) and weights.keys() - set(universe) - {"CASH"}:
                _fail("INVALID_RESEARCH_TARGET", signal, "target_weights")
            return weights, scores

        target, scores = calculate(effective)
        diagnostics.extend(scores.attrs.get("data_quality", ()))
        if isinstance(effective, BalancedV2Params):
            candidate = scores.attrs["candidate_weights"]
        else:
            # Legacy control run without friction.
            candidate = calculate(replace(effective, friction_eps=0.0))[0] if effective.friction_eps else target
        friction = dict(eps=effective.friction_eps, previous_weights=signal_weights,
                        candidate_weights=dict(candidate), target_weights=dict(target))

    plan = RebalancePlan(signal, action, target)
    evidence = _event_evidence(plan, by_session.get(plan.event_id[1]))
    evidence.update(execution_status="pending", signal_weights=signal_weights, signal_holdings=holdings,
                    regime_reason=regime["reason"], friction=friction, signal_diagnostics=diagnostics)
    if view:
        membership, actions, count = view.signal_proof
        evidence["universe"] = dict(members=len(view.members), membership_sha256=membership,
                                    actions_sha256=actions, action_rows=count,
                                    excluded_parents=sorted(view.members & view.unresolved))
    return plan, evidence


def _replay_stage_b(events, days, by_session, ids_by_ticker, signals, state, observed_at,
                    costs, params, profile, sectors):
    daily = []
    pending = None
    previous_nav = None
    for day in days:
        row = by_session[day]
        execute = pending is not None and pending[0].event_id[1] == day
        _require_available(row, observed_at, execution=execute)
        required = set(state.quantities)
        if execute:
            plan, evidence = pending
            required.update(ticker for ticker, weight in plan.target_weights.items() if ticker != "CASH" and weight > 0)
        if isinstance(row, _HistoricalClose) and row.universe:
            row.universe.check_positions(day, required)
        close = _model_close(row, ids_by_ticker, required)
        booking_details = None
        if execute:
            booking = book_rebalance(state, plan, close, observed_at, costs)
            if booking is None:
                _fail(_PENDING_EXECUTION, day, "available_at")
            state, valuation = booking.state, booking.after
            evidence["execution_status"] = "booked"
            booking_details = dict(
                signal_as_of=plan.signal_day.isoformat(), pretrade_weights=dict(booking.before.weights),
                d4_turnover=booking.turnover, pretrade_nav=booking.before.nav, fees=booking.fees,
                slippage=booking.slippage, net_nav=valuation.nav, state=_state_evidence(state),
            )
            pending = None
        else:
            valuation = value_at_close(state, close, observed_at, costs)

        if day in signals:
            if pending is not None:
                _fail(_PENDING_EXECUTION, pending[0].event_id[1], "execution_date")
            timing = signals[day]
            if row.available_at > timing.decision_time:
                _fail("RESEARCH_SIGNAL_PRICE_UNAVAILABLE_AT_DECISION", day, "available_at",
                      signal_as_of=day.isoformat(), available_at=row.available_at.isoformat())
            state_available_at = by_session[state.as_of].available_at
            if state_available_at > timing.decision_time:
                _fail("RESEARCH_STATE_NOT_AVAILABLE_AT_DECISION", day, "state",
                      state_as_of=state.as_of.isoformat(), available_at=state_available_at.isoformat())
            pending = _freeze_signal(timing, state, valuation, params, profile, sectors, by_session, ids_by_ticker)
            events.append(pending[1])

        daily.append(dict(session=day.isoformat(),
                          weight_drift=_daily_model(day, valuation.nav, previous_nav, valuation.weights),
                          model_quantities=dict(state.quantities), model_cash=valuation.cash, booking=booking_details))
        previous_nav = valuation.nav
    if pending is not None:
        _fail(_PENDING_EXECUTION, pending[0].event_id[1], "execution_date")
    return daily, _state_evidence(state)


def run_stage_b(dataset: SyntheticDataset | HistoricalDataset, start: PortfolioState | HistoricalState, *,
                history_start: date, end: date,
                quantity_basis: str, observed_at: datetime, profile: ResearchProfile, params: CalcParams,
                sectors: Mapping[str, str], costs: ModelCosts | None = None) -> dict:
    """Replay D6 signals and bookings. Only legacy profiles allow different cost overrides."""
    result = _result(dataset, start, end, quantity_basis, observed_at, "B",
                     {"weight_drift": "M1.80/1", "strategy": "M1-core/1"}, costs)
    result.update(history_start=str(history_start), profile=None, effective_parameters=None, final_state=None)
    try:
        sessions, by_session, ids_by_ticker, start, sectors = _prepare_fixture(
            result, dataset, start, history_start, end, quantity_basis, observed_at, sectors,
        )
        if _REGIME_TICKER in start.quantities:
            _fail("RESEARCH_REGIME_IN_HOLDINGS", start.as_of, "quantities", ticker=_REGIME_TICKER)
        if (not isinstance(profile.name, str) or not profile.name.strip()
                or type(profile.require_above_sma) is not bool or profile.regime_below_action not in ("HOLD", "SELL")
                or type(profile.regime_sma_days) is not int or profile.regime_sma_days < 1):
            _fail("INVALID_RESEARCH_PROFILE", start.as_of, "profile")
        if params.adjusted is not isinstance(dataset, HistoricalDataset):
            _fail("INCONSISTENT_RESEARCH_PRICE_BASIS", start.as_of, "adjusted")
        if profile.name == BALANCED_V2 or isinstance(params, BalancedV2Params):
            expected = balanced_v2_params(params.as_of, adjusted=params.adjusted)
            if (profile != BALANCED_V2_PROFILE or params != expected
                    or (costs is not None and costs != ModelCosts(expected.cost_bps, expected.slippage_bps))):
                _fail("INVALID_PORTFOLIO_CONTRACT", start.as_of, "balanced_v2")
            params = expected
            result["model_versions"].update(strategy=BALANCED_V2, costs="M1.80/D4-full")
        if (params.rebalance not in ("weekly", "monthly") or _period_to_days(params.period) < 1
                or params.dump_scores or params.dump_selection or params.dump_weights or params.dump_directory is not None
                or not isinstance(sectors, Mapping)):
            _fail("INVALID_RESEARCH_STRATEGY_PARAMETERS", start.as_of, "params")
        if costs is None:
            costs = ModelCosts(params.cost_bps, params.slippage_bps)
            result["costs"] = asdict(costs)
        params = replace(params, as_of=start.as_of.isoformat(), cost_bps=costs.fee_bps, slippage_bps=costs.slippage_bps,
                         friction_eps=trade_number(params.friction_eps, start.as_of, "friction_eps"))
        result["profile"] = asdict(profile)
        result["effective_parameters"] = asdict(params)
        del result["effective_parameters"]["as_of"]  # The effective as_of is each event's signal_as_of.
        calendar = trading_calendar(TRADING_VENUE, start.as_of, end, "strategy_research")
        expected_dates = None
        if isinstance(dataset, HistoricalDataset):
            pin = study_pin(dataset.dataset_id)
            if pin:
                expected_dates = study_window(pin.year).schedule
            elif dataset.dataset_id in (SEQUENCE_ID, YEAR_ID):
                expected_dates = YEAR_DATES if dataset.dataset_id == YEAR_ID else SEQUENCE_DATES
        # After the final scheduled signal, only execute its order and mark to market.
        signal_end = expected_dates[-1][0] if expected_dates else end
        signal_days = scheduled_signal_days(calendar, pd.Timestamp(start.as_of), pd.Timestamp(signal_end), params.rebalance)
        signals = {day.date(): rebalance_time(calendar, day) for day in signal_days}
        if expected_dates:
            if tuple((day, timing.execution_date.date()) for day, timing in signals.items()) != expected_dates:
                _fail("INVALID_RESEARCH_SEQUENCE", start.as_of, "rebalance")
        days = [day for day in sessions if day >= start.as_of]
        result["daily"], result["final_state"] = _replay_stage_b(
            result["events"], days, by_session, ids_by_ticker, signals, start, observed_at,
            costs, params, profile, dict(sectors),
        )
        _bind_history(result)
    except DataQualityError as error:
        _record_failure(result, error)
    else:
        result["status"] = "qualified"
    return result
