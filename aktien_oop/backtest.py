from __future__ import annotations

import argparse
import hashlib
import json, sys, platform, getpass, socket
import logging
import math

from aktien_oop.universe import (
    load_tickers as load_universe_tickers,
    load_meta,
    universe_hash,
)

try:
    from zoneinfo import ZoneInfo  # Py>=3.9
except Exception:
    ZoneInfo = None
from dataclasses import dataclass, asdict, is_dataclass, field
from .configuration_evidence import attach_evidence, source_record, observe_runtime, evidence_snapshot, plain
from datetime import datetime
from numbers import Integral, Real
from pathlib import Path
from typing import Optional, List, Dict, Tuple, Any
from aktien_oop.core_calc import CalcParams, calculate_portfolio, _rank_desc_stable
from .core_calc import (DataQualityError, quality_issue, validate_price_index, validate_prices,
                        require_confirmed_regime, write_quality_failure, sector_mapping, trading_calendar,
                        prices_through, trade_number, validate_trade_weights, weight_turnover,
                        legacy_capped_turnover, full_budget_turnover, transaction_cost_rate)
from .rebalance import (
    TRADING_TIMEZONE, TRADING_VENUE, latest_complete_session, observation_day,
    observation_time, rebalance_time, scheduled_signal_days, validate_execution_prices,
    validate_trading_symbols, write_pending_timing,
)
from .market_data_validation import daily_bar_available_at
from aktien_oop.data_client import DataClient
from aktien_oop.offline_prices import OfflinePrices, add_price_package_arguments, offline_requested
from .qualified_closes import QualifiedAccountingReplay
from .config import Config

import numpy as np
import pandas as pd
import yfinance as yf
from .market_data_cache import MarketDataRequest, get_default_market_data_cache

try:
    import tomllib  # Py 3.11+
except Exception:
    tomllib = None

# optionales Reporting (falls dein Modul existiert)
try:
    from aktien_oop.reporting import write_equity_artifacts  # noqa: F401
    _HAS_REPORTING = True
except Exception:
    _HAS_REPORTING = False

__BT_VERSION__ = "BT-2025-11-11-a"
TRADING_DAYS = 252.0
DAYS_PER_YEAR = 365.25
EPS = 1e-12

# python -m aktien_oop.backtest --config aktien_oop/backtest_config.toml
# python -m aktien_oop.backtest --config aktien_oop/backtest_config.toml --start 2020-01-01 --end 2025-08-16
# ---------------------------------------
# Konfig (Backtest)
# ---------------------------------------
@dataclass
class BTConfig:
    tickers_file: str
    sector_meta: Optional[str]
    save_dir: str

    as_of: str

    start: str               # "YYYY-MM-DD"
    end: str                 # "YYYY-MM-DD"
    frequency: str           # "monthly" | "weekly"

    top_k: int
    buffer_k: int
    use_sector_limits: bool
    max_per_sector: Optional[int]   # None = aus
    cost_bps: float                 # Transaktionskosten (bps) pro Turnover
    slippage_bps: float             # Slippage (bps) pro Turnover
    min_history_days: int = 260     # Mindesthistorie je Ticker

    use_equal_weight: bool = False
    gap_filter: float = 0.0
    friction_eps: float = 0.0
    friction_eps_pct: float = 0.0
    weight_round_step: float = 0.0
    max_turnover_cap: float = 0.0
    rebalance_every_n: int = 1

    benchmark: str = "SXR8.DE"
    benchmark_ticker: Optional[str] = "SPY"
    dual_benchmark: bool = False
    benchmark2: str = ""

    require_above_sma: bool = False
    regime_below_action: str = "HOLD"
    regime_sma_days: int = 200  # z.B. 200 Kalendertage
    regime_exposure_low: float = 0.50  # z.B. 50% Exposure bei "unter SMA"

    vol_target_ann: Optional[float] = None  # z.B. 0.20 für 20% p.a.; None = aus
    vol_lookback_days: int = 20  # Roll-Fenster (Handelstage) für Sigma
    legacy_exposure_diagnostics: bool = field(default=False, kw_only=True)

    min_position_weight: float = 0.0
    max_active_names: int = 0

    include_cash: bool = False
    cash_yield_annual: float = 0.0

    dump_decision_bundles: bool = False
    dump_selection: bool = False
    dump_weights: bool = False
    decisions_dir: str = "aktien_oop/decisions"

    # NEU: Fenster-Konfiguration
    score_days: int = 252
    vol_days: int = 63

    verbose: bool = False
    universe_name: str = "sp500"
    price_package: str | None = None
    dataset_id: str | None = None
    configuration_evidence: dict | None = field(default=None, repr=False, compare=False)

# ---------------------------------------
# Hilfen
# ---------------------------------------
def _bt_write_decision_bundle(prefix, decisions_dir, as_of_str,
                              weights, ranks=None, scores=None, vol=None,
                              run_id=None, **extras):
    Path(decisions_dir).mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%y%m%d_%H%M%S")
    fname = f"{prefix}_{(run_id + '_' ) if run_id else ''}{ts}_{as_of_str}.json"
    # weights -> dict[str,float]
    if hasattr(weights, "items"):
        wdict = {str(k): float(v) for k, v in weights.items()}
    else:
        try:
            # z. B. pandas.Series
            wdict = {str(k): float(v) for k, v in weights.to_dict().items()}
        except Exception:
            wdict = {}
    bundle = {
        "as_of": as_of_str,
        "run_id": run_id,
        "timestamp": ts,
        "weights": wdict,
        "ranks":   ranks or {},
        "scores":  scores or {},
        "vol":     vol or {},
    }
    bundle.update(extras)
    out = Path(decisions_dir) / fname

    out.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DECISION] wrote {out}")


def _round_and_renorm(w: pd.Series, step: float) -> pd.Series:
    if step and step > 0:
        w = (w / step).round() * step
    s = float(w.sum())
    return w / s if s > 0 else w

def _to_csv_with_runid(path: Path, df: pd.DataFrame, index: bool = True, run_id: Optional[str] = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if run_id:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(f"# run_id={run_id}\n")
            df.to_csv(f, index=index, lineterminator="\n")
    else:
        df.to_csv(path, index=index, lineterminator="\n")

def _sanitize_for_fs(s: str) -> str:
    # Entfernt Windows-kritische Zeichen
    for ch in r'\/:*?"<>|':
        s = s.replace(ch, "_")
    return s

def load_tickers(path: str) -> List[str]:
    return sorted(set(load_universe_tickers(path)))

def load_sector_map(path: Optional[str]) -> Dict[str, str]:
    """
    Robustes Laden von Ticker→Sector aus CSV.
    Erwartet idealerweise Spalten: ticker, sector
    akzeptiert aber auch gängige Alternativen (Symbol, GICS Sector, etc.)
    und normalisiert Ticker (z.B. BRK.B -> BRK-B).
    """
    if not path:
        return {}

    p = Path(path)
    if not p.is_absolute():
        # relativ zur Projekt-Root / Working-Dir
        p = Path.cwd() / p

    if not p.exists():
        return {}

    df = pd.read_csv(p)

    # Spalten erkennen
    cols = {c.lower(): c for c in df.columns}

    def _pick(*names: str) -> Optional[str]:
        for n in names:
            if n.lower() in cols:
                return cols[n.lower()]
        return None

    c_ticker = _pick("ticker", "symbol", "sym")
    c_sector = _pick("sector", "gics sector", "gics_sector", "gics")

    if not c_ticker or not c_sector:
        return {}

    def _norm_ticker(x: str) -> str:
        s = str(x).strip().upper()
        # Yahoo/Runner-Normalisierung: Punkt wird oft zu Bindestrich
        s = s.replace(".", "-")
        return s

    return sector_mapping(df, c_ticker, c_sector)


def _cfg_get(cfg, dotted: str, default=None):
    cur = cfg
    for key in dotted.split('.'):
        if isinstance(cur, dict):
            if key in cur:
                cur = cur[key]
            else:
                return default
        else:
            if hasattr(cur, key):
                cur = getattr(cur, key)
            else:
                return default
    return cur

def _resolve_universe_paths(cfg):
    # Erst Versuch: neue Struktur [universe]
    t = _cfg_get(cfg, "universe.tickers_file")
    m = _cfg_get(cfg, "universe.meta_file")
    # Fallbacks für ältere Configs
    if not t:
        t = _cfg_get(cfg, "aktien_oop.tickers_file") or _cfg_get(cfg, "tickers_file")
    if not m:
        m = _cfg_get(cfg, "aktien_oop.meta_file") or _cfg_get(cfg, "meta_file") or _cfg_get(cfg, "sector_meta")
    return t, m

def _download_close_uncached(tickers, start, end, verbose=False, *, adjusted=True) -> pd.DataFrame:
    import time
    cols = {}
    failed = []

    for i, t in enumerate(tickers, 1):
        if verbose:
            print(f"[{i}/{len(tickers)}] DL {t} ...", flush=True)

        last_err = None
        df = None
        for attempt in range(3):
            try:
                df = yf.download(
                    t, start=start, end=end,
                    auto_adjust=adjusted, progress=False,
                    timeout=30
                )
                if df is not None and not df.empty and "Close" in df.columns:
                    break
            except Exception as e:
                last_err = e
            time.sleep(1.0 + attempt)

        if df is None or df.empty or "Close" not in df.columns:
            failed.append(t)
            if verbose and last_err:
                print(f"   {t}: fehlgeschlagen ({last_err})", flush=True)
            continue

        df = validate_price_index(df, end, f"yfinance:{t}")
        close = df["Close"]
        if isinstance(close, pd.DataFrame):
            if close.shape[1] != 1:
                raise DataQualityError([quality_issue("AMBIGUOUS_CLOSE", end, f"yfinance:{t}")])
            close = close.iloc[:, 0]
        s = pd.to_numeric(close, errors="coerce")
        s.name = t
        cols[t] = s

    if verbose:
        print(f"Erfolg: {len(cols)} / {len(tickers)}   Fehlgeschlagen: {len(failed)}")
        if failed:
            print("Fehler bei:", ", ".join(failed[:20]) + (" ..." if len(failed) > 20 else ""))

    if not cols:
        return pd.DataFrame()

    return pd.concat(cols, axis=1).sort_index()


def download_close(
    tickers,
    start,
    end,
    verbose=False,
    *,
    data_kind: str = "close",
    adjusted: bool = True,
    benchmark_symbol: str | None = None,
) -> pd.DataFrame:
    request = MarketDataRequest.build(
        data_kind=data_kind,
        tickers=tickers,
        start=start,
        end=end,
        adjusted=adjusted,
        benchmark_symbol=benchmark_symbol,
        allow_missing_tickers=True,
        final_timezone=("Europe/Berlin" if benchmark_symbol == "SXR8.DE" else TRADING_TIMEZONE),
    )
    frame = get_default_market_data_cache().get_or_load_frame(
        request,
        lambda: _download_close_uncached(tickers, start, end, verbose=verbose, adjusted=adjusted),
    )
    return frame if frame is not None else pd.DataFrame()

def rebal_dates(px: pd.DataFrame, start: str, end: str, freq: str) -> List[pd.Timestamp]:
    """Calendar signal dates. Missing observations cannot move an interval's signal."""
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    calendar = trading_calendar(TRADING_VENUE, start, end, "rebalance")
    return scheduled_signal_days(calendar, start, end, freq)


def compute_features(px: pd.DataFrame) -> Dict[str, pd.DataFrame]:
    """Feature-Vorbereitung: tägliche Returns, SMA100, Vol20, Mom63/126/252 und Preise."""
    rets = px.pct_change()
    sma100 = px.rolling(100, min_periods=100).mean()
    vol20 = rets.rolling(20, min_periods=20).std()

    mom63 = px / px.shift(63) - 1.0
    mom126 = px / px.shift(126) - 1.0
    mom252 = px / px.shift(252) - 1.0

    mom12_1 = px.shift(21) / px.shift(252) - 1.0

    return {
        "px": px,
        "rets": rets,
        "sma100": sma100,
        "vol20": vol20,
        "mom63": mom63,
        "mom126": mom126,
        "mom252": mom252,
        "mom12_1": mom12_1,
    }


def score_universe(feat: Dict[str, pd.DataFrame],
                   as_of: pd.Timestamp,
                   universe: List[str]) -> pd.DataFrame:
    """Ranking & Hilfsspalten am Stichtag."""
    cols = universe
    # letzte Werte <= as_of
    row = {
        "mom63":  feat["mom63"].loc[:as_of, cols].iloc[-1],
        "mom126": feat["mom126"].loc[:as_of, cols].iloc[-1],
        "mom252": feat["mom252"].loc[:as_of, cols].iloc[-1],
        "mom12_1": feat["mom12_1"].loc[:as_of, cols].iloc[-1],
        "sma100": feat["sma100"].loc[:as_of, cols].iloc[-1],
        "vol20":  feat["vol20"].loc[:as_of, cols].iloc[-1],
    }

    # 1d Return zum Gap-Check
    rets_slice = feat["rets"].loc[:as_of, cols]
    if len(rets_slice) == 0:
        return pd.DataFrame()
    ret1d = rets_slice.iloc[-1]
    has_gap = ret1d.abs() > 0.12  # 12%

    # Under-SMA mit echten Preisen
    last_close = feat["px"].loc[:as_of, cols].iloc[-1]
    under_sma = (last_close < row["sma100"])

    # Cross-Section-Rank 0..1 (höher besser)
    def xs_rank01(s: pd.Series) -> pd.Series:
        return s.rank(pct=True)

    r63 = xs_rank01(row["mom63"])
    r126 = xs_rank01(row["mom126"])
    r252 = xs_rank01(row["mom252"])
    r12_1 = xs_rank01(row["mom12_1"])
    score = (0.50 * r12_1 + 0.25 * r126 + 0.25 * r63)

    vol = row["vol20"]

    df = pd.DataFrame({
        "ticker": score.index,
        "score": score.values,
        "mom63": r63.values,
        "mom126": r126.values,
        "mom252": r252.values,
        "mom12_1": r12_1.values,
        "volatility": vol.values,
        "gap": has_gap.reindex(score.index).fillna(False).values,
        "under_sma": under_sma.reindex(score.index).fillna(True).values,
    })
    penalty = 0.15 * df["under_sma"].astype(int)  # 0.15 = 15%-Punkte Rank-Penalty
    df["score_adj"] = df["score"] - penalty
    df = df.sort_values(["score_adj", "ticker"], ascending=[False, True], kind="mergesort")
    df["rank"] = np.arange(1, len(df) + 1, dtype=int)
    return df


def apply_filters(df: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, int]]:
    mask = (~df["gap"])
    out = df[mask].copy()
    stats = {"gap": int(df["gap"].sum()), "under_sma": int(df["under_sma"].sum())}
    return out, stats


