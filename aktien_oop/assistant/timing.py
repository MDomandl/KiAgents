"""Strategy dates and timing rules (plan v4 §4 "Zeitregeln", F1).

``s`` is the last scheduled signal day on or before the last complete session,
``e`` its regular execution date (``rebalance.rebalance_time``, D6) and ``n``
the execution date of the next signal. In M3 only the default rules are
accepted; the fields exist so later choices need no data migration.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from ..market_data_validation import TRADING_VENUE, trading_calendar
from ..rebalance import rebalance_time, scheduled_signal_days
from .holdings import TIMING_DEFAULTS, DepotSettings
from .money import AssistantInputError

_FREQUENCY = {"monthly": "monthly"}


@dataclass(frozen=True)
class TimingRules:
    interval: str = TIMING_DEFAULTS["interval"]
    rebalance_date: str = TIMING_DEFAULTS["rebalance_date"]
    entry: str = TIMING_DEFAULTS["entry"]

    def __post_init__(self):
        for name, default in TIMING_DEFAULTS.items():
            if getattr(self, name) != default:
                raise AssistantInputError("UNSUPPORTED_TIMING_RULE", name, repr(getattr(self, name)))

    @classmethod
    def from_settings(cls, settings: DepotSettings) -> "TimingRules":
        return cls(settings.interval, settings.rebalance_date, settings.entry)

    def as_record(self) -> dict:
        return {"interval": self.interval, "rebalance_date": self.rebalance_date, "entry": self.entry}


@dataclass(frozen=True)
class StrategyDates:
    """``s``, ``e`` and ``n`` for one observation (F1(d): always shown)."""

    last_complete_session: date
    signal_day: date            # s
    execution_day: date         # e = rebalance_time(s)
    next_signal_day: date
    next_execution_day: date    # n

    def as_record(self) -> dict:
        return {name: getattr(self, name).isoformat() for name in
                ("last_complete_session", "signal_day", "execution_day", "next_signal_day", "next_execution_day")}


def strategy_dates(rules: TimingRules, last_complete_session: date) -> StrategyDates:
    """Regular dates relative to the last complete session (XNYS)."""
    if type(last_complete_session) is not date:
        raise AssistantInputError("INVALID_DATE", "last_complete_session", repr(last_complete_session))
    frequency = _FREQUENCY[rules.interval]
    start = last_complete_session - timedelta(days=45)
    end = last_complete_session + timedelta(days=75)
    calendar = trading_calendar(TRADING_VENUE, start, end, "assistant_timing")
    days = [day.date() for day in scheduled_signal_days(calendar, pd.Timestamp(start), pd.Timestamp(end), frequency)]
    signal = max(day for day in days if day <= last_complete_session)
    following = min(day for day in days if day > signal)
    return StrategyDates(
        last_complete_session, signal, rebalance_time(calendar, signal).execution_date.date(),
        following, rebalance_time(calendar, following).execution_date.date(),
    )


def previous_session(day: date) -> date:
    """The XNYS session before ``day``."""
    calendar = trading_calendar(TRADING_VENUE, day - timedelta(days=20), day, "assistant_timing")
    return calendar.previous_session(pd.Timestamp(day)).date()
