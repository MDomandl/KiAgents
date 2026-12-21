"""M2.19c.1 and M2.20.1: read-only evaluation of verified historical Stage B evidence. No strategy calls."""
from collections import Counter
from datetime import date
from math import fsum, isclose, isfinite, sqrt
from statistics import fmean, stdev

from aktien_oop.core_calc import _norm_sector
from aktien_oop.historical_research import (
    HISTORICAL_PRICE_BASIS, HISTORICAL_QUANTITY_BASIS, YEARS, Window, study_window,
)
from aktien_oop.market_data_validation import TRADING_VENUE, trading_calendar


WEIGHT_TOL = 1e-10  # absolute tolerance for weight budgets and full-cash states


def _all_cash(weights):
    """Cash within WEIGHT_TOL of 1 and gross non-cash exposure within WEIGHT_TOL.

    Absolute values keep offsetting negative weights from hiding residual positions.
    """
    return (isclose(weights.get("CASH", 0.0), 1, rel_tol=0, abs_tol=WEIGHT_TOL)
            and fsum(abs(w) for name, w in weights.items() if name != "CASH") <= WEIGHT_TOL)


def _require(ok, label):
    if not ok:
        raise ValueError(label)


def _levels(days, series):
    _require(len(days) >= 2 and tuple(series) == tuple(days), "session mismatch")
    _require(all(a < b for a, b in zip(days, days[1:])), "session order")
    levels = list(series.values())
    _require(all(isfinite(x) and x > 0 for x in levels), "invalid level")
    return levels


def performance(days, series):
    """Ratios, not percentages. Recovery is measured from the worst trough."""
    levels = _levels(days, series)
    returns = [b / a - 1 for a, b in zip(levels, levels[1:])]
    sigma = stdev(returns) if len(returns) > 1 else None
    peak = trough = high = 0
    worst = 0.0
    for i, value in enumerate(levels):
        if value >= levels[high]:
            high = i
        drawdown = value / levels[high] - 1
        if drawdown < worst:
            peak, trough, worst = high, i, drawdown
    recovered = next((i for i in range(trough + 1, len(days))
                      if worst < 0 and levels[i] >= levels[peak]), None)
    return dict(net_return=levels[-1] / levels[0] - 1, max_drawdown=worst,
                annualized_return=(levels[-1] / levels[0]) ** (365.25 / (days[-1] - days[0]).days) - 1,
                peak=str(days[peak]) if worst else None, trough=str(days[trough]) if worst else None,
                recovered=str(days[recovered]) if recovered is not None else None,
                recovery_sessions=recovered - trough if recovered is not None else None,
                volatility=sigma * sqrt(252) if sigma is not None else None,
                sharpe=fmean(returns) / sigma * sqrt(252) if sigma else None)


def common_prefix(window, *series, names=("balanced_v1", "balanced_v2", "SPY")):
    """Only for externally verified NAV prefixes. Never extrapolate or fill an absent session.

    Positional series follow ``names``; SPY comes last. The default keeps the M2.19c pair.
    """
    _require(len(series) == len(names) >= 2 and names[-1] == "SPY"
             and len(set(names)) == len(names), "comparison names")
    for values in series:
        _levels(window.sessions[:len(values)], values)
    n = min(map(len, series))
    _require(n < len(window.sessions), "not a partial comparison")
    days = window.sessions[:n]
    return dict(scope="PARTIAL", purpose="strategy_research", binding_eligible=False,
                start=str(days[0]), end=str(days[-1]), sessions=n,
                returns={name: values[days[-1]] / values[days[0]] - 1 for name, values in zip(names, series)})


def benchmark(window, spy):
    days = window.sessions
    primary = performance(days, spy)
    first = window.schedule[0][1]
    result = dict(primary=primary, from_execution=spy[days[-1]] / spy[first] - 1)
    if days[-1].year == 2020 and primary["peak"]:
        # Descriptive boundaries only. Consecutive subperiods share a close.
        peak, trough = date.fromisoformat(primary["peak"]), date.fromisoformat(primary["trough"])
        result["segments"] = [(str(a), str(b), spy[b] / spy[a] - 1)
                              for a, b in ((days[0], peak), (peak, trough), (trough, days[-1]))]
    return result