def enforce_sector_limits(df_sorted: pd.DataFrame,
                          sector_map: Dict[str, str],
                          max_per_sector: Optional[int],
                          top_k: int) -> pd.DataFrame:
    if (max_per_sector is None) or (max_per_sector <= 0):
        return df_sorted.head(top_k).copy()
    picks = []
    counts: Dict[str, int] = {}
    for _, row in df_sorted.iterrows():
        tic = row["ticker"]
        sec = sector_map.get(tic, "UNKNOWN")
        if counts.get(sec, 0) < max_per_sector:
            picks.append(row)
            counts[sec] = counts.get(sec, 0) + 1
            if len(picks) >= top_k:
                break
    return pd.DataFrame(picks)


def turnover_buffer(df_sorted: pd.DataFrame, prev: List[str], top_k: int, buffer_k: int) -> List[str]:
    """Behalte Vorpositionen, wenn sie innerhalb top_k+buffer_k bleiben."""
    keep: List[str] = []
    universe_rank = dict(zip(df_sorted["ticker"], df_sorted["rank"]))
    for t in prev:
        r = universe_rank.get(t, 1_000_000_000)
        if r <= top_k + buffer_k:
            keep.append(t)
    need = top_k - len(keep)
    add = [t for t in df_sorted["ticker"].tolist() if t not in keep]
    return keep + add[:max(0, need)]

def calc_drawdown(equity: pd.Series) -> Tuple[float, pd.Timestamp, pd.Timestamp]:
    peak = equity.cummax()
    dd = equity / peak - 1.0
    mdd = dd.min()
    end = dd.idxmin()
    start = equity.loc[:end].idxmax()
    return float(mdd), start, end


def _apply_exposures(series: pd.Series,
                     regime_on: bool, bm_s: Optional[pd.Series], bm_sma: Optional[pd.Series], regime_low: float,
                     vt_on: bool, vt_exp: Optional[pd.Series]) -> pd.Series:
    """Historical return multiplier for the opt-in diagnostic only."""
    if series.empty:
        return series
    exp = pd.Series(1.0, index=series.index)
    if not (regime_on or vt_on):
        return series
    if bm_s is None or (regime_on and bm_sma is None):
        raise DataQualityError([quality_issue("MISSING_LEGACY_EXPOSURE", exp.index[-1], "exposure_benchmark")])

    start, end = exp.index[0], exp.index[-1]
    venue = bm_s.attrs.get("calendar", TRADING_VENUE)
    valuation = trading_calendar(TRADING_VENUE, start, end, "backtest_valuation")
    reference = trading_calendar(venue, start, end, "exposure_benchmark")
    # A close-to-close return starts at the preceding portfolio valuation close.
    cutoffs = [valuation.session_close(valuation.previous_session(day)) for day in exp.index]
    sessions = [latest_complete_session(reference, cutoff) for cutoff in cutoffs]
    history = bm_s.attrs.get("required_history")
    if history:
        for session in dict.fromkeys(sessions):
            validate_prices(bm_s.to_frame("benchmark"), ["benchmark"], session, int(history),
                            "exposure_benchmark", held={"benchmark"}, calendar_name=venue)

    if regime_on:
        close = bm_s.reindex(sessions).set_axis(exp.index)
        sma = bm_sma.reindex(sessions).set_axis(exp.index)
        if not (np.isfinite(close).all() and np.isfinite(sma).all() and (close > 0).all() and (sma > 0).all()):
            raise DataQualityError([quality_issue("UNKNOWN_LEGACY_EXPOSURE", end, "exposure_benchmark", field="Close/SMA")])
        sig = close >= sma
        exp = sig.astype(float) * (1.0 - float(regime_low)) + float(regime_low)
    if vt_on:
        vt = vt_exp.reindex(sessions).set_axis(exp.index) if vt_exp is not None else None
        if vt is None or not np.isfinite(vt).all():
            raise DataQualityError([quality_issue("UNKNOWN_VOL_TARGET", end, "exposure_benchmark", field="volatility")])
        exp = exp * vt
    return series * exp

def apply_exposures_and_cash(
    base_port_rets: pd.Series,
    regime_on: bool, bm_s: Optional[pd.Series], bm_sma: Optional[pd.Series], regime_low: float,
    vt_on: bool, vt_exp: Optional[pd.Series],
    cash_weight: float, cash_yield_annual: float
) -> pd.Series:
    """Diagnostic return before costs, including the existing cash contribution."""
    if base_port_rets is None or base_port_rets.empty:
        stock_part = pd.Series(0.0, index=pd.Index([], dtype='object'))
    else:
        stock_part = _apply_exposures(base_port_rets, regime_on, bm_s, bm_sma, regime_low, vt_on, vt_exp)
    cash_part = float(cash_weight) * _cash_daily_return(float(cash_yield_annual))
    return stock_part + cash_part

def _legacy_diagnostic(cfg, start_day, end_day, end_exclusive, periods, *, offline=None, horizon=None):
    """Evaluate the historical overlay after all model decisions and valuations."""
    payload = dict(kind="legacy_exposure_diagnostic", binding_eligible=False,
                   return_basis="hypothetical_daily_return_before_costs", status="inactive",
                   regime_scaling=False, voltarget_scaling=False, diagnostics=[])
    low = cfg.regime_exposure_low
    target = cfg.vol_target_ann
    lookback = cfg.vol_lookback_days
    sma_days = cfg.regime_sma_days

    def number(value):
        if not isinstance(value, Real) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(float(value))
        except OverflowError:
            return False

    invalid_fields = []
    if cfg.legacy_exposure_diagnostics is not True:
        invalid_fields.append("legacy_exposure_diagnostics")
    if cfg.require_above_sma and (not number(low) or not 0 <= low <= 1):
        invalid_fields.append("regime_exposure_low")
    if cfg.require_above_sma and low != 1 and (
        not isinstance(sma_days, Integral) or isinstance(sma_days, bool) or sma_days < 1
    ):
        invalid_fields.append("regime_sma_days")
    if target is not None and (not number(target) or target < 0):
        invalid_fields.append("vol_target_ann")
    elif target and (not isinstance(lookback, Integral) or isinstance(lookback, bool) or lookback < 2):
        invalid_fields.append("vol_lookback_days")
    if invalid_fields:
        payload.update(status="unavailable", diagnostics=[
            quality_issue("INVALID_LEGACY_DIAGNOSTIC_PARAMETER", end_day, "legacy_exposure_diagnostic", field=field)
            for field in invalid_fields
        ])
        return payload

    regime_on = cfg.require_above_sma and low != 1
    vol_on = target is not None and target > 0
    payload.update(regime_scaling=bool(regime_on), voltarget_scaling=bool(vol_on))
    if not (regime_on or vol_on) or not any(held for _, held, _ in periods):
        return payload

    ticker = cfg.benchmark_ticker
    if ticker is None or (isinstance(ticker, str) and not ticker.strip()):
        ticker = "SXR8.DE"
    if not isinstance(ticker, str):
        payload.update(status="unavailable", diagnostics=[quality_issue(
            "INVALID_LEGACY_DIAGNOSTIC_PARAMETER", end_day, "legacy_exposure_diagnostic", field="benchmark_ticker"
        )])
        return payload
    calendar_name = {"SXR8.DE": "XETR", "SPY": "XNYS", "^GSPC": "XNYS"}.get(ticker)
    payload.update(benchmark_ticker=ticker, benchmark_calendar=calendar_name,
                   regime_exposure_low=float(low) if regime_on else None,
                   regime_sma_days=int(sma_days) if regime_on else None,
                   vol_target_ann=float(target) if vol_on else None,
                   vol_lookback_days=int(lookback) if vol_on else None)
    try:
        if calendar_name is None:
            raise DataQualityError([quality_issue("UNSUPPORTED_EXPOSURE_CALENDAR", end_day,
                                                  ticker, field="calendar")])
        required = max(int(sma_days) if regime_on else 0, int(lookback) + 1 if vol_on else 0)
        try:
            start = (start_day - pd.Timedelta(days=max(800, 2 * required))).date().isoformat()
        except (OverflowError, pd.errors.OutOfBoundsDatetime, pd.errors.OutOfBoundsTimedelta) as error:
            raise DataQualityError([quality_issue("UNREPRESENTABLE_LEGACY_HISTORY", end_day,
                "exposure_benchmark", field="lookback", required_history=required)]) from error
        frame = (offline.benchmark(ticker, start, end_day, horizon, diagnostic=True) if offline else
                 download_close([ticker], start, end_exclusive, data_kind="benchmark", benchmark_symbol=ticker))
        if frame.empty:
            raise DataQualityError([quality_issue("MISSING_LEGACY_EXPOSURE", end_day, "exposure_benchmark")])
        frame = _normalize_price_columns(frame)
        frame = validate_price_index(prices_through(frame, end_day), end_day, "exposure_benchmark")
        if ticker not in frame:
            raise DataQualityError([quality_issue("MISSING_LEGACY_EXPOSURE", end_day, "exposure_benchmark",
                                                  ticker=ticker)])
        calendar = trading_calendar(calendar_name, frame.index[0], end_day, "exposure_benchmark")
        benchmark = frame.loc[frame.index.isin(calendar.sessions), ticker].infer_objects()
        if not pd.api.types.is_numeric_dtype(benchmark) or pd.api.types.is_bool_dtype(benchmark):
            raise DataQualityError([quality_issue("NONNUMERIC_PRICE", end_day, "exposure_benchmark", ticker=ticker)])
        benchmark.attrs.update(required_history=required, calendar=calendar_name)
        sma = benchmark.rolling(int(sma_days)).mean() if regime_on else None
        vol_scale = None
        if vol_on:
            returns = benchmark.pct_change(fill_method=None).replace([np.inf, -np.inf], np.nan)
            target_daily = float(target) / np.sqrt(TRADING_DAYS)
            vol_scale = (target_daily / returns.rolling(int(lookback)).std()).clip(upper=1.0)
        diagnostic_returns = pd.concat([
            apply_exposures_and_cash(base, regime_on and held, benchmark, sma, low,
                                     vol_on and held, vol_scale, cash, cfg.cash_yield_annual)
            for base, held, cash in periods
        ])
        if not np.isfinite(diagnostic_returns).all():
            raise DataQualityError([quality_issue("NONFINITE_LEGACY_RETURN", end_day, "legacy_exposure_diagnostic",
                                                  field="return")])
    except DataQualityError as error:
        payload.update(status="unavailable", diagnostics=error.diagnostics)
    except OSError as error:
        payload.update(status="unavailable", diagnostics=[
            quality_issue("LEGACY_DIAGNOSTIC_INPUT_IO", end_day, "exposure_benchmark", detail=str(error))
        ])
    else:
        payload.update(status="available", daily_returns=[
            {"date": str(day.date()), "hypothetical_return_before_costs": float(value)}
            for day, value in diagnostic_returns.items()
        ])
    return payload


