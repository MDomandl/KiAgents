"""Model accounting for supplied, prevalidated close prices.

The input prices must already use the same currency and quantity basis as
the portfolio. This module does not qualify a data feed or execute orders.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
import math
import re
from types import MappingProxyType
from typing import Mapping

from .config import normalize_ticker
from .core_calc import (
    DataQualityError,
    quality_issue,
    trade_number,
    trading_calendar,
    transaction_cost_rate,
    validate_trade_weights,
    weight_turnover,
)
from .rebalance import TRADING_VENUE, RebalanceTime, daily_bar_available_at, rebalance_time, validate_trading_symbols


def _fail(code, as_of, field, *, ticker=None):
    raise DataQualityError([quality_issue(code, as_of, "model_accounting", field=field, ticker=ticker)])


def _date(value):
    if type(value) is not date:
        _fail("INVALID_MODEL_DATE", value, "as_of")
    return value


def _currency(value, as_of):
    if not isinstance(value, str) or re.fullmatch(r"[A-Z]{3}", value) is None:
        _fail("INVALID_MODEL_CURRENCY", as_of, "currency")


def _securities(values, as_of, field, *, strictly_positive=False):
    if not isinstance(values, Mapping):
        _fail("INVALID_MODEL_SECURITIES", as_of, field)
    normalized = {}
    for ticker, amount in values.items():
        name = normalize_ticker(ticker) if isinstance(ticker, str) else ""
        if not name or name == "CASH" or name in normalized:
            _fail("INVALID_MODEL_TICKER", as_of, field, ticker=ticker)
        validate_trading_symbols((ticker,), as_of)
        amount = trade_number(amount, as_of, field)
        if strictly_positive and amount == 0:
            _fail("INVALID_MODEL_PRICE", as_of, field, ticker=ticker)
        normalized[name] = amount
    return MappingProxyType({ticker: amount for ticker, amount in normalized.items() if amount > 0})


@dataclass(frozen=True)
class PortfolioState:
    """Last model position snapshot. An empty holdings mapping can hold cash."""

    as_of: date
    currency: str
    cash: float
    quantities: Mapping[str, float]

    def __post_init__(self):
        _date(self.as_of)
        _currency(self.currency, self.as_of)
        object.__setattr__(self, "cash", trade_number(self.cash, self.as_of, "cash"))
        object.__setattr__(self, "quantities", _securities(self.quantities, self.as_of, "quantities"))
        if self.cash == 0 and not self.quantities:
            _fail("INVALID_MODEL_NAV", self.as_of, "nav")


@dataclass(frozen=True)
class ModelClose:
    """One session of supplied prices with an explicit common currency."""

    session: date
    currency: str
    prices: Mapping[str, float]

    def __post_init__(self):
        _date(self.session)
        _currency(self.currency, self.session)
        object.__setattr__(self, "prices", _securities(self.prices, self.session, "prices", strictly_positive=True))


@dataclass(frozen=True)
class ModelCosts:
    fee_bps: float
    slippage_bps: float
    cash_yield_annual: float = 0.0

    def __post_init__(self):
        for name in ("fee_bps", "slippage_bps", "cash_yield_annual"):
            object.__setattr__(self, name, trade_number(getattr(self, name), None, name))


@dataclass(frozen=True)
class RebalancePlan:
    signal_day: date
    action: str
    target_weights: Mapping[str, float] = field(default_factory=dict)
    timing: RebalanceTime = field(init=False)

    @property
    def event_id(self) -> tuple[date, date]:
        return self.signal_day, self.timing.execution_date.date()

    def __post_init__(self):
        _date(self.signal_day)
        calendar = trading_calendar(TRADING_VENUE, self.signal_day, self.signal_day, "model_accounting")
        if not calendar.is_session(self.signal_day.isoformat()):
            _fail("INVALID_MODEL_SIGNAL_SESSION", self.signal_day, "signal_day")
        timing = rebalance_time(calendar, self.signal_day)
        if not isinstance(self.target_weights, Mapping):
            _fail("INVALID_MODEL_TARGET_WEIGHTS", self.signal_day, "target_weights")
        if self.action == "PROCEED":
            validate_trading_symbols((ticker for ticker in self.target_weights if isinstance(ticker, str)), self.signal_day)
            weights = validate_trade_weights(
                self.target_weights, self.signal_day, "target_weights", require_complete=True, normalize_symbols=True,
            )
        elif self.action in ("HOLD", "SELL") and not self.target_weights:
            weights = {}
        else:
            _fail("INVALID_MODEL_ACTION", self.signal_day, "action")
        object.__setattr__(self, "timing", timing)
        object.__setattr__(self, "target_weights", MappingProxyType(weights))


@dataclass(frozen=True)
class PortfolioValuation:
    as_of: date
    cash: float
    position_values: Mapping[str, float]
    nav: float
    weights: Mapping[str, float]


@dataclass(frozen=True)
class RebalanceBooking:
    state: PortfolioState
    before: PortfolioValuation
    after: PortfolioValuation
    quantity_changes: Mapping[str, float]
    turnover: float
    fees: float
    slippage: float
    purchases: float
    sales: float


def validate_model_observation_time(value, as_of):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        _fail("INVALID_MODEL_OBSERVATION_TIME", as_of, "observed_at")
    return value


def _value(close, quantities, cash):
    missing = sorted(quantities.keys() - close.prices.keys())
    if missing:
        _fail("MISSING_MODEL_PRICE", close.session, "prices", ticker=missing[0])
    values = {ticker: quantity * close.prices[ticker] for ticker, quantity in quantities.items()}
    for ticker, value in values.items():
        if not math.isfinite(value) or value <= 0:
            _fail("INVALID_MODEL_POSITION_VALUE", close.session, "position_values", ticker=ticker)
    try:
        nav = math.fsum([cash, *values.values()])
    except OverflowError:
        nav = math.inf
    if not math.isfinite(nav) or nav <= 0:
        _fail("INVALID_MODEL_NAV", close.session, "nav")
    weights = {ticker: value / nav for ticker, value in values.items()}
    weights["CASH"] = cash / nav
    if any(weight == 0 for ticker, weight in weights.items() if ticker != "CASH") or (cash > 0 and weights["CASH"] == 0):
        _fail("UNREPRESENTABLE_MODEL_WEIGHT", close.session, "weights")
    return PortfolioValuation(
        close.session, cash, MappingProxyType(values), nav, MappingProxyType(weights),
    )


def value_at_close(state: PortfolioState, close: ModelClose, observed_at: datetime,
                   costs: ModelCosts) -> PortfolioValuation:
    """Mark fixed quantities and compound actual cash per XNYS session (252/year)."""
    if close.currency != state.currency:
        _fail("MODEL_CURRENCY_MISMATCH", close.session, "currency")
    if close.session < state.as_of:
        _fail("MODEL_CLOSE_BEFORE_STATE", close.session, "session")
    calendar = trading_calendar(TRADING_VENUE, state.as_of, close.session, "model_accounting")
    if not calendar.is_session(state.as_of.isoformat()) or not calendar.is_session(close.session.isoformat()):
        _fail("INVALID_MODEL_VALUATION_SESSION", close.session, "session")
    if validate_model_observation_time(observed_at, close.session) < daily_bar_available_at(close.session):
        _fail("MODEL_CLOSE_NOT_AVAILABLE", close.session, "observed_at")
    elapsed_sessions = len(calendar.sessions_in_range(state.as_of.isoformat(), close.session.isoformat())) - 1
    cash = state.cash
    if cash and elapsed_sessions and costs.cash_yield_annual:
        try:
            cash *= math.exp(math.log1p(costs.cash_yield_annual) * elapsed_sessions / 252.0)
        except OverflowError:
            _fail("INVALID_MODEL_CASH", close.session, "cash")
    return _value(close, state.quantities, cash)


def book_rebalance(state: PortfolioState, plan: RebalancePlan, close: ModelClose | None,
                   observed_at: datetime, costs: ModelCosts) -> RebalanceBooking | None:
    """Calculate one model event. Pending returns None and never advances the state."""
    _, execution = plan.event_id
    if state.as_of >= execution:
        _fail("MODEL_EVENT_ALREADY_PASSED", execution, "execution_date")
    if state.as_of > plan.signal_day:
        _fail("MODEL_STATE_AFTER_SIGNAL", plan.signal_day, "as_of")
    if validate_model_observation_time(observed_at, execution) < daily_bar_available_at(execution):
        return None
    if close is None or close.session != execution:
        _fail("MISSING_MODEL_EXECUTION_CLOSE", execution, "prices")
    before = value_at_close(state, close, observed_at, costs)
    target = {"CASH": 1.0} if plan.action == "SELL" else plan.target_weights
    stock_target = {ticker: weight for ticker, weight in target.items() if ticker != "CASH" and weight > 0}
    missing = sorted(stock_target.keys() - close.prices.keys())
    if missing:
        _fail("MISSING_MODEL_PRICE", execution, "prices", ticker=missing[0])
    turnover = 0.0 if plan.action == "HOLD" else weight_turnover(before.weights, target)
    if turnover == 0:
        if plan.action != "HOLD" and any(
            before.weights.get(ticker, 0.0) != target.get(ticker, 0.0)
            for ticker in before.weights.keys() | target.keys()
        ):
            _fail("UNREPRESENTABLE_MODEL_TRADE", execution, "turnover")
        next_state = PortfolioState(execution, state.currency, before.cash, state.quantities)
        return RebalanceBooking(next_state, before, before, MappingProxyType({}), 0, 0, 0, 0, 0)

    fees = before.nav * transaction_cost_rate(turnover, costs.fee_bps, 0.0)
    slippage = before.nav * transaction_cost_rate(turnover, 0.0, costs.slippage_bps)
    net = before.nav - (fees + slippage)
    if not math.isfinite(net) or net <= 0.0:
        _fail("INSUFFICIENT_MODEL_NAV", execution, "costs")
    if ((costs.fee_bps > 0 and fees == 0)
            or (costs.slippage_bps > 0 and slippage == 0)
            or (fees + slippage > 0 and net == before.nav)):
        _fail("UNREPRESENTABLE_MODEL_TRADE", execution, "costs")
    quantities = {}
    for ticker, weight in stock_target.items():
        quantity = (weight * net) / close.prices[ticker]
        if not math.isfinite(quantity) or quantity <= 0:
            _fail("UNREPRESENTABLE_MODEL_TRADE", execution, "quantities", ticker=ticker)
        quantities[ticker] = quantity
    cash_weight = target.get("CASH", 0.0)
    cash = cash_weight * net
    if cash_weight > 0 and cash == 0:
        _fail("UNREPRESENTABLE_MODEL_TRADE", execution, "cash")
    next_state = PortfolioState(execution, state.currency, cash, quantities)
    after = _value(close, next_state.quantities, cash)

    changes = {}
    for ticker in sorted(state.quantities.keys() | next_state.quantities.keys()):
        delta = next_state.quantities.get(ticker, 0.0) - state.quantities.get(ticker, 0.0)
        if delta:
            changes[ticker] = delta
    flows = {ticker: delta * close.prices[ticker] for ticker, delta in changes.items()}
    if not flows or any(not math.isfinite(flow) or flow == 0 for flow in flows.values()):
        _fail("UNREPRESENTABLE_MODEL_TRADE", execution, "cash_flow")
    purchases = math.fsum(flow for flow in flows.values() if flow > 0)
    sales = math.fsum(-flow for flow in flows.values() if flow < 0)
    cash_from_flows = math.fsum([before.cash, sales, -purchases, -fees, -slippage])
    # The accepted weight-budget tolerance must not finance real purchases.
    tolerance = 8 * math.ulp(before.nav)
    if (not math.isclose(after.nav, net, rel_tol=0, abs_tol=8 * math.ulp(net))
            or not math.isclose(cash, cash_from_flows, rel_tol=0, abs_tol=tolerance)):
        _fail("UNBALANCED_MODEL_BOOKING", execution, "cash")
    return RebalanceBooking(
        next_state, before, after, MappingProxyType(changes), turnover, fees, slippage, purchases, sales,
    )