def _portfolio(daily, events, sectors):
    counts, cash, turnovers, fees, slip = [], [], [], [], []
    max_sector_count = max_sector_weight = max_drift = 0
    buys = exits = kept = 0
    last = {"CASH": 1.0}
    initial = None
    for row in daily:
        weights = row["weight_drift"]["weights"]
        _require(all(isfinite(w) and w >= -1e-12 for w in weights.values())
                 and isclose(fsum(weights.values()), 1, rel_tol=0, abs_tol=WEIGHT_TOL), "weight budget")
        cash.append(weights.get("CASH", 0.0))
        by_sector, exposure = Counter(), Counter()
        for name, weight in weights.items():
            if name != "CASH" and weight > 0:
                sector = _norm_sector(sectors.get(name))
                _require(sector is not None, "missing sector")
                by_sector[sector] += 1
                exposure[sector] += weight
        counts.append(sum(by_sector.values()))
        max_sector_count = max(max_sector_count, max(by_sector.values(), default=0))
        max_sector_weight = max(max_sector_weight, max(exposure.values(), default=0))
        b = row["booking"]
        if b is None:
            continue
        event = events[row["session"]]
        _require(b["signal_as_of"] == event["signal_as_of"], "booking signal")
        d4, fee, slippage = b["d4_turnover"], b["fees"], b["slippage"]
        _require(all(isfinite(x) and x >= 0 for x in (d4, fee, slippage)), "booking amount")
        _require(isclose(b["net_nav"], row["weight_drift"]["nav"], rel_tol=0, abs_tol=1e-8)
                 and isclose(b["pretrade_nav"] - fee - slippage, b["net_nav"], rel_tol=0, abs_tol=1e-8)
                 and isclose(fee, b["pretrade_nav"] * d4 * .001, rel_tol=0, abs_tol=1e-8)
                 and isclose(slippage, b["pretrade_nav"] * d4 * .0005, rel_tol=0, abs_tol=1e-8),
                 "booking costs or NAV")
        _require(event["action"] != "HOLD" or d4 == 0, "HOLD turnover")
        _require(event["action"] != "SELL" or _all_cash(weights), "SELL not in cash")
        turnovers.append(d4)
        fees.append(fee)
        slip.append(slippage)
        signal = event["signal_weights"]
        max_drift = max(max_drift, max(abs(signal.get(t, 0) - last.get(t, 0)) for t in signal.keys() | last.keys()))
        before = {t for t, w in signal.items() if w > 0} - {"CASH"}
        after = {t for t, w in weights.items() if w > 0} - {"CASH"}
        buys += len(after - before)
        exits += len(before - after)
        kept += len(before & after)
        if initial is None and after:
            initial = d4
        if event["action"] != "HOLD":
            last = event["target_weights"] if event["action"] == "PROCEED" else {"CASH": 1.0}
    return dict(positions_mean=fmean(counts), positions_max=max(counts), sector_count_max=max_sector_count,
                sector_weight_max=max_sector_weight, cash_mean=fmean(cash), invested_mean=1 - fmean(cash),
                signal_drift_max=max_drift, entries=buys, exits=exits, continuing=kept,
                fees=fsum(fees), slippage=fsum(slip), costs=fsum(fees + slip),
                cost_fraction=fsum(fees + slip) / 10000, d4=fsum(turnovers),
                d4_ex_initial=fsum(turnovers) - (initial or 0))


def _regime(days, events, daily, nav, spy):
    """M2.20.1: descriptive risk-off phases, defined before the M2.20 runs.

    A phase is a run of consecutive HOLD or SELL bookings. It starts at the close of
    its first booking and ends at the last close before the next PROCEED booking
    (re-entry) or at the last session. Model and SPY returns cover start to end,
    so re-entry costs are excluded and reported separately. The start NAV is
    already net of the first booking's costs; costs of later bookings in the
    phase (e.g. a SELL after a HOLD) reduce the phase return. A SPY gain during a
    phase is only a hint of missed market participation, never a false-signal label.
    """
    costs = {r["session"]: r["booking"]["fees"] + r["booking"]["slippage"]
             for r in daily if r["booking"] is not None}
    phases = []
    for i, event in enumerate(events):
        if event["action"] == "PROCEED" or (i and events[i - 1]["action"] != "PROCEED"):
            continue
        run = list(events[i:])
        reentry = next((e for e in run if e["action"] == "PROCEED"), None)
        run = run[:run.index(reentry)] if reentry else run
        start = date.fromisoformat(event["execution_date"])
        end = days[days.index(date.fromisoformat(reentry["execution_date"])) - 1] if reentry else days[-1]
        span = [d for d in days if start <= d <= end]
        phases.append(dict(start=str(start), end=str(end), closes=len(span),
                           actions={a: sum(e["action"] == a for e in run) for a in ("HOLD", "SELL")},
                           reentry=reentry["execution_date"] if reentry else None,
                           model=nav[end] / nav[start] - 1, spy=spy[end] / spy[start] - 1,
                           worst_vs_start=min(nav[d] for d in span) / nav[start] - 1,
                           exit_costs=fsum(costs[e["execution_date"]] for e in run),
                           reentry_costs=costs[reentry["execution_date"]] if reentry else 0.0))
    return dict(risk_off_signals=sum(e["action"] != "PROCEED" for e in events), phases=phases,
                reentries=sum(p["reentry"] is not None for p in phases),
                open_at_end=bool(phases) and phases[-1]["reentry"] is None,
                spy_gain_phases=sum(p["spy"] > 0 for p in phases),
                cash_sessions=sum(_all_cash(r["weight_drift"]["weights"]) for r in daily),
                exit_costs=fsum(p["exit_costs"] for p in phases),
                reentry_costs=fsum(p["reentry_costs"] for p in phases))