def _period_to_days(period) -> int:
    """'800d'/'252' → int Tage (robust)."""
    try:
        value = str(period).strip()
        if value.endswith("d"):
            value = value[:-1] + "D"
        return int(pd.to_timedelta(value) / pd.Timedelta(days=1))
    except Exception:
        import re
        m = re.search(r"\d+", str(period))
        return int(m.group(0)) if m else 252

# ---------------------------------------
# Backtester
# ---------------------------------------
class Backtester:
    offline: OfflinePrices | None = None

    def __init__(self, cfg: BTConfig, *, start_in_cash: bool = False):
        self.cfg = cfg
        self.offline = OfflinePrices(cfg, "BT") if offline_requested(cfg) else None
        if start_in_cash and self.offline is None:
            raise ValueError("Explicit cash start requires a pinned offline package")
        self.start_in_cash = start_in_cash
        if self.offline:
            self.data = self.offline
            return
        self.data = DataClient(cfg)
        # -- Universe-Loader: zentral & identisch zum Runner --
        ufile, mfile = _resolve_universe_paths(self.cfg)
        self.tickers = load_universe_tickers(str(ufile))
        self.meta = load_meta(str(mfile))
        self.universe_name = str(getattr(self.cfg, "universe_name", "sp500") or "sp500")
        self.universe_file = str(ufile)
        self.universe_hash = universe_hash(self.tickers)
        self.cfg.tickers_file = str(ufile)
        self.cfg.sector_meta = str(mfile)
        Path(cfg.save_dir).mkdir(parents=True, exist_ok=True)

    def _dbg(self, msg: str):
        if getattr(self.cfg, "verbose", False):
            print(msg)

    @staticmethod
    def _replay_qualified_accounting(fixture: QualifiedAccountingReplay):
        """Replay the approved BRK-B fixture in session order, with daily NAV marks."""
        from .portfolio_accounting import book_rebalance, value_at_close
        from .qualified_closes import load_qualified_model_closes
        from .rebalance import daily_bar_available_at

        history = load_qualified_model_closes(fixture.manifest, "BRK-B",
                                              start=fixture.initial_state.as_of, end=fixture.end)
        executions = {plan.event_id[1]: (plan, costs) for plan, costs in fixture.schedule}
        sessions = {close.session for close in history.closes[1:]}
        if len(executions) != len(fixture.schedule) or not executions.keys() <= sessions:
            raise ValueError("Each fixture execution must have a distinct approved session after the start")
        state = fixture.initial_state
        marks = {}
        for close in history.closes:
            day = close.session
            observed = daily_bar_available_at(day)
            if day in executions:
                plan, costs = executions[day]
                booking = book_rebalance(state, plan, close, observed, costs)
                state = booking.state
                marks[day] = (state, booking.after, booking)
            else:
                marks[day] = (state, value_at_close(state, close, observed, fixture.valuation_costs), None)
        return history.dataset_id, marks

    def run(self, *, qualified_accounting: QualifiedAccountingReplay | None = None):
        if qualified_accounting is not None:
            return self._replay_qualified_accounting(qualified_accounting)
        observe_runtime(self.cfg, "BT", core_invoked=False, core_params_constructed=False,
                        decision=None, decision_confirmed=False, data_quality_status="pending", data_quality=[],
                        execution_status=None, signal_as_of=None, decision_time=None,
                        execution_date=None, execution_time=None, turnover_d4=None,
                        cost_d4_estimate=None, cost_booked=None,
                        legacy_exposure_active=False, legacy_voltarget_active=False,
                        equity_uses_legacy_scaling=False,
                        legacy_exposure_diagnostics=self.cfg.legacy_exposure_diagnostics,
                        legacy_diagnostics_status=(
                            "disabled" if self.cfg.legacy_exposure_diagnostics is False else "not_run"
                        ), legacy_diagnostics_file=None, legacy_diagnostics_issues=[],
                        legacy_exposure_factor=self.cfg.regime_exposure_low,
                        vol_target_ann=self.cfg.vol_target_ann, vol_lookback_days=self.cfg.vol_lookback_days)
        try:
            if self.offline:
                self.offline.open()
                self.tickers = list(self.offline.package.universe)
                self.universe_name = "datastore_v1"
                self.universe_file = str(self.offline.universe_file)
                self.universe_hash = universe_hash(self.tickers)
                self.cfg.tickers_file = self.universe_file
                self.cfg.sector_meta = str(self.offline.sector_file)
            result = self._run_validated()
        except DataQualityError as error:
            if self.offline:
                self.offline.finish("blocked", error)
            if not self.offline or self.offline.output_ready:
                write_quality_failure(self.cfg, "BT", error)
            raise
        except Exception as error:
            if self.offline:
                self.offline.finish("blocked", error)
            raise
        if self.offline:
            self.offline.finish("verified")
        return result

    def _run_validated(self):
        cost_bps = trade_number(self.cfg.cost_bps, self.cfg.start, "cost_bps")
        slippage_bps = trade_number(self.cfg.slippage_bps, self.cfg.start, "slippage_bps")
        turnover_cap = trade_number(self.cfg.max_turnover_cap, self.cfg.start, "max_turnover_cap")
        friction_eps = trade_number(self.cfg.friction_eps, self.cfg.start, "friction_eps")
        print(f"[BT] version={__BT_VERSION__}")
        # --- Self-fingerprint: sicherstellen, dass wir denselben Code sehen ---
        try:
            this_path = Path(__file__)
            bt_sha1 = hashlib.sha1(this_path.read_bytes()).hexdigest()
            print(f"[BT] file_sha1={bt_sha1}  py={sys.version.split()[0]}  os={platform.system()}-{platform.release()}")
        except Exception:
            pass

        # --- /Self-fingerprint ---

        def _first(*vals, default=None):
            for v in vals:
                if v is not None:
                    return v
            return default

        def _get(obj, name, default=None):
            if obj is None:
                return default
            if isinstance(obj, dict):
                return obj.get(name, default)
            return getattr(obj, name, default)
        # --- NORMALIZE (Backtester) ---
        def _assign(obj, name, value):
            try:
                object.__setattr__(obj, name, value)
            except Exception:
                setattr(obj, name, value)

        cfg = self.cfg

        windows = _get(cfg, "windows")
        data = _get(cfg, "data")
        limits = _get(cfg, "limits")
        topk = _get(cfg, "topk")

        top_k = getattr(cfg, "top_k", None) or getattr(getattr(cfg, "topk", object()), "top_k", None) or 12
        buffer_k = getattr(cfg, "buffer_k", None) or getattr(getattr(cfg, "topk", object()), "buffer_k", None) or 3
        max_per_sector = _first(
            _get(limits, "max_per_sector"),
            _get(cfg, "max_per_sector"),
            3,
        )
        use_sector_limits = bool(_first(
            _get(limits, "use_sector_limits"),
            _get(cfg, "use_sector_limits"),
            True,
        ))
        gap_filter = float(_first(
            _get(limits, "gap_filter"),
            _get(cfg, "gap_filter"),
            0.0,
        ) or 0.0)

        # Fenster direkt aus BTConfig (kann über [windows] oder Root kommen)
        score_days = int(getattr(cfg, "score_days", 252) or 252)
        vol_days = int(getattr(cfg, "vol_days", 63) or 63)
        adjusted = getattr(cfg, "adjusted", None)
        if adjusted is None:
            adjusted = getattr(getattr(cfg, "data", object()), "adjusted", True)

        _assign(cfg, "top_k", int(top_k))
        _assign(cfg, "buffer_k", int(buffer_k))
        _assign(cfg, "max_per_sector", int(max_per_sector) if max_per_sector is not None else None)
        _assign(cfg, "use_sector_limits", bool(use_sector_limits))
        _assign(cfg, "gap_filter", float(gap_filter))
        _assign(cfg, "score_days", int(score_days))
        _assign(cfg, "vol_days", int(vol_days))
        _assign(cfg, "adjusted", bool(adjusted))
        # --- /NORMALIZE ---

        self._dbg(
            "[CFG] "
            f"freq={self.cfg.frequency}  top_k={self.cfg.top_k}  buffer_k={self.cfg.buffer_k}  "
            f"max_per_sector={self.cfg.max_per_sector}  max_active_names={getattr(self.cfg, 'max_active_names', 0)}  "
            f"include_cash={getattr(self.cfg, 'include_cash', False)}  "
            f"eps={getattr(self.cfg, 'friction_eps', 0.0)}  eps_pct={getattr(self.cfg, 'friction_eps_pct', 0.0)}  "
            f"cap={getattr(self.cfg, 'max_turnover_cap', 1.0)}  round={getattr(self.cfg, 'weight_round_step', 0.0)}  "
            f"bm1={getattr(self.cfg, 'benchmark', 'SXR8.DE')}  bm2={getattr(self.cfg, 'benchmark2', '')}"
        )

        tickers = self.tickers if self.offline else load_tickers(self.cfg.tickers_file)
        validate_trading_symbols(tickers, self.cfg.end)
        if self.cfg.verbose:
            print(f"{len(tickers)} Ticker aus Datei '{self.cfg.tickers_file}' geladen. "
                  f"Beispiele: {', '.join(tickers[:10])}")

        assert self.cfg.top_k > 0, "top_k must be > 0"
        assert self.cfg.buffer_k >= 0, "buffer_k must be >= 0"
        if getattr(self.cfg, "max_active_names", 0):
            assert self.cfg.max_active_names <= self.cfg.top_k, "max_active_names <= top_k empfohlen"
        if self.cfg.weight_round_step:
            assert 0.0 <= self.cfg.weight_round_step <= 0.05, "round step looks large; did you mean e.g. 0.01?"

        if self.cfg.rebalance_every_n != 1:
            raise DataQualityError([quality_issue("UNSUPPORTED_REBALANCE_STRIDE", self.cfg.end,
                "configuration", field="rebalance_every_n", configured=self.cfg.rebalance_every_n)])
        horizon = observation_time(self.cfg.end, pd.Timestamp.now(tz="UTC"))
        start_day = pd.Timestamp(self.cfg.start).normalize()
        if self.offline:
            observe_runtime(self.cfg, "BT", requested_start=self.cfg.start, requested_end=self.cfg.end,
                            execution_observed_through=horizon.isoformat())
        if start_day > observation_day(horizon):
            if self.offline:
                raise DataQualityError([quality_issue("PACKAGE_INVALID_RUN_WINDOW", self.cfg.end,
                                                       "price_datastore", field="start/end")])
            return
        calendar = trading_calendar(TRADING_VENUE, start_day, observation_day(horizon), "rebalance")
        end_day = latest_complete_session(calendar, horizon)
        if end_day < start_day:
            if self.offline:
                raise DataQualityError([quality_issue("PACKAGE_INVALID_RUN_WINDOW", self.cfg.end,
                                                       "price_datastore", field="start/end")])
            return
        end_exclusive = (end_day + pd.Timedelta(days=1)).date().isoformat()
        sessions = calendar.sessions_in_range(start_day, end_day).tz_localize(None)

        px = None
        if self.offline:
            self.offline.require_strategy_range(start_day, end_day, adjusted)
        else:
            px = download_close(tickers, self.cfg.start, end_exclusive, verbose=self.cfg.verbose, adjusted=adjusted)
            px = _normalize_price_columns(validate_price_index(prices_through(px, end_day), end_day, "backtest_prices"))
            px.columns = px.columns.astype(str)
            in_window = px.loc[start_day:end_day]
            non_sessions = in_window.index.difference(sessions)
            price_diagnostics = [quality_issue("NON_SESSION_OBSERVATION", end_day, "backtest_prices",
                field="date", severity="warning", dates=[str(day.date()) for day in non_sessions])] if len(non_sessions) else []
            observe_runtime(self.cfg, "BT", price_data_quality=price_diagnostics)
            px = in_window.loc[in_window.index.isin(sessions)]
            if px.empty:
                raise DataQualityError([quality_issue("EMPTY_PRICES", end_day, "backtest_prices")])

        # 2) Rebalance-Termine
        rdates = rebal_dates(px, start_day, end_day, self.cfg.frequency)
        if not rdates:
            print("Keine abgeschlossenen Rebalance-Stichtage im Zeitfenster.")
            return

        out_prefix = Path(self.cfg.save_dir) / f"bt_{self.cfg.frequency}_{self.cfg.top_k}x{self.cfg.buffer_k}"
        eq_path   = Path(str(out_prefix) + "_equity_curve.csv")
        pos_path  = Path(str(out_prefix) + "_positions.csv")
        trd_path  = Path(str(out_prefix) + "_trades.csv")
        summ_path = Path(str(out_prefix) + "_summary.txt")

        equity_rows: List[Dict[str, Any]] = []
        legacy_periods = []
        positions_log: List[pd.DataFrame] = []
        trades_log: List[Dict[str, Any]] = []

        # Laufender Portfoliozustand
        cur_weights = pd.Series({"CASH": 1.0} if self.start_in_cash else {}, dtype=float)
        previous_snapshot = {"origin": "synthetic_cash"} if self.start_in_cash else None
        cur_holdings: List[str] = []
        equity_val = 1.0

        if self.offline:
            universe_all = list(self.tickers)
            secmap = dict(self.offline.package.sectors)
            prices_all = None
        else:
            # === PREPARE UNIVERSE, SECTORS, PRELOAD PRICES/RETS ===
            # 2.1) Universe ermitteln (alles, was du Backtesten willst)
            try:
                universe_all = list(self.tickers)  # falls du self.tickers setzt
            except Exception:
                universe_all = load_universe_tickers(str(self.cfg.tickers_file))

            # 2.2) Sector-Map (Ticker -> Sektor) – MUSS lockstep zum Runner sein
            secmap_loaded = load_sector_map(self.cfg.sector_meta)  # z.B. aktien_oop/sp500_meta.csv

            # fallback nur wenn wirklich nichts geladen werden konnte
            if not secmap_loaded:
                try:
                    meta_df = load_meta(str(self.cfg.sector_meta))
                    if isinstance(meta_df, dict):
                        # meta_df: { "AAPL": {"sector": "..."} , ... }
                        secmap_loaded = {
                            str(t).strip().upper().replace(".", "-"): str(meta_df.get(t, {}).get("sector", "UNKNOWN"))
                            for t in universe_all
                        }
                except Exception:
                    secmap_loaded = {}

            # Universe-spezifische Map (und UNKNOWN wenn nicht vorhanden)
            secmap_pre = {
                str(t).strip().upper().replace(".", "-"): secmap_loaded.get(str(t).strip().upper().replace(".", "-"),
                                                                            "UNKNOWN")
                for t in universe_all
            }

            # 2.3) Preload-Fenster bestimmen
            asof0 = pd.Timestamp(rdates[0])
            _days = max(800, _period_to_days(getattr(self.cfg, "period", "800D")))
            bt_start = (asof0 - pd.Timedelta(days=_days)).normalize()

            # 2.4) Preise EINMAL laden & normalisieren (breit: Spalten = Ticker)
            prices_all = download_close(
                universe_all,
                start=bt_start.date().isoformat(),
                end=end_exclusive,
                verbose=False, adjusted=adjusted
            )
            prices_all = _normalize_price_columns(prices_all)
            prices_all = validate_price_index(prices_through(prices_all, end_day), end_day, "backtest_preload")

            secmap = {t: secmap_pre.get(t, "UNKNOWN") for t in universe_all}
        observe_runtime(self.cfg, "BT", universe_tickers=sorted(self.tickers),
                        universe_file=str(self.universe_file),
                        sector_meta=self.cfg.sector_meta, sector_mapping=secmap,
                        preload_tickers=sorted(prices_all.columns) if prices_all is not None else [],
                        price_download_adjusted=adjusted)

        offline_benchmarks = {}
        if self.offline:
            for ticker in (self.cfg.benchmark, str(self.cfg.benchmark2 or "").strip()):
                if isinstance(ticker, str) and ticker.strip() and ticker not in offline_benchmarks:
                    offline_benchmarks[ticker] = self.offline.benchmark(ticker, rdates[0], end_day, horizon)

        valuation_day = rdates[0]
        equity_rows.append({"date": valuation_day, "equity": equity_val})

        def mark_through(last_day):
            nonlocal valuation_day, equity_val
            if last_day <= valuation_day:
                return
            days = sessions[(sessions >= valuation_day) & (sessions <= last_day)]
            held = [ticker for ticker, weight in cur_weights.items() if ticker != "CASH" and weight > 0]
            if held:
                interval = (self.offline.strategy(held, valuation_day, last_day,
                                                  daily_bar_available_at(last_day, calendar.tz), "valuation")
                            if self.offline else px.reindex(days))
                checked, _ = validate_prices(interval, held, last_day, len(days),
                                             "backtest_valuation", held=held)
                returns = checked.pct_change(fill_method=None).iloc[1:]
                if not np.isfinite(returns.to_numpy(dtype=float)).all():
                    raise DataQualityError([quality_issue("NONFINITE_VALUATION_RETURN", last_day,
                        "backtest_valuation", field="return")])
                base_returns = returns.dot(cur_weights.reindex(held))
            else:
                base_returns = pd.Series(0.0, index=days[1:])
            cash_weight = float(cur_weights.get("CASH", 0.0))
            portfolio_returns = base_returns + cash_weight * _cash_daily_return(self.cfg.cash_yield_annual)
            if self.cfg.legacy_exposure_diagnostics is True:
                legacy_periods.append((base_returns, bool(held), cash_weight))
            for date, value in portfolio_returns.items():
                equity_val *= 1.0 + float(value)
                equity_rows.append({"date": date, "equity": equity_val})
            valuation_day = last_day

        for d in rdates:
            event = rebalance_time(calendar, d)
            ready = event.execution_date <= end_day
            timing = event.evidence("awaiting_validation" if ready else "pending")
            if self.offline:
                timing["execution_available_at"] = self.offline.execution_boundary(event, calendar)
                self.offline.evidence["events"].append(timing)
            observe_runtime(self.cfg, "BT", **timing, execution_observed_through=horizon.isoformat(),
                            decision_confirmed=False, previous_snapshot=previous_snapshot,
                            cash_yield_annual=self.cfg.cash_yield_annual)

            # Universum mit genügend Historie
            valid_cols_asof = list(universe_all)

            # Scoring + Filter
            # === Rebalance via Core (einheitlicher Pfad) ===

            # 1) Universe & Snapshots
            universe = list(valid_cols_asof)  # valid_cols_asof kommt direkt oberhalb aus deinem Preload
            # 1) Universe & Snapshots (STATEFUL für echten Backtest)
            _old_weights_snapshot = (
                cur_weights.to_dict()
                if isinstance(cur_weights, pd.Series) and not cur_weights.empty
                else {}
            )
            prev_holdings = [
                t for t, w in _old_weights_snapshot.items()
                if float(w) > 0.0 and t != "CASH"
            ]

            # _old_weights_snapshot = cur_weights.to_dict() if isinstance(cur_weights, pd.Series) else {}
           # prev_holdings = [t for t, w in _old_weights_snapshot.items() if float(w) > 0.0 and t != "CASH"]

            # 2) Preis-/Sektor-Callbacks für Core
            def _get_prices_bt(tickers, as_of, period, adjusted=True):
                """
                Vom Core aufgerufen als get_prices(universe, p.as_of, p.period, p.adjusted)
                → as_of: Enddatum (YYYY-MM-DD), period: Lookback z.B. '800d'
                """
                if self.offline:
                    return self.offline.load_prices(tickers, as_of, period, adjusted,
                                                    observed_at=event.decision_time)
                end = pd.Timestamp(as_of)
                start = end - pd.Timedelta(days=_period_to_days(period))
                return prices_all.loc[start:end].reindex(columns=list(tickers)).infer_objects()

            def _get_sectors_bt(tickers):
                return {t: secmap.get(t, "UNKNOWN") for t in tickers}

            # 3) CalcParams aus cfg
            _asof_str = d.strftime("%Y-%m-%d")

            cp = CalcParams(
                as_of=_asof_str,
                period=getattr(self.cfg, "period", "800D"),
                adjusted=bool(adjusted),
                score_days=int(score_days),
                vol_days=int(vol_days),
                min_history_days=int(self.cfg.min_history_days),

                # Filter
                use_under_sma=bool(getattr(self.cfg, "use_under_sma", False)),
                sma_days=int(getattr(self.cfg, "sma_days", 200)),
                gap_filter=float(self.cfg.gap_filter),
                min_price=float(getattr(self.cfg, "min_price", 0.0)),
                min_volume=float(getattr(self.cfg, "min_volume", 0.0)),

                # Limits & Auswahl
                use_sector_limits=bool(use_sector_limits),
                max_per_sector=int(self.cfg.max_per_sector),
                top_k=int(self.cfg.top_k),
                buffer_k=int(self.cfg.buffer_k),
                max_active_names=int(getattr(self.cfg, "max_active_names", 0) or 0),

                # Finalisierung
                include_cash=bool(getattr(self.cfg, "include_cash", False)),
                weight_round_step=float(getattr(self.cfg, "weight_round_step", 0.0)),
                max_turnover_cap=turnover_cap,
                friction_eps=friction_eps,
                friction_eps_pct=float(getattr(self.cfg, "friction_eps_pct", 0.0)),
                cost_bps=cost_bps,
                slippage_bps=slippage_bps,

                dump_scores=True,
                dump_selection=bool(getattr(self.cfg, "dump_selection", False)),
                dump_weights=bool(getattr(self.cfg, "dump_weights", False)),
                dump_tag="BT",
                dump_directory=Path(self.cfg.save_dir) / "dumps" if self.offline else None,
            )

            observe_runtime(self.cfg, "BT", cp,
                            gate_ticker="^GSPC", gate_adjusted=False,
                            gate_enabled=bool(self.cfg.require_above_sma),
                            benchmark=self.cfg.benchmark,
                            frequency=self.cfg.frequency,
                            cost_bps=cost_bps, slippage_bps=slippage_bps,
                            sizing="equal_initial_weights", turnover_cap_effect="legacy_cost_only",
                            cost_booking_method="legacy_capped_turnover",
                            cost_d4_basis="fixed_weight_diagnostic",
                            turnover_d4=None, cost_d4_estimate=None, cost_booked=None)
            decision = (self.offline.regime_decision(self.cfg, _asof_str, observed_at=event.decision_time)
                        if self.offline else self.data.regime_decision(self.cfg, _asof_str))
            observe_runtime(self.cfg, "BT", core_invoked=False, decision=decision)
            action = require_confirmed_regime(decision, _asof_str)
            observe_runtime(self.cfg, "BT", core_params_constructed=True, cadence_skipped=False)
            print(f"[DBG][REGIME] as_of={_asof_str} decision={decision}")
            if not decision["ok"]:
                scores_ser = None
                if action == "HOLD" and not _old_weights_snapshot and not trades_log:
                    raise DataQualityError([quality_issue("UNKNOWN_PREVIOUS_STATE", _asof_str, "positions", field="holdings")])
                held = [t for t, w in _old_weights_snapshot.items() if t != "CASH" and float(w) > 0]
                if held:
                    frame = (self.offline.strategy(held, d, d, event.decision_time, "signal_held")
                             if self.offline else prices_all)
                    validate_prices(frame, held, _asof_str, 1, "backtest_preload", held=held)
                if decision["action"] == "HOLD":
                    new_w_dict = _old_weights_snapshot.copy()
                elif decision["action"] == "SELL":
                    if bool(getattr(self.cfg, "include_cash", False)):
                        new_w_dict = {"CASH": 1.0}
                    else:
                        new_w_dict = {}
                # und dann NICHT calculate_portfolio callen
            else:
                # 4) Core-Call (Selektion/Ranks/Scores)
                observe_runtime(self.cfg, "BT", core_invoked=True)
                new_w_dict, scores_ser = calculate_portfolio(
                    universe,
                    cp,
                    _get_prices_bt,
                    _get_sectors_bt,
                    prev_holdings=prev_holdings,
                    prev_weights=_old_weights_snapshot,
                )

            validate_trading_symbols((ticker for ticker in new_w_dict if isinstance(ticker, str)), _asof_str)
            new_w_dict = validate_trade_weights(new_w_dict, _asof_str, "target_weights",
                                                require_complete=action == "PROCEED")
            observe_runtime(self.cfg, "BT", data_quality_status="valid",
                            data_quality=[] if scores_ser is None else scores_ser.attrs.get("data_quality", []),
                            friction_weights=None if scores_ser is None else scores_ser.attrs.get("friction_weights"))

            self._dbg(
                f"[BT/DBG] core_new_w_len={len(new_w_dict)} "
                f"tickers={sorted(new_w_dict.keys())[:15]}"
            )

            # >>> DEBUG-DUMP NUR FÜR LOCKSTEP-TAG 2025-10-08
            if d.strftime("%Y-%m-%d") == "2025-10-08":
                self._dbg(f"[BT/DBG] as_of={d} universe_len={len(universe)} examples={list(universe)[:10]}")
                if scores_ser is not None:
                    self._dbg(
                        f"[BT/DBG] scores_nonNa={scores_ser.dropna().sort_values(ascending=False).head(15).to_dict()}")
                self._dbg(f"[BT/DBG] new_w_dict={dict(sorted(new_w_dict.items(), key=lambda x: -x[1])[:15])}")
            # <<< DEBUG-DUMP ENDE

            if not ready:
                evidence = {"configuration_evidence": evidence_snapshot(self.cfg),
                            "execution_available_at": timing["execution_available_at"]} if self.offline else {}
                write_pending_timing(self.cfg.save_dir, "BT", event, new_w_dict, regime=decision, **evidence)
                continue

            execution = px
            if self.offline:
                names = sorted({ticker for weights in (_old_weights_snapshot, new_w_dict)
                                for ticker, weight in weights.items() if ticker != "CASH" and weight > 0})
                execution = (self.offline.load_prices(names, event.execution_date, "1d", adjusted,
                                                      observed_at=horizon, exact_close=True) if names else None)
            validate_execution_prices(execution, event, _old_weights_snapshot, new_w_dict)
            raw_turnover = weight_turnover(_old_weights_snapshot, new_w_dict)
            turnover_eff = legacy_capped_turnover(raw_turnover, turnover_cap)
            trade_cost = transaction_cost_rate(turnover_eff, cost_bps, slippage_bps)
            if trade_cost >= 1.0:
                raise DataQualityError([quality_issue("INVALID_MODEL_COST", _asof_str, "configuration",
                                                      field="trade_cost")])
            # Unit starting capital and model liquidations leave the BT in cash.
            # Nonempty legacy snapshots do not provide drifted pre-trade weights.
            previous_for_d4 = _old_weights_snapshot or {"CASH": 1.0}
            turnover_d4 = full_budget_turnover(previous_for_d4, new_w_dict, action=action)
            cost_d4_estimate = transaction_cost_rate(turnover_d4, cost_bps, slippage_bps)
            mark_through(event.execution_date)
            timing["execution_status"] = "validated_model_close"
            if self.offline:
                self.offline.record()
            observe_runtime(self.cfg, "BT", **timing, decision_confirmed=True,
                            turnover_d4=turnover_d4, cost_d4_estimate=cost_d4_estimate, cost_booked=trade_cost)

            # 6) cur_weights setzen (nach Turnover-Berechnung)
            cur_weights = pd.Series(new_w_dict, dtype=float)
            previous_snapshot = {"origin": "BT", "signal_as_of": timing["signal_as_of"],
                                 "execution_date": timing["execution_date"]}
            cur_weights = cur_weights.sort_index()
            cur_holdings = list(cur_weights.index)

            # 7) Rankings/Scores/Vol fürs Bundle
            try:
                # Holdings aus den neuen Gewichten
                cur_holdings = list(new_w_dict.keys())

                # Scores aus dem Core-Call auf genau diese Holdings abbilden
                _scores = None
                try:
                    if scores_ser is not None and len(scores_ser) > 0:
                        _scores = scores_ser.reindex(cur_holdings).astype(float)
                except Exception:
                    _scores = None

                # Dicts robust bauen
                if _scores is not None:
                    scores_dict = _scores.round(6).to_dict()
                    _scores.index = _scores.index.astype(str)
                    ranks_dict = _rank_desc_stable(_scores).to_dict()
                else:
                    scores_dict = {t: float("nan") for t in cur_holdings}
                    ranks_dict = {t: int(1) for t in cur_holdings}  # Fallback
                # Vol kann später ergänzt werden
                vol_dict = {}

                # Filter-Stats für Debug/Prints defensiv bereitstellen
                filt_stats = locals().get("filt_stats", {})

            except Exception:
                sel_idx = None

            # Kosten einmalig am Rebalance-Tag buchen
            equity_val *= (1.0 - trade_cost)
            equity_rows[-1]["equity"] = equity_val

            # --- Trades-Log (nur Rebalance-Tag) ---
            _old_ws = _old_weights_snapshot
            _new_ws = new_w_dict
            old_set = {t for t, w in _old_ws.items() if t != "CASH" and float(w) > 0.0}
            new_set = {t for t, w in _new_ws.items() if t != "CASH" and float(w) > 0.0}
            date_str = timing["execution_date"]
            turn_for_log = turnover_eff

            trades_log.append({
                "date": date_str,
                **timing,
                "turnover": turn_for_log,
                "turnover_raw": raw_turnover,
                "turnover_eff": turnover_eff,
                "trade_cost": float(trade_cost),
                "turnover_d4": turnover_d4,
                "cost_d4_estimate": cost_d4_estimate,
                "cost_booking_method": "legacy_capped_turnover",
                "enter": ",".join(sorted(new_set - old_set)),
                "exit": ",".join(sorted(old_set - new_set)),
            })

            if getattr(self.cfg, "verbose", False):
                print(f"{date_str} [REBAL] turnover={turn_for_log:.3%} cost={float(trade_cost):.4f} "
                      f"enter=[{','.join(sorted(new_set - old_set))}] exit=[{','.join(sorted(old_set - new_set))}]")

            # Quelle: new_w_dict (Gewichte), scores_dict, ranks_dict
            pos_rows = []
            for t, w in new_w_dict.items():
                pos_rows.append({
                    "ticker": t,
                    "weight": float(w),
                    "score": float(scores_dict.get(t, float("nan"))) if scores_dict else float("nan"),
                    "rank": int(ranks_dict.get(t, 0)) if ranks_dict else 0,
                })

            tmp = pd.DataFrame(pos_rows, columns=["ticker", "weight", "score", "rank"])
            # as_of-Spalte vorn einfügen
            tmp.insert(0, "as_of", _asof_str)
            tmp.insert(1, "execution_date", timing["execution_date"])

            # Sektoren zuordnen (falls secmap existiert)
            if secmap:
                tmp["sector"] = tmp["ticker"].map(secmap).fillna("UNKNOWN")
            else:
                tmp["sector"] = "UNKNOWN"

            # CASH sauber labeln
            tmp.loc[tmp["ticker"] == "CASH", "sector"] = "CASH"

            # optional schön sortieren (erst Gewicht, dann Rank)
            # tmp = tmp.sort_values(by=["weight", "rank"], ascending=[False, True], ignore_index=True)

            positions_log.append(tmp)

            # Debug-Ausgabe (self._dbg checkt verbose selbst)
            filt_stats = locals().get("filt_stats", {"gap": None, "under_sma": None})
            self._dbg(
                f"{d.date()} holdings={cur_holdings} turnover_eff={turn_for_log:.3f} "
                f"cost={trade_cost:.4f} eq={equity_val:.4f} filt={filt_stats}"
            )

            # --- Decision-Bundle (pro Stichtag) ---
            if getattr(self.cfg, "dump_decision_bundles", False):
                # As-of: wir sind im Rebalance-Loop -> d ist gesetzt
                _asof_ts = pd.Timestamp(d)

                # Helfer: Series -> dict[str -> float]
                def _series_to_dict(_s):
                    try:
                        return {str(k): float(v) for k, v in _s.astype(float).items()}
                    except Exception:
                        try:
                            return {str(k): float(v) for k, v in _s.items()}
                        except Exception:
                            return {}

                # Alte Gewichte als Series für das Bundle (vor dem Rebalance)
                try:
                    _old_ws_dict = _old_weights_snapshot if isinstance(_old_weights_snapshot, dict) else {}
                except NameError:
                    _old_ws_dict = {}
                old_sorted = pd.Series(_old_ws_dict, dtype=float)
                old_sorted = old_sorted.reindex(sorted(old_sorted.index)).fillna(0.0).sort_values(ascending=False)

                # finale Gewichte als sortierte Series fürs Bundle
                eff_new = cur_weights.sort_values(ascending=False)

                bundle = {
                    "run_id": getattr(self, "_run_id", None),
                    "as_of": _asof_ts.strftime("%Y-%m-%d"),
                    "top_k": int(self.cfg.top_k),
                    "buffer_k": int(self.cfg.buffer_k),
                    "max_per_sector": getattr(self.cfg, "max_per_sector", None),
                    "max_active_names": int(getattr(self.cfg, "max_active_names", 0) or 0),
                    "include_cash": bool(getattr(self.cfg, "include_cash", False)),
                    "params": {
                        "friction_eps": float(getattr(self.cfg, "friction_eps", 0.0) or 0.0),
                        "friction_eps_pct": float(getattr(self.cfg, "friction_eps_pct", 0.0) or 0.0),
                        "max_turnover_cap": float(getattr(self.cfg, "max_turnover_cap", 1.0)),
                        "weight_round_step": float(getattr(self.cfg, "weight_round_step", 0.0) or 0.0),
                    },
                    # diese Variablen sind an der Stelle vorhanden:
                    "old_weights": _series_to_dict(old_sorted),  # vor dem Rebalance
                    "new_weights": _series_to_dict(eff_new),  # finale Gewichte
                    "turnover_raw": raw_turnover,
                    "turnover_eff": turnover_eff,
                    "holdings": list(eff_new.sort_values(ascending=False).index),
                }

                _ddir = Path(getattr(self.cfg, "decisions_dir", "aktien_oop/decisions"))
                _ddir.mkdir(parents=True, exist_ok=True)
                _prefix = str(getattr(self.cfg, "decision_prefix", "BT"))
                _rid = getattr(self, "_run_id", None)
                _rid_str = _sanitize_for_fs(str(_rid)) if _rid else ""
                _ts = datetime.now().strftime("%y%m%d_%H%M%S")

                # Variante A (kurz): run_id falls vorhanden, sonst ts
                _core = f"{_rid}_{_ts}" if _rid else _ts
                # --- LOCKSTEP: BT-Parameter/Universe-Check (Trade-Zweig) ---
                _cfg = self.cfg
                _univ = list(self.tickers)
                _univ_sha = universe_hash(_univ)
                _asof_dbg = _asof_ts.strftime("%Y-%m-%d")

                print(
                    f"[LOCKSTEP][BT ] as_of={_asof_dbg} "
                    f"top_k={getattr(_cfg, 'top_k', None)} buffer_k={getattr(_cfg, 'buffer_k', None)} "
                    f"use_sector_limits={bool(getattr(_cfg, 'use_sector_limits', True))} "
                    f"max_per_sector={getattr(_cfg, 'max_per_sector', None)} "
                    f"score_days={int(score_days)} vol_days={int(vol_days)} adjusted={bool(adjusted)} "
                    f"universe_name={self.universe_name} universe_file={self.universe_file} "
                    f"universe_len={len(_univ)} universe_hash={_univ_sha}"
                )
                # --- /LOCKSTEP ---

                _bt_write_decision_bundle(
                    prefix=_prefix,
                    decisions_dir=str(_ddir),
                    as_of_str=_asof_ts.strftime("%Y-%m-%d"),
                    weights=_series_to_dict(eff_new),
                    ranks=(ranks_dict if isinstance(ranks_dict, dict) and ranks_dict else None),
                    scores=(scores_dict if isinstance(scores_dict, dict) and scores_dict else None),
                    vol=(vol_dict if isinstance(vol_dict, dict) and vol_dict else None),
                    run_id=_rid_str or None,
                    **timing,
                    top_k=int(self.cfg.top_k),
                    buffer_k=int(self.cfg.buffer_k),
                    max_per_sector=getattr(self.cfg, "max_per_sector", None),
                    max_active_names=int(getattr(self.cfg, "max_active_names", 0) or 0),
                    include_cash=bool(getattr(self.cfg, "include_cash", False)),
                    configuration_evidence=evidence_snapshot(self.cfg),
                    params={
                        "friction_eps": float(getattr(self.cfg, "friction_eps", 0.0) or 0.0),
                        "friction_eps_pct": float(getattr(self.cfg, "friction_eps_pct", 0.0) or 0.0),
                        "max_turnover_cap": float(getattr(self.cfg, "max_turnover_cap", 1.0)),
                        "weight_round_step": float(getattr(self.cfg, "weight_round_step", 0.0) or 0.0),
                    },
                    old_weights=_series_to_dict(old_sorted),
                    new_weights=_series_to_dict(eff_new),
                    turnover_raw=raw_turnover,
                    turnover_eff=turnover_eff,
                    turnover_d4=turnover_d4,
                    cost_d4_estimate=cost_d4_estimate,
                    cost_booked=trade_cost,
                    holdings=list(eff_new.sort_values(ascending=False).index),
                    universe_name=self.universe_name,
                    universe_file=self.universe_file,
                    universe_len=len(_univ),
                    universe_hash=_univ_sha,
                )

        mark_through(end_day)

        # === POST-LOOP: Equity/Benchmark/Summary/META (einmalig) ===
        # Equity-Kurve robust bauen (aus equity_rows)
        if equity_rows:
            eq_df = pd.DataFrame(equity_rows)
            eq_df["date"] = pd.to_datetime(eq_df["date"]).dt.tz_localize(None)
            eq_df = eq_df.sort_values("date").drop_duplicates("date")
            eq = eq_df.set_index("date")["equity"].astype(float)
        else:
            print("Keine Equity-Curve erzeugt (möglicherweise kein Rebalance-Intervall mit Daten).")
            return

        # Basismetriken (für Summary & META)
        total_return = float(eq.iloc[-1] - 1.0)
        days = max(1, (eq.index[-1] - eq.index[0]).days)
        cagr = float(eq.iloc[-1] ** (DAYS_PER_YEAR / days) - 1.0)
        port_rets = eq.pct_change().fillna(0.0)
        vol_ann = float(port_rets.std() * np.sqrt(TRADING_DAYS))
        sharpe = float((port_rets.mean() * TRADING_DAYS) / (vol_ann + EPS))
        mdd, dd_start, dd_end = calc_drawdown(eq)
        avg_turnover = float(np.mean([t["turnover"] for t in trades_log]) if trades_log else 0.0)
        avg_cost     = float(np.mean([t["trade_cost"] for t in trades_log]) if trades_log else 0.0)

        print(f"Total Return: {total_return:7.2%}   |  CAGR: {cagr:7.2%}")
        print(f"Volatility:   {vol_ann:6.2%} |  Sharpe(0%): {sharpe:4.2f}")
        print(f"Max DD:       {mdd:7.2%}   [{dd_start.date()} -> {dd_end.date()}]")
        print(f"Avg Turnover: {avg_turnover:6.2%} |  Avg Cost: {avg_cost:6.4f}")

        # CSVs (ggf. erneut/erstmalig) schreiben – einheitlich inkl. run_id
        _to_csv_with_runid(eq_path,  eq_df.set_index("date"), index=True,  run_id=getattr(self, "_run_id", None))
        position_columns = ["as_of", "execution_date", "ticker", "weight", "score", "rank", "sector"]
        positions = pd.concat(positions_log, ignore_index=True) if positions_log else pd.DataFrame(columns=position_columns)
        trade_columns = ["date", "signal_as_of", "decision_time", "execution_date", "execution_time",
                         "execution_status", "price_history_provenance", "binding_eligible",
                         "turnover", "trade_cost", "enter", "exit", "turnover_raw", "turnover_eff",
                         "turnover_d4", "cost_d4_estimate", "cost_booking_method"]
        _to_csv_with_runid(pos_path, positions, index=False, run_id=getattr(self, "_run_id", None))
        _to_csv_with_runid(trd_path, pd.DataFrame(trades_log, columns=trade_columns),
                           index=False, run_id=getattr(self, "_run_id", None))

        if self.cfg.legacy_exposure_diagnostics is not False:
            diagnostic = _legacy_diagnostic(self.cfg, start_day, end_day, end_exclusive, legacy_periods,
                                            offline=self.offline, horizon=horizon)
            diagnostic_path = Path(str(out_prefix) + "_legacy_exposure_diagnostic.json")
            diagnostic["run_id"] = getattr(self, "_run_id", None)
            try:
                diagnostic_path.write_text(json.dumps(diagnostic, indent=2, allow_nan=False), encoding="utf-8")
            except OSError as error:
                logging.warning("BT legacy diagnostic could not be written: %s", error)
                observe_runtime(self.cfg, "BT", legacy_diagnostics_status="write_failed",
                                legacy_diagnostics_issues=[quality_issue(
                                    "LEGACY_DIAGNOSTIC_OUTPUT_IO", end_day, "legacy_exposure_diagnostic")])
            else:
                observe_runtime(self.cfg, "BT", legacy_diagnostics_status=diagnostic["status"],
                                legacy_diagnostics_file=str(diagnostic_path),
                                legacy_diagnostics_issues=diagnostic["diagnostics"])

        def _bench_metrics(ticker: str, eq_series: pd.Series):
            """Optional performance comparison, separate from valuation and legacy inputs."""
            start = str(eq_series.index.min().date())
            end = str(eq_series.index.max().date())
            unavailable = {"series": pd.Series([], dtype=float), "total": None, "cagr": None,
                           "vol": None, "sharpe": None, "alpha": None, "corr": None, "rel_vol": None}
            if not isinstance(ticker, str) or not ticker.strip():
                return unavailable
            if self.offline:
                frame = offline_benchmarks[ticker]
            else:
                try:
                    frame = download_close([ticker], start=start, end=end,
                                           data_kind="benchmark", benchmark_symbol=ticker)
                    frame = validate_price_index(frame, end, "comparison_benchmark")
                except (DataQualityError, OSError):
                    return unavailable
            if ticker not in frame:
                return unavailable
            # Missing benchmark sessions can be carried forward for the comparison.
            # An invalid quoted price does not represent a usable observation.
            series = pd.to_numeric(frame[ticker], errors="coerce")
            if (frame[ticker].notna() & (~np.isfinite(series) | (series <= 0))).any():
                return unavailable
            if self.offline:
                # Align already validated native-calendar closes to the reporting grid.
                quotes = series.reindex(series.index.union(eq_series.index)).ffill().reindex(eq_series.index)
            else:
                quotes = series.reindex(eq_series.index)
            if pd.isna(quotes.iloc[0]) or quotes.count() < 2:
                return unavailable
            close = quotes.ffill()
            benchmark_eq = close / close.iloc[0]
            benchmark_returns = benchmark_eq.pct_change().fillna(0.0)
            benchmark_cagr = float(benchmark_eq.iloc[-1] ** (DAYS_PER_YEAR / days) - 1.0)
            vol = float(benchmark_returns.std() * np.sqrt(TRADING_DAYS))
            return {"series": benchmark_eq, "total": float(benchmark_eq.iloc[-1] - 1.0),
                    "cagr": benchmark_cagr, "vol": vol,
                    "sharpe": float(benchmark_returns.mean() * TRADING_DAYS / (vol + EPS)),
                    "alpha": cagr - benchmark_cagr,
                    "corr": float(np.corrcoef(port_rets, benchmark_returns)[0, 1]),
                    "rel_vol": float(port_rets.std() / (benchmark_returns.std() + EPS))}

        bm_ticker = self.cfg.benchmark
        bm1 = _bench_metrics(bm_ticker, eq)
        bm_eq = bm1["series"].rename(f"BM1_{bm_ticker}" if isinstance(bm_ticker, str) else "BM1_unavailable")
        bm_path = Path(str(out_prefix) + "_benchmark.csv")
        _to_csv_with_runid(bm_path, pd.concat([eq, bm_eq], axis=1), index=True,
                           run_id=getattr(self, "_run_id", None))

        # Optionaler BM2
        bm2_label = str(getattr(self.cfg, "benchmark2", "") or "").strip()
        bm2_enabled = bool(bm2_label) or bool(getattr(self.cfg, "dual_benchmark", False))
        self._dbg(f"[BM] dual_benchmark={getattr(self.cfg,'dual_benchmark',False)} bm1={bm_ticker} bm2='{bm2_label}' -> bm2_enabled={bm2_enabled}")

        bm2 = _bench_metrics(bm2_label, eq) if bm2_enabled and bm2_label else None

        def _comparison_lines(label, prefix, ticker, metrics):
            lines = [f"{label}: {ticker}"]
            if metrics["total"] is None:
                return lines + ["Comparison unavailable"]
            relation_prefix = "BM2 " if prefix == "BM2" else ""
            return lines + [
                f"{prefix} Total Ret: {metrics['total']:7.2%} | {prefix} CAGR: {metrics['cagr']:7.2%}",
                f"{prefix} Volatility: {metrics['vol']:6.2%} | {prefix} Sharpe(0%): {metrics['sharpe']:4.2f}",
                f"{relation_prefix}Alpha (ann.): {metrics['alpha']:7.2%} | Corr(EQ,BM): {metrics['corr']:4.2f}",
                f"{relation_prefix}Rel. Vol (Port/BM): {metrics['rel_vol']:4.2f}x",
            ]

        bm_label = bm_ticker if isinstance(bm_ticker, str) and bm_ticker.strip() else "unavailable"
        comparison_lines = _comparison_lines("Benchmark", "BM", bm_label, bm1)
        if bm2 is not None:
            comparison_lines += _comparison_lines("Benchmark 2", "BM2", bm2_label, bm2)
        print("\n".join(comparison_lines))
        summary_lines = [
            f"Total Return: {total_return:7.2%}   |  CAGR: {cagr:7.2%}",
            f"Volatility:   {vol_ann:6.2%} |  Sharpe(0%): {sharpe:4.2f}",
            f"Max DD:       {mdd:7.2%}   [{dd_start.date()} -> {dd_end.date()}]",
            f"Avg Turnover: {avg_turnover:6.2%} |  Avg Cost: {avg_cost:6.4f}",
            "Costs use the legacy capped-turnover model. D4 estimates are reported separately.",
            "",
            *comparison_lines,
        ]
        summary_lines += [
            f"Equity Curve: {eq_path}",
            f"Positions:    {pos_path}",
            f"Trades:       {trd_path}",
            f"Benchmark CSV:{bm_path}",
        ]
        txt = "\n".join(summary_lines)
        if hasattr(self, "_run_id"):
            txt = f"# run_id={self._run_id}\n" + txt
        Path(summ_path).write_text(txt, encoding="utf-8")

        # META am Ende (konsolidiert)
        try:
            if hasattr(self, "_meta_path") and self._meta_path:
                iso_end, _ = _now_local_str("Europe/Berlin")
                end_meta = {
                    "finished_at": iso_end,
                    "summary": {
                        "total_return": float(total_return),
                        "cagr": float(cagr),
                        "volatility": float(vol_ann),
                        "sharpe": float(sharpe),
                        "max_drawdown": float(mdd),
                        "max_drawdown_start": str(dd_start),
                        "max_drawdown_end": str(dd_end),
                        "avg_turnover": float(avg_turnover),
                        "avg_cost": float(avg_cost),
                        "bm_total": bm1["total"],
                        "bm_cagr": bm1["cagr"],
                        "bm_volatility": bm1["vol"],
                        "bm_sharpe": bm1["sharpe"],
                        **({
                            "bm2_total": bm2["total"],
                            "bm2_cagr": bm2["cagr"],
                            "bm2_volatility": bm2["vol"],
                            "bm2_sharpe": bm2["sharpe"],
                        } if bm2 is not None else {}),
                    },
                }
                p = Path(self._meta_path)
                base = json.loads(p.read_text(encoding="utf-8"))
                base.update(end_meta)
                _dump_run_meta(p, base)
                print(f"[META] updated {p}")
        except Exception as e:
            print(f"[META] update failed: {e}")
        # === /POST-LOOP ===
        # Params-Snapshot (einmalig, Post-Loop)
        Path(str(out_prefix) + "_params.json").write_text(
            json.dumps(plain(vars(self.cfg)), indent=2, default=str), encoding="utf-8"
        )

        # Kurze Abschlussmeldung mit Pfaden
        print(f"Equity:   {eq_path}")
        print(f"Positions:{pos_path}")
        print(f"Trades:   {trd_path}")
        print(f"Bench:    {bm_path}")
        print(f"Summary:  {summ_path}")


