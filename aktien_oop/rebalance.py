# rebalance.py
from dataclasses import dataclass
from typing import Optional, Dict

from .core_calc import DataQualityError, prices_through, quality_issue, validate_price_index
import pandas as pd
import numpy as np
from .store import PortfolioStore   # relativ, falls du als Paket startest

TRADING_VENUE = "XNYS"
TRADING_TIMEZONE = "America/New_York"


def daily_bar_available_at(session, timezone=TRADING_TIMEZONE):
    """Use the next local day for daily bars without a final-publication timestamp."""
    next_day = pd.Timestamp(session).tz_localize(None).normalize() + pd.Timedelta(days=1)
    return next_day.tz_localize(timezone).tz_convert("UTC")


def observation_time(as_of, now):
    """Date-only requests represent the end of that local day, capped by the clock."""
    if as_of is None or as_of == "":
        return now
    value = pd.Timestamp(as_of)
    if pd.isna(value):
        raise ValueError("as_of must be a valid date or timestamp")
    if value.tzinfo is None:
        if len(str(as_of).strip()) == 10:
            return min(daily_bar_available_at(value), now)
        value = value.tz_localize(TRADING_TIMEZONE)
    return min(value.tz_convert("UTC"), now)


def observation_day(timestamp):
    return timestamp.tz_convert(TRADING_TIMEZONE).tz_localize(None).normalize()


def latest_complete_session(calendar, timestamp):
    day = timestamp.tz_convert(calendar.tz).tz_localize(None).normalize()
    session = calendar.date_to_session(day, direction="previous").tz_localize(None)
    if timestamp < daily_bar_available_at(session, calendar.tz):
        session = calendar.previous_session(session).tz_localize(None)
    return session


def cadence_period(day, frequency):
    if frequency not in ("weekly", "monthly"):
        raise ValueError(f"Unsupported rebalance frequency: {frequency}")
    return pd.Timestamp(day).to_period("W-SUN" if frequency == "weekly" else "M")


def scheduled_signal_days(calendar, start, end, frequency):
    period_end = cadence_period(end, frequency).end_time.normalize()
    sessions = calendar.sessions_in_range(start, period_end).tz_localize(None)
    last_days = {}
    for session in sessions:
        last_days[cadence_period(session, frequency)] = session
    return [day for day in last_days.values() if day <= end]


@dataclass(frozen=True)
class RebalanceTime:
    signal_as_of: pd.Timestamp
    decision_time: pd.Timestamp
    execution_date: pd.Timestamp
    execution_time: pd.Timestamp

    def evidence(self, status):
        return {
            "signal_as_of": self.signal_as_of.date().isoformat(),
            "decision_time": self.decision_time.isoformat(),
            "execution_date": self.execution_date.date().isoformat(),
            "execution_time": self.execution_time.isoformat(),
            "execution_status": status,
            "price_history_provenance": "provider_point_in_time_unverified",
            "binding_eligible": False,
        }


def rebalance_time(calendar, signal_day):
    signal_day = pd.Timestamp(signal_day)
    decision = daily_bar_available_at(signal_day, calendar.tz)
    execution = calendar.next_session(signal_day)
    close = calendar.session_close(execution)
    while close <= decision:
        execution = calendar.next_session(execution)
        close = calendar.session_close(execution)
    return RebalanceTime(signal_day, decision, execution.tz_localize(None), close)


def validate_trading_symbols(symbols, as_of):
    # Yahoo uses dotted venue suffixes. A US share class such as BRK.B is also supported.
    unsupported = sorted({ticker for ticker in symbols
                          if "." in ticker and ticker.rsplit(".", 1)[1].upper() not in {"A", "B"}})
    if unsupported:
        raise DataQualityError([quality_issue("UNSUPPORTED_TRADING_CALENDAR", as_of, "rebalance",
            field="calendar", tickers=unsupported, supported_calendar=TRADING_VENUE)])


def validate_execution_prices(frame, event, old_weights, new_weights):
    """Validate at the fixed execution close, including prices for exits."""
    required = sorted({ticker for weights in (old_weights, new_weights)
                       for ticker, weight in weights.items() if ticker != "CASH" and weight > 0})
    if not required:
        return
    day = event.execution_date
    validate_trading_symbols(required, day)
    if isinstance(frame, pd.DataFrame) and not frame.empty:
        bounded = prices_through(frame, day)
        if not bounded.empty:
            frame = validate_price_index(bounded, day, "execution_prices")
            row = frame.reindex(index=[day], columns=required).iloc[0]
        else:
            row = pd.Series(index=required, dtype=float)
    else:
        row = pd.Series(index=required, dtype=float)
    issues = []
    for ticker, price in row.items():
        if (not isinstance(price, (int, float, np.integer, np.floating)) or
                isinstance(price, (bool, np.bool_)) or not np.isfinite(price) or price <= 0):
            issues.append(quality_issue("MISSING_OR_INVALID_EXECUTION_PRICE", day, "execution_prices",
                                        ticker=ticker, signal_as_of=event.signal_as_of.date().isoformat()))
    if issues:
        raise DataQualityError(issues)