def _complete(result, window, spy, sectors, dataset_id):
    days = window.sessions
    daily = result["daily"]
    _require(result["benchmark"] == "SPY/adjusted_close" and result["regime"] == "^GSPC/provider_close"
             and result["costs"] == dict(fee_bps=10, slippage_bps=5, cash_yield_annual=0), "wrong basis")
    _require([r["session"] for r in daily] == list(map(str, days)), "daily coverage")
    for r in (result, *daily, result["final_state"]):
        _require(r["dataset_id"] == dataset_id and r["binding_eligible"] is False
                 and r["purpose"] == "strategy_research" and r["price_basis"] == HISTORICAL_PRICE_BASIS
                 and r["quantity_basis"] == HISTORICAL_QUANTITY_BASIS, "inconsistent research identity")
    nav = {day: r["weight_drift"]["nav"] for day, r in zip(days, daily)}
    _require(nav[days[0]] == 10000, "start NAV")
    events = result["events"]
    actions = ("PROCEED", "HOLD", "SELL")
    _require([(e["signal_as_of"], e["execution_date"]) for e in events]
             == [(str(s), str(x)) for s, x in window.schedule] and len(events) == 12
             and all(e["execution_status"] == "booked" and e["action"] in actions for e in events)
             and [r["session"] for r in daily if r["booking"] is not None]
             == [e["execution_date"] for e in events], "incomplete schedule")
    model, reference = performance(days, nav), benchmark(window, spy)
    if "segments" in reference:
        model["segments"] = [(a, b, nav[date.fromisoformat(b)] / nav[date.fromisoformat(a)] - 1)
                             for a, b, _ in reference["segments"]]
    return dict(status="COMPLETE", sessions=len(days), final_nav=nav[days[-1]], model=model, spy=reference,
                excess_return=model["net_return"] - reference["primary"]["net_return"],
                actions={a: sum(e["action"] == a for e in events) for a in actions},
                portfolio=_portfolio(daily, {e["execution_date"]: e for e in events}, sectors),
                regime=_regime(days, events, daily, nav, spy))


def _stopped_bookings(result, window):
    """Stage B can stop between signal and execution, with at most one open event."""
    events = result["events"]
    _require(isinstance(events, list) and len(events) <= len(window.schedule), "invalid event count")
    booked = 0
    for i, event in enumerate(events):
        signal, execution = window.schedule[i]
        _require((event["signal_as_of"], event["execution_date"]) == (str(signal), str(execution))
                 and event["action"] in ("PROCEED", "HOLD", "SELL"), "invalid event prefix")
        if event["execution_status"] == "booked":
            booked += 1
        else:
            _require(event["execution_status"] == "pending" and i == len(events) - 1, "invalid booking sequence")
    if "booked" in result:
        _require(type(result["booked"]) is int and result["booked"] == booked, "incorrect booking count")
    stop = result["diagnostics"][0].get("as_of")
    if stop is not None:
        day = date.fromisoformat(stop)
        # Preparation can already fail on a warmup session, before any signal.
        warmup = (not events and window.warmup <= day < window.sessions[0]
                  and trading_calendar(TRADING_VENUE, window.warmup, window.sessions[0],
                                       "research_metrics").is_session(day))
        _require((warmup or day in window.sessions) and booked == sum(x < day for _, x in window.schedule)
                 and len(events) == sum(s < day for s, _ in window.schedule), "inconsistent stop date")
    return booked


def evaluate(result, window, spy, sectors, *, dataset_id, contract, profile):
    """Summarize already integrity-checked evidence. Validation failures carry no performance."""
    identity = dict(dataset_id=dataset_id, contract=contract, profile=profile, purpose="strategy_research",
                    binding_eligible=False)
    try:
        _require(result["stage"] == "B" and result["binding_eligible"] is False
                 and result["purpose"] == "strategy_research" and result["dataset_id"] == dataset_id,
                 "invalid research identity")
        start = result["start_state"]
        _require(result["history_start"] == str(window.first_session) and result["end"] == str(window.sessions[-1])
                 and start["session"] == str(window.sessions[0]) and start["dataset_id"] == dataset_id
                 and start["currency"] == "USD" and start["cash"] == 10000 and start["quantities"] == {},
                 "wrong study or start")
        if result["profile"] is not None or result["events"] or result["status"] == "qualified":
            _require(result["contract_version"] == contract and result["profile"]["name"] == profile,
                     "wrong contract or profile")
        if result["status"] in ("blocked", "pending"):
            _require(result["diagnostics"], "missing stop diagnosis")
            _require(result["daily"] is None, "daily series on stopped run")
            return dict(identity, status="ABORTED" if result["events"] else "BLOCKED_DATA",
                        source_status=result["status"],
                        diagnostics=result["diagnostics"], booked=_stopped_bookings(result, window))
        _require(result["status"] == "qualified" and not result["diagnostics"], "invalid status")
        return dict(identity, **_complete(result, window, spy, sectors, dataset_id))
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, AttributeError) as error:
        return dict(identity, status="FAILED_VALIDATION", reason=str(error))