def _normalize_price_columns(df: pd.DataFrame) -> pd.DataFrame:
    """
    Bringt yfinance-Frames sicher auf Single-Level-Spalten mit Tickernamen.
    Bevorzugt 'Adj Close', sonst 'Close'. Entfernt ggf. übrige Level.
    """
    if isinstance(df.columns, pd.MultiIndex):
        # 1) Versuche, eine Ebene 'Adj Close' oder 'Close' zu picken – egal auf welchem Level
        picked = False
        for lvl in range(df.columns.nlevels):
            vals = df.columns.get_level_values(lvl)
            if "Adj Close" in vals:
                df = df.xs("Adj Close", axis=1, level=lvl, drop_level=True)
                picked = True
                break
            if "Close" in vals:
                df = df.xs("Close", axis=1, level=lvl, drop_level=True)
                picked = True
                break
        # 2) Falls immer noch MultiIndex (z. B. ('Ticker','something')), letzte Ebene als Ticker behalten
        if isinstance(df.columns, pd.MultiIndex):
            # nimm die letzte Ebene als Spalten (Tickerebene) und drople die anderen
            keep_level = df.columns.nlevels - 1
            drop_levels = [i for i in range(df.columns.nlevels) if i != keep_level]
            df = df.droplevel(drop_levels, axis=1)
    # Duplicate identities are ambiguous and must not be silently collapsed.
    df.columns = df.columns.astype(str)
    if df.columns.has_duplicates:
        raise DataQualityError([quality_issue("DUPLICATE_PRICE_COLUMN", "", "backtest_prices")])
    return df