def write_pending_timing(save_dir, kind, event, weights, **details):
    import json
    from pathlib import Path

    metadata = event.evidence("pending")
    folder = Path(save_dir)
    folder.mkdir(parents=True, exist_ok=True)
    filename = folder / f"{kind}_timing_pending_{metadata['signal_as_of']}.json"
    filename.write_text(json.dumps(dict(metadata, decision_confirmed=False, target_weights=weights,
                                        **details), indent=2, allow_nan=False), encoding="utf-8")


class Rebalancer:
    def __init__(self, store: PortfolioStore, top_k: int, buffer_k: int, force: bool):
        self.store, self.top_k, self.buffer_k, self.force = store, top_k, buffer_k, force

    @staticmethod
    def inverse_vol_allocation(df_sel: pd.DataFrame) -> pd.Series:
        vols = df_sel["volatility"].replace(0, np.nan)
        inv = 1.0 / vols
        total = float(inv.sum())
        if total == 0 or np.isnan(total):
            return pd.Series([np.nan] * len(df_sel), index=df_sel.index)
        return (inv / total * 100).round(2)

    @staticmethod
    def _sector_of(ticker: str, sector_map: dict[str, str]) -> str:
        return sector_map.get(str(ticker), "Unknown")

    @staticmethod
    def _allowed(sector: str, counts: dict[str, int],
                 max_per_sector: int | None,
                 sector_limits: dict[str, int] | None) -> bool:
        # spezifisches Limit hat Vorrang
        if sector_limits and sector in sector_limits:
            lim = sector_limits[sector]
            return counts.get(sector, 0) < lim
        # globales Limit (falls gesetzt)
        if max_per_sector is not None:
            return counts.get(sector, 0) < max_per_sector
        # kein Limit → immer erlaubt
        return True

    def _trim_keep_to_limits(self, keep: pd.DataFrame, ranked_df: pd.DataFrame,
                             sector_map: dict[str, str],
                             max_per_sector: int | None,
                             sector_limits: dict[str, int] | None) -> pd.DataFrame:
        if keep.empty: return keep
        counts: dict[str, int] = {}
        # Zähle je Sektor
        for t in keep["ticker"]:
            s = self._sector_of(t, sector_map)
            counts[s] = counts.get(s, 0) + 1
        # Entferne Überschüsse je Sektor (schlechtest-gerankte zuerst)
        changed = False
        for sector, cnt in list(counts.items()):
            # Ziel-Limit ermitteln
            lim = None
            if sector_limits and sector in sector_limits:
                lim = sector_limits[sector]
            elif max_per_sector is not None:
                lim = max_per_sector
            if lim is not None and cnt > lim:
                # schneide die schlechtesten in diesem Sektor ab
                sub = keep[keep["ticker"].map(lambda x: self._sector_of(x, sector_map) == sector)]
                drop_n = cnt - lim
                if drop_n > 0:
                    to_drop = sub.sort_values("rank", ascending=False).head(drop_n).index
                    keep = keep.drop(index=to_drop)
                    changed = True
        return keep.sort_values("rank").reset_index(drop=True) if changed else keep

    def select_with_buffer(
        self,
        ranked_df: pd.DataFrame,
        prev_positions: pd.DataFrame,
        top_k: Optional[int] = None,
        buffer_k: Optional[int] = None,
        *,
        sector_map: Optional[Dict[str, str]] = None,
        max_per_sector: Optional[int] = None,
        sector_limits: Optional[Dict[str, int]] = None,
    ) -> pd.DataFrame:
        top_k = top_k or self.top_k
        buffer_k = buffer_k or self.buffer_k

        keep = pd.DataFrame(columns=ranked_df.columns)
        if prev_positions is not None and not prev_positions.empty:
            prev_tickers = set(prev_positions["ticker"].astype(str))
            sub = ranked_df[ranked_df["ticker"].astype(str).isin(prev_tickers)]
            keep = sub.loc[sub["rank"] <= buffer_k].sort_values("rank").head(top_k)

        # optional: Limits auf keep anwenden (falls du die Logik schon eingebaut hast)
        if sector_map and (sector_limits or (max_per_sector is not None)):
            keep = self._trim_keep_to_limits(keep, ranked_df, sector_map, max_per_sector, sector_limits)

        need = max(0, top_k - len(keep))
        filler_pool = ranked_df[~ranked_df["ticker"].isin(keep["ticker"])].sort_values("rank")

        if sector_map and (sector_limits or (max_per_sector is not None)):
            counts: Dict[str, int] = {}
            for t in keep["ticker"]:
                sec = sector_map.get(str(t), "Unknown")
                counts[sec] = counts.get(sec, 0) + 1

            chosen = []
            for _, row in filler_pool.iterrows():
                if len(chosen) >= need:
                    break
                sec = sector_map.get(str(row["ticker"]), "Unknown")
                # spezifisches Limit hat Vorrang
                lim = (sector_limits or {}).get(sec, max_per_sector)
                if lim is None or counts.get(sec, 0) < lim:
                    chosen.append(row)
                    counts[sec] = counts.get(sec, 0) + 1
            filler = pd.DataFrame(chosen)
        else:
            filler = filler_pool.head(need)

        sel = (
            pd.concat([keep, filler], ignore_index=True)
              .sort_values("rank")
              .head(top_k)
              .reset_index(drop=True)
        )
        return sel
