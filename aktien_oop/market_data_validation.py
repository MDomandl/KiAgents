"""Shared daily market-data diagnostics and session timing."""

import pandas as pd


TRADING_VENUE = "XNYS"
TRADING_TIMEZONE = "America/New_York"


class DataQualityError(ValueError):
    """An unconfirmed calculation, never a trading policy or a flat portfolio."""

    def __init__(self, diagnostics):
        self.diagnostics = sorted(
            diagnostics, key=lambda item: {"blocking": 0, "exclusion": 1}.get(item["severity"], 2)
        )
        super().__init__("; ".join(item["code"] for item in self.diagnostics))


def quality_issue(code, as_of, source, *, ticker=None, field="Close", severity="blocking", **details):
    return dict(code=code, severity=severity, ticker=ticker, field=field,
                as_of=str(as_of)[:10], source=source, **details)


def trading_calendar(name, start, end, source):
    import exchange_calendars as xcals

    try:
        return xcals.get_calendar(name, start=pd.Timestamp(start) - pd.Timedelta(days=7),
                                  end=pd.Timestamp(end) + pd.Timedelta(days=40))
    except (ValueError, TypeError, OverflowError) as error:
        raise DataQualityError([quality_issue("UNRESOLVED_CALENDAR", end, source,
            field="date", calendar=name, detail=str(error))]) from error


def daily_bar_available_at(session, timezone=TRADING_TIMEZONE):
    """Use the next local day for daily bars without a final-publication timestamp."""
    next_day = pd.Timestamp(session).tz_localize(None).normalize() + pd.Timedelta(days=1)
    return next_day.tz_localize(timezone).tz_convert("UTC")