def _now_local_str(tz_name: str = "Europe/Berlin"):
    """Returns (iso_string, run_id_string) in local tz if available."""
    if ZoneInfo is not None:
        tz = ZoneInfo(tz_name)
        now = datetime.now(tz)
        iso = now.strftime("%Y-%m-%d %H:%M:%S%z")
    else:
        now = datetime.now()
        iso = now.strftime("%Y-%m-%d %H:%M:%S")
    run_id = now.strftime("%Y%m%d_%H%M%S")
    return iso, run_id

def _to_jsonable(obj):
    """Make dataclass / numpy / pandas types JSON-serializable."""
    if is_dataclass(obj):
        return {k: _to_jsonable(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {str(k): _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_to_jsonable(v) for v in obj]
    # pandas / numpy fallbacks
    try:
        import numpy as np
        if isinstance(obj, (np.integer,)):
            return int(obj)
        if isinstance(obj, (np.floating,)):
            return float(obj)
        if isinstance(obj, (np.bool_,)):
            return bool(obj)
        if obj is np.nan:
            return None
    except Exception:
        pass
    try:
        if isinstance(obj, (pd.Timestamp,)):
            return obj.isoformat()
        if isinstance(obj, (pd.Series,)):
            return obj.astype(float).to_dict()
        if isinstance(obj, (pd.Index,)):
            return obj.astype(str).tolist()
        if isinstance(obj, (pd.DataFrame,)):
            return obj.to_dict(orient="list")
    except Exception:
        pass
    return obj

def _dump_run_meta(path: Path, meta: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _cash_daily_return(annual: float) -> float:
    a = float(annual)
    return (1.0 + a) ** (1.0 / TRADING_DAYS) - 1.0 if a > 0.0 else 0.0


# ---------------------------------------
# Config laden
# ---------------------------------------
def _load_toml(path: str, *, trace=None) -> dict:
    if not path:
        return {}
    if tomllib is None:
        raise RuntimeError("tomllib nicht verfügbar (Python < 3.11). Bitte Python 3.11+ nutzen oder per CLI-Flags konfigurieren.")
    with open(path, "rb") as f:
        content = f.read()
    values = tomllib.loads(content.decode("utf-8"))
    if trace is not None:
        trace.append(source_record(path, content, values))
    return values


def _coalesce(*vals):
    for v in vals:
        if v is not None:
            return v
    return None

def _first_not_none(*vals):
    """Gibt den ersten Wert zurück, der nicht None ist (ansonsten None)."""
    for v in vals:
        if v is not None:
            return v
    return None

def _build_cfg_from_config_and_cli(a: argparse.Namespace) -> BTConfig:
    config_sources = []
    cfg_toml = _load_toml(a.config, trace=config_sources) if a.config else {}

    # --- Fenster aus [windows] lesen, falls vorhanden ---
    win = cfg_toml.get("windows") or {}
    if isinstance(win, dict):
        win_score_days = win.get("score_days")
        win_vol_days = win.get("vol_days")
    else:
        win_score_days = getattr(win, "score_days", None)
        win_vol_days = getattr(win, "vol_days", None)

    # CLI-False (store_true default) nicht TOML überstimmen lassen:
    cli_dual = getattr(a, "dual_benchmark", None)
    if cli_dual is False:  # Flag nicht gesetzt → wie "None" behandeln
        cli_dual = None

    # --- Normalize benchmark keys from CLI/TOML (accept - and _ variants) ---
    bm_primary = _first_not_none(
        getattr(a, "benchmark", None),
        getattr(a, "benchmark_ticker", None),
        cfg_toml.get("benchmark"),
        cfg_toml.get("benchmark_ticker"),
        cfg_toml.get("benchmark-ticker"),
        "SXR8.DE",
    )

    bm_dual = _first_not_none(
        cli_dual,
        cfg_toml.get("dual_benchmark"),
        cfg_toml.get("dual-benchmark"),
        False,
    )

    bm_secondary = _first_not_none(
        getattr(a, "benchmark2", None),
        cfg_toml.get("benchmark2"),
        cfg_toml.get("benchmark_2"),
        cfg_toml.get("benchmark-2"),
        "",
    )

    cli_dump = getattr(a, "dump_decisions", None)
    if cli_dump is False:  # Flag nicht gesetzt → wie None behandeln
        cli_dump = None

    dump_bundles = _first_not_none(
        getattr(a, "dump_decisions", None),
        cfg_toml.get("dump_decision_bundles"),
        cfg_toml.get("dump-decisions"),
        False,
    )
    dump_selection = _first_not_none(
        getattr(a, "dump_selection", None),
        cfg_toml.get("dump_selection"),
        cfg_toml.get("dump-selection"),
        False,
    )
    dump_weights = _first_not_none(
        getattr(a, "dump_weights", None),
        cfg_toml.get("dump_weights"),
        cfg_toml.get("dump-weights"),
        False,
    )
    dec_dir = _first_not_none(
        getattr(a, "decisions_dir", None),
        cfg_toml.get("decisions_dir"),
        cfg_toml.get("decisions-dir"),
        "aktien_oop/decisions",
    )

    regime_cfg = cfg_toml.get("regime") or {}
    limits_cfg = cfg_toml.get("limits") or {}
    universe_cfg = cfg_toml.get("universe") or {}
    rebalance_cfg = cfg_toml.get("rebalance") or {}

    raw = (
            regime_cfg.get("regime_below_action")
            or regime_cfg.get("regime-below-action")
            or "HOLD"
    )
    act = str(raw).strip().upper()
    if act not in ("HOLD", "SELL"):
        act = "HOLD"

    cfg = BTConfig(
        tickers_file     = _coalesce(a.tickers,           universe_cfg.get("tickers_file"), cfg_toml.get("tickers_file"), "aktien_oop/sp500_tickers.txt"),
        sector_meta      = _coalesce(a.sector_meta,       universe_cfg.get("meta_file"), cfg_toml.get("meta_file"), cfg_toml.get("sector_meta"), None),
        save_dir         = _coalesce(a.save_dir,          cfg_toml.get("save_dir"),       "aktien_oop"),

        start            = _coalesce(a.start,             cfg_toml.get("start"),          "2018-01-01"),
        end              = _coalesce(a.end,               cfg_toml.get("end"),            "2025-08-16"),
        frequency        = _coalesce(a.frequency, rebalance_cfg.get("frequency"), cfg_toml.get("frequency"), "monthly"),

        # as_of=_coalesce(a.start, cfg_toml.get("as_of"), None),
        as_of=_coalesce(getattr(a, "as_of", None), cfg_toml.get("as_of"), None),

        top_k            = _coalesce(a.top_k,             cfg_toml.get("top_k"),          8),
        buffer_k         = _coalesce(a.buffer_k,          cfg_toml.get("buffer_k"),       2),
        use_sector_limits=bool(_coalesce(
            getattr(a, "use_sector_limits", None),
            (limits_cfg.get("use_sector_limits") if isinstance(limits_cfg, dict) else getattr(limits_cfg, "use_sector_limits", None)),
            cfg_toml.get("use_sector_limits"),
            True,
        )),
        max_per_sector   = _coalesce(
            a.max_per_sector,
            (limits_cfg.get("max_per_sector") if isinstance(limits_cfg, dict) else getattr(limits_cfg, "max_per_sector", None)),
            cfg_toml.get("max_per_sector"),
            None,
        ),
        cost_bps         = _coalesce(a.cost_bps,          cfg_toml.get("cost_bps"),       10.0),
        slippage_bps     = _coalesce(a.slippage_bps,      cfg_toml.get("slippage_bps"),   5.0),
        min_history_days = _coalesce(a.min_history_days,  cfg_toml.get("min_history_days"), 260),

        use_equal_weight=_coalesce(a.use_equal_weight if a.use_equal_weight else None, cfg_toml.get("use_equal_weight"), False),
        gap_filter=float(_coalesce(
            getattr(a, "gap_filter", None),
            (limits_cfg.get("gap_filter") if isinstance(limits_cfg, dict) else getattr(limits_cfg, "gap_filter", None)),
            cfg_toml.get("gap_filter"),
            0.0,
        ) or 0.0),
        friction_eps=_coalesce(
            a.friction_eps,
            (limits_cfg.get("friction_eps") if isinstance(limits_cfg, dict) else getattr(limits_cfg, "friction_eps", None)),
            cfg_toml.get("friction_eps"),
            0.0,
        ),
        friction_eps_pct=_coalesce(
            getattr(a, "friction_eps_pct", None),
            cfg_toml.get("friction_eps_pct"),
            0.0
        ),
        weight_round_step=_coalesce(
            getattr(a, "weight_round_step", None),
            (limits_cfg.get("weight_round_step") if isinstance(limits_cfg, dict) else getattr(limits_cfg, "weight_round_step", None)),
            cfg_toml.get("weight_round_step"), 0.0),
        max_turnover_cap=_coalesce(getattr(a, "max_turnover_cap", None), cfg_toml.get("max_turnover_cap"), 0.0),
        rebalance_every_n=_coalesce(getattr(a, "rebalance_every_n", None),
                                     rebalance_cfg.get("rebalance_every_n"), cfg_toml.get("rebalance_every_n"), 1),
        # --- Normalize benchmark keys from CLI/TOML (accept - and _ variants) ---
        benchmark=bm_primary,
        benchmark_ticker=bm_primary,  # (nur setzen, wenn das Feld in BTConfig existiert)
        dual_benchmark=bool(bm_dual),
        benchmark2=bm_secondary,
        price_package=getattr(a, "price_package", None),
        dataset_id=getattr(a, "dataset_id", None),
        dump_decision_bundles=bool(dump_bundles),
        dump_selection=bool(dump_selection),
        dump_weights=bool(dump_weights),
        decisions_dir=str(dec_dir),

        min_position_weight=_coalesce(
            getattr(a, "min_position_weight", None),
            (limits_cfg.get("min_position_weight") if isinstance(limits_cfg, dict) else getattr(limits_cfg, "min_position_weight", None)),
            cfg_toml.get("min_position_weight"), 0.0),

        max_active_names=_coalesce(
            getattr(a, "max_active_names", None),
            (limits_cfg.get("max_active_names") if isinstance(limits_cfg, dict) else getattr(limits_cfg, "max_active_names", None)),
            cfg_toml.get("max_active_names", cfg_toml.get("names_limit")), 0),

        # NEU: Fenster-Werte aus [windows] oder Root
        score_days=_coalesce(getattr(a, "score_days", None),
                             win_score_days,
                             cfg_toml.get("score_days"),
                             252),
        vol_days=_coalesce(getattr(a, "vol_days", None),
                           win_vol_days,
                           cfg_toml.get("vol_days"),
                           63),

        # Regime
        require_above_sma=_coalesce(getattr(regime_cfg, "require_above_sma", None), regime_cfg.get("require_above_sma"), False),
        regime_below_action=act,
        regime_sma_days=_coalesce(
            getattr(regime_cfg, "regime_sma_days", None),
            regime_cfg.get("regime_sma_days"),
            200
        ),
        regime_exposure_low=_coalesce(
            getattr(a, "regime_exposure_low", None),
            cfg_toml.get("regime_exposure_low"),
            0.50
        ),

        legacy_exposure_diagnostics=_coalesce(
            getattr(a, "legacy_exposure_diagnostics", None),
            cfg_toml.get("legacy_exposure_diagnostics"),
            False
        ),
        # Vol-Targeting
        vol_target_ann=_coalesce(
            getattr(a, "vol_target_ann", None),
            cfg_toml.get("vol_target_ann"),
            None
        ),
        vol_lookback_days=_coalesce(
            getattr(a, "vol_lookback_days", None),
            cfg_toml.get("vol_lookback_days"),
            20
        ),
        include_cash=_coalesce(
            getattr(a, "include_cash", None),
            (limits_cfg.get("include_cash") if isinstance(limits_cfg, dict) else getattr(limits_cfg, "include_cash", None)),
            cfg_toml.get("include_cash"),
            False
        ),
        cash_yield_annual=_coalesce(getattr(a, "cash_yield_annual", None),
                                    cfg_toml.get("cash_yield_annual"), 0.0),

        verbose=_coalesce(a.verbose if a.verbose else None, cfg_toml.get("verbose"), False),
        universe_name=str(universe_cfg.get("name", cfg_toml.get("universe_name", "sp500")) or "sp500"),
    )


    return attach_evidence(cfg, "BT", cfg_toml, a, config_sources)


# ---------------------------------------
# CLI
# ---------------------------------------
def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Momentum Backtester")
    add_price_package_arguments(ap)
    ap.add_argument("--config", help="TOML-Konfigdatei (z. B. aktien_oop/backtest_config.toml)")

    ap.add_argument("--tickers")
    ap.add_argument("--sector-meta")
    ap.add_argument("--save-dir")

    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--frequency", choices=["monthly", "weekly"])

    ap.add_argument("--top-k", type=int)
    ap.add_argument("--buffer-k", type=int)
    ap.add_argument("--use-sector-limits", dest="use_sector_limits", action="store_true", default=None)
    ap.add_argument("--no-sector-limits", dest="use_sector_limits", action="store_false", default=None)
    ap.add_argument("--max-per-sector", type=int)
    ap.add_argument("--cost-bps", type=float)
    ap.add_argument("--slippage-bps", type=float)
    ap.add_argument("--min-history-days", type=int)

    ap.add_argument("--use-equal-weight", action="store_true", default=None)
    ap.add_argument("--gap-filter", type=float)
    ap.add_argument("--friction-eps", type=float)
    ap.add_argument("--friction-eps-pct", type=float)
    ap.add_argument("--weight-round-step", type=float)
    ap.add_argument("--max-turnover-cap", type=float)
    ap.add_argument("--rebalance-every-n", type=int)

    ap.add_argument("--benchmark", type=str)
    ap.add_argument("--benchmark-ticker", type=str)  # Alias
    ap.add_argument("--dual-benchmark", action="store_true", default=None)
    ap.add_argument("--benchmark2", type=str)

    ap.add_argument("--regime-use-filter", action="store_true")
    ap.add_argument("--regime-sma-days", type=int)
    ap.add_argument("--regime-exposure-low", type=float, help="Legacy diagnostic only")
    ap.add_argument("--legacy-exposure-diagnostics", action=argparse.BooleanOptionalAction, default=None,
                    help="Write a separate historical scaling diagnostic (backtest only)")

    ap.add_argument("--vol-target-ann", type=float)  # None = aus
    ap.add_argument("--vol-lookback-days", type=int)

    ap.add_argument("--include-cash", action="store_true", default=None)
    ap.add_argument("--cash-yield-annual", type=float)

    ap.add_argument("--dump-decisions", action="store_true", default=None)
    ap.add_argument("--decisions-dir", type=str)

    ap.add_argument("--verbose", action="store_true", default=None)
    return ap.parse_args()


def main(*, start_in_cash: bool = False):
    args = parse_args()
    cfg = _build_cfg_from_config_and_cli(args)
    print(f"[CFG] benchmark={cfg.benchmark} dual_benchmark={cfg.dual_benchmark} benchmark2={cfg.benchmark2}")
    print(f"[CFG] dump_decision_bundles={cfg.dump_decision_bundles} decisions_dir={cfg.decisions_dir}")
    print(f"[CFG] universe_name={cfg.universe_name} universe_file={cfg.tickers_file}")

    # --- Run meta (global) ---
    iso, run_id = _now_local_str("Europe/Berlin")
    if offline_requested(cfg):
        bt = Backtester(cfg, start_in_cash=start_in_cash)
        bt._run_id = run_id
        bt.run()
        return
    if start_in_cash:
        raise ValueError("Explicit cash start requires a pinned offline package")
    out_dir = Path("aktien_oop")
    meta_path = out_dir / f"bt_meta_{run_id}.json"
    meta = {
        "run_id": run_id,
        "started_at": iso,
        "tz": "Europe/Berlin",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "hostname": socket.gethostname(),
        "user": getpass.getuser(),
        "argv": sys.argv,
        "cfg": plain(_to_jsonable(cfg)),
    }
    _dump_run_meta(meta_path, meta)
    print(f"[META] wrote {meta_path}")

    # --- Backtest ---
    bt = Backtester(cfg)
    bt._meta_path = meta_path  # für Endzeit/Ergebnis-Update
    bt._run_id = run_id        # optional nutzbar für Dateinamen
    bt.run()



if __name__ == "__main__":
    main()
