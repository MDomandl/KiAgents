# runner.py
from __future__ import annotations

import dataclasses
from typing import List, Dict
import itertools

import datetime
import numpy as np
import pandas as pd
from pathlib import Path
from aktien_oop.core_calc import CalcParams, calculate_portfolio, slice_to_window, _rank_desc_stable
from .core_calc import (DataQualityError, quality_issue, validate_price_index, validate_prices,
                        require_confirmed_regime, write_quality_failure, sector_mapping, trading_calendar,
                        prices_through, trade_number, validate_trade_weights, weight_turnover,
                        complete_weight_budget, legacy_capped_turnover, full_budget_turnover,
                        transaction_cost_rate)

import logging
import json
from json import dumps
from dataclasses import asdict
from .config import Config, normalize_ticker, setup_logging
from .configuration_evidence import observe_runtime, evidence_snapshot
from .qualified_closes import QualifiedAccountingObservation
from .data_client import DataClient
from .offline_prices import OfflinePrices, offline_requested
from .engine import SignalEngine
from .store import PortfolioStore, PositionSnapshot
from .rebalance import (
    Rebalancer, TRADING_VENUE, cadence_period, daily_bar_available_at, latest_complete_session,
    observation_day, observation_time, rebalance_time, scheduled_signal_days,
    validate_execution_prices, validate_trading_symbols, write_pending_timing,
)
from .universe import load_tickers as load_universe_tickers, universe_hash

def _json_default(obj):
    """
    Helper für json.dumps: wandelt Timestamp/Datum in Strings um.
    Alles andere lässt er bewusst knallen, damit wir Fehler sehen.
    """
    if isinstance(obj, (pd.Timestamp, datetime.datetime, datetime.date)):
        return obj.isoformat()
    return str(obj)  # fallback: notfalls als String

# --- Kleine Helper-Funktion für JSON-kompatible Dicts -----------------------
def _series_to_dict(s):
    """
    Wandelt eine pandas.Series (oder bereits ein dict) in ein
    JSON-freundliches Dict[str, float] um. None bleibt None.
    """
    if s is None:
        return None

    # schon ein dict -> direkt zurück
    if isinstance(s, dict):
        return s

    try:
        import pandas as pd  # zur Sicherheit, ist aber oben meist schon importiert
    except ImportError:
        # Falls pandas nicht verfügbar ist, einfach normal casten
        return {str(k): float(v) for k, v in dict(s).items()}

    if isinstance(s, pd.Series):
        s = s.dropna()
        return {str(k): float(v) for k, v in s.items()}

    # Fallback: alles, was sich wie ein Mapping/Iterable verhält
    return {str(k): float(v) for k, v in dict(s).items()}


def _is_first_run(previous_snapshot: PositionSnapshot | None) -> bool:
    return previous_snapshot is None


def _classify_friction_action(prev_weight: float, target_weight: float, friction_eps: float) -> str:
    if friction_eps > 0.0 and abs(target_weight - prev_weight) < friction_eps:
        return "suppressed_exact"
    if prev_weight <= 0.0 and target_weight > 0.0:
        return "enter_applied_exact"
    if prev_weight > 0.0 and target_weight <= 0.0:
        return "exit_applied_exact"
    if abs(target_weight - prev_weight) <= 1e-12:
        return "unchanged_exact"
    return "reweighted_exact"


def _write_runner_friction_debug(
    *,
    debug_dir: Path,
    as_of_str: str,
    prev_weights: dict[str, float],
    final_weights: dict[str, float],
    friction_eps: float,
    friction_weights: tuple[dict[str, float], dict[str, float]] | None = None,
    dump_directory: Path | None = None,
) -> None:
    dump_path = (dump_directory or Path("aktien_oop/dumps")) / f"weights_RUN_{as_of_str}.csv"

    target_weights: dict[str, float] = {}
    after_friction_weights: dict[str, float] = {}
    if friction_weights is not None:
        target_weights, after_friction_weights = friction_weights
    elif dump_path.exists():
        df_dump = pd.read_csv(dump_path)
        for row in df_dump.to_dict(orient="records"):
            ticker = str(row.get("ticker", "")).strip()
            if not ticker:
                continue
            target_weights[ticker] = float(row.get("weight_after_round", 0.0) or 0.0)
            after_friction_weights[ticker] = float(row.get("weight_final", 0.0) or 0.0)
    else:
        target_weights = {str(k): float(v) for k, v in final_weights.items()}
        after_friction_weights = {str(k): float(v) for k, v in final_weights.items()}

    tickers = sorted(set(prev_weights) | set(target_weights) | set(after_friction_weights) | set(final_weights))
    rows = []
    for ticker in tickers:
        prev_weight = float(prev_weights.get(ticker, 0.0) or 0.0)
        target_weight = float(target_weights.get(ticker, 0.0) or 0.0)
        weight_after_friction = float(after_friction_weights.get(ticker, 0.0) or 0.0)
        final_weight = float(final_weights.get(ticker, 0.0) or 0.0)
        rows.append({
            "ticker": ticker,
            "prev_weight": prev_weight,
            "target_weight_before_friction": target_weight,
            "abs_delta": abs(target_weight - prev_weight),
            "effective_friction_eps": float(friction_eps or 0.0),
            "friction_action": _classify_friction_action(
                prev_weight, target_weight, friction_eps if prev_weights else 0.0
            ),
            "weight_after_friction": weight_after_friction,
            "final_weight": final_weight,
        })

    pd.DataFrame(
        rows,
        columns=[
            "ticker",
            "prev_weight",
            "target_weight_before_friction",
            "abs_delta",
            "effective_friction_eps",
            "friction_action",
            "weight_after_friction",
            "final_weight",
        ],
    ).to_csv(debug_dir / f"RUN_friction_{as_of_str}.csv", index=False)


@dataclasses.dataclass(frozen=True)
class RunCfgNormalized:
    # Kern-Infos
    as_of: pd.Timestamp
    period: str              # z.B. "400d"

    # Scoring / Volatilität
    score_days: int
    vol_days: int | None     # None = keine Vol-Berechnung

    # Selektion / Buffer
    top_k: int
    buffer_k: int

    # Sektor-Limits
    use_sector_limits: bool
    max_per_sector: int | None
    max_active_names: int

    # Cash / Reibung / Rundung
    eps: float               # absolute Friction (z.B. 0.0)
    eps_pct: float           # prozentuale Friction (z.B. 0.0)
    cap: float               # Turnover-Cap (0.0 = aus)
    round_step: float        # Rundungsschritt für Gewichte
    cost_bps: float          # z.B. 0.0 oder 5.0
    slippage_bps: float      # z.B. 0.0 oder 0.0

    # Kurs-Daten
    adjusted: bool

    # Runner-Output
    decisions_dir: str | None
    decision_prefix: str | None
    dump_decision_bundles: bool

    # Sonstiges
    rebalance: str           # "monthly", "weekly", ...
    max_lookback_days: int | None

class Runner:
    offline: OfflinePrices | None = None

    @staticmethod
    def _observe_qualified_accounting(fixture: QualifiedAccountingObservation):
        """Observe one approved BRK-B fixture session and optionally confirm its plan."""
        from .portfolio_accounting import book_rebalance, validate_model_observation_time, value_at_close
        from .qualified_closes import load_qualified_model_closes
        from .rebalance import daily_bar_available_at

        plan = fixture.plan
        session = fixture.session
        observed_at = validate_model_observation_time(fixture.observed_at, session)
        if plan is not None and plan.event_id[1] != session:
            raise ValueError("The plan must execute on the observed session")
        if plan is not None and observed_at < daily_bar_available_at(session):
            return book_rebalance(fixture.state, plan, None, observed_at, fixture.costs)
        history = load_qualified_model_closes(fixture.manifest, "BRK-B", start=session, end=session)
        close, = history.closes
        if plan is None:
            mark = value_at_close(fixture.state, close, observed_at, fixture.costs)
            return history.dataset_id, fixture.state, mark, None
        booking = book_rebalance(fixture.state, plan, close, observed_at, fixture.costs)
        return history.dataset_id, booking.state, booking.after, booking

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.offline = OfflinePrices(cfg, "RUN") if offline_requested(cfg) else None
        universe = getattr(cfg, "universe", None)
        self.universe_name = str(getattr(universe, "name", "sp500") or "sp500")
        self.universe_file = Path(getattr(universe, "tickers_file", cfg.tickers_file))
        self.universe_meta_file = Path(getattr(universe, "meta_file", cfg.sector_meta_file))
        object.__setattr__(self.cfg, "tickers_file", self.universe_file)
        object.__setattr__(self.cfg, "sector_meta_file", self.universe_meta_file)
        self.data = self.offline if self.offline else DataClient(cfg)
        self.engine = SignalEngine(cfg, self.data)
        if not self.offline:
            self._open_store(cfg.save_dir)
        # Eindeutige ID pro Runner-Lauf (für Dateinamen)
        self.run_id = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S")

    def _open_store(self, directory):
        self.store = PortfolioStore(directory)
        self.rebalancer = Rebalancer(self.store, self.cfg.top_k, self.cfg.buffer_k, self.cfg.force_rebalance)

    # ---------------------------
    # Helpers
    # ---------------------------
    # --- Decision-Bundle Helpers ---
    @staticmethod
    def _weights_from_positions(df: pd.DataFrame | None, as_of: str | None = None) -> dict[str, float]:
        if df is None or df.empty:
            return {}

        d: dict[str, float] = {}
        seen: set[str] = set()
        has_weights = "weight" in df and df["weight"].notna().any()
        for _, r in df.iterrows():
            raw_ticker = r.get("ticker")
            ticker = raw_ticker.strip() if isinstance(raw_ticker, str) else ""
            canonical = normalize_ticker(ticker)
            if not canonical or canonical in seen:
                raise DataQualityError([quality_issue("INVALID_SNAPSHOT_TICKER", as_of, "positions",
                                                       ticker=ticker or None, field="ticker")])
            seen.add(canonical)
            validate_trading_symbols((ticker,), as_of)
            # A complete legacy snapshot can have only allocation_pct, even
            # when newer snapshots in the same CSV added a weight column.
            field = "weight" if has_weights else "allocation_pct"
            raw = r.get(field)
            if not has_weights:
                try:
                    raw = float(raw) / 100.0 if not isinstance(raw, (bool, np.bool_)) else raw
                except (TypeError, ValueError, OverflowError):
                    pass
            weight = trade_number(raw, as_of, field, ticker=ticker)
            if weight > 0.0:
                d[canonical] = weight
        if has_weights and not complete_weight_budget(d):
            raise DataQualityError([quality_issue("INVALID_SNAPSHOT_BUDGET", as_of, "positions", field="weight")])
        return d

    def _previous_snapshot_for_signal(self, signal_day: pd.Timestamp) -> PositionSnapshot | None:
        snapshot = self.store.load_positions_snapshot_before(signal_day + pd.Timedelta(days=1))
        if (snapshot is not None and snapshot.as_of == signal_day
                and (snapshot.signal_as_of is None or snapshot.signal_as_of >= signal_day)):
            return self.store.load_positions_snapshot_before(signal_day)
        return snapshot

    def _read_execution_proposal(self, path: Path, signal_day: pd.Timestamp) -> dict | None:
        proposal = json.loads(path.read_text(encoding="utf-8"))
        known_start = proposal.get("previous_state_known")
        if known_start is None:
            # Older pending files did not explicitly distinguish unknown from Flat.
            runtime = proposal.get("configuration_evidence", {}).get("runtime", {})
            if "previous_snapshot" in runtime:
                known_start = runtime["previous_snapshot"] is not None
            else:
                known_start = (bool(proposal.get("old_weights"))
                               or self._previous_snapshot_for_signal(signal_day) is not None)
        return proposal if known_start else None

    def _write_decision_bundle(self, as_of_raw, old_w, new_w, *, regime=None, turnover_raw=None,
                               turnover_eff=None, turnover_d4=None, cost_d4_estimate=None,
                               first_run_no_prev_state=False, timing=None) -> None:

        """
        Schreibt das Runner-Decision-Bundle als JSON.
        Stellt sicher, dass:
          - as_of in der JSON = 'YYYY-MM-DD'
          - Dateiname keine ungültigen Zeichen (Windows) enthält.
        """
        prefix = getattr(self.cfg, "decision_prefix", "RUN")
        ddir = Path(getattr(self.cfg, "decisions_dir", "aktien_oop/decisions"))
        ddir.mkdir(parents=True, exist_ok=True)

        # 1) as_of normalisieren → immer YYYY-MM-DD
        try:
            as_of_ts = pd.Timestamp(as_of_raw)
            as_of_str = as_of_ts.strftime("%Y-%m-%d")
        except Exception:
            # Fallback, falls wirklich etwas Exotisches reinkommt
            as_of_str = str(as_of_raw)
            as_of_str = (
                as_of_str.replace(" ", "_")
                .replace(":", "-")
                .replace("/", "-")
            )

        # 2) Laufzeit-Stamp für eindeutige Dateinamen
        run_ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        tickers = self.load_tickers()

        # 3) Bundle aufbauen – as_of als Datum-String
        bundle = {
            "configuration_evidence": evidence_snapshot(self.cfg),
            "kind": "RUN",
            "run_id": f"{prefix}_{run_ts}",
            "as_of": as_of_str,
            "old_weights": _series_to_dict(old_w),
            "new_weights": _series_to_dict(new_w),
            "turnover_raw": float(turnover_raw) if turnover_raw is not None else None,
            "turnover_eff": float(turnover_eff) if turnover_eff is not None else None,
            "turnover_d4": turnover_d4,
            "cost_d4_estimate": cost_d4_estimate,
            "cost_booked": None,
            "first_run_no_prev_state": bool(first_run_no_prev_state),
            "universe_name": self.universe_name,
            "universe_file": str(self.universe_file),
            "universe_len": len(tickers),
            "universe_hash": universe_hash(tickers),
        }

        if isinstance(regime, dict):
            bundle["regime"] = regime
        # 4) Dateiname nur mit sauberem Datumsteil
        bundle.update(timing or {})
        out = ddir / f"{prefix}_{run_ts}_{as_of_str}.json"

        out.write_text(
            dumps(bundle, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        logging.info("[DECISION] wrote %s", out)

    def load_tickers(self) -> List[str]:
        """Liest das Universum aus Datei und normalisiert Yahoo-kompatibel."""
        if self.offline:
            return list(self.offline.package.universe)
        try:
            raw = load_universe_tickers(str(self.universe_file))
            validate_trading_symbols(raw, getattr(self.cfg, "as_of", None))
            ticks = sorted(set(normalize_ticker(t) for t in raw))
            if not ticks:
                raise ValueError("Datei leer")
            return ticks
        except DataQualityError:
            raise
        except Exception as e:
            raise DataQualityError([quality_issue("INVALID_UNIVERSE", getattr(self.cfg,"as_of",None),
                str(self.universe_file), field="ticker", detail=str(e))]) from e

    def _load_sector_map(self) -> Dict[str, str]:
        """Lädt Ticker→Sektor aus cfg.sector_meta_file (falls vorhanden)."""
        if self.offline:
            return dict(self.offline.package.sectors)
        try:
            df = pd.read_csv(self.universe_meta_file)
            if "ticker" not in df.columns or "sector" not in df.columns:
                return {}
            return sector_mapping(df, "ticker", "sector")
        except Exception as e:
            logging.info("Kein/ungültiges Sektor-Meta gefunden (%s) – Sektor-Limits ggf. inaktiv.", e)
            return {}

    def _print_existing_positions(self, snapshot: PositionSnapshot) -> None:
        if snapshot is None:
            print("⚠️  Keine gespeicherten Positionen gefunden.")
            return
        pos = snapshot.positions
        if pos.empty:
            print(f"Bestehendes Portfolio ist seit {snapshot.as_of.date()} flat.")
            return

        # Sektor-Spalte anreichern, falls Meta vorhanden
        sector_map = self._load_sector_map()
        if sector_map:
            pos["sector"] = pos["ticker"].map(sector_map)

        cols = ["as_of", "ticker", "sector", "rank", "score",
                "volatility", "stop_loss_pct", "allocation_pct"]
        print("\nBestehende Positionen:\n")
        print(pos[[c for c in cols if c in pos.columns]])

    # -------------------------
    # Config / Params Helpers
    # -------------------------

    def _normalize_cfg(self, as_of_str: str | None = None) -> dict:
        """
        Liest runner_config.toml-/strategy.toml-Abschnitte zusammen und berechnet
        lokale, nicht-mutable Normalized-Parameter.
        Rückgabe ist ein dict, NICHT self.cfg mutieren.
        """
        cfg = self.cfg

        def _sec_get(section, key, default):
            """Hilfshelper: funktioniert sowohl für dict als auch für einfache Objekte."""
            if section is None:
                return default
            if isinstance(section, dict):
                return section.get(key, default)
            return getattr(section, key, default)

        core_cfg = getattr(cfg, "core", None)
        win_cfg = getattr(cfg, "windows", None)
        lim_cfg = getattr(cfg, "limits", None)
        reb_cfg = getattr(cfg, "rebalance", None)

        # Zeitraum
        period = _sec_get(core_cfg, "period", getattr(cfg, "period", "800d"))

        # as_of-Priorität: CLI → [core].as_of → cfg.as_of
        as_of = (
                as_of_str
                or _sec_get(core_cfg, "as_of", getattr(cfg, "as_of", None))
        )

        # Fenster
        score_days = int(_sec_get(win_cfg, "score_days", getattr(cfg, "score_days", 252)))
        vol_days = int(_sec_get(win_cfg, "vol_days", getattr(cfg, "vol_days", 63)))

        # Sektor-Limits
        use_sector_limits = bool(_sec_get(lim_cfg, "use_sector_limits", getattr(cfg, "use_sector_limits", True)))
        max_per_sector = _sec_get(lim_cfg, "max_per_sector", getattr(cfg, "max_per_sector", 3))
        raw_gap = _sec_get(lim_cfg, "gap_filter", getattr(cfg, "gap_filter", 0.0))
        gap_filter = float(raw_gap or 0.0)
        max_active_names = _sec_get(lim_cfg, "max_active_names", getattr(cfg, "max_active_names", 8))

        # The loader has already applied the CLI override.
        rebalance_frequency = getattr(cfg, "rebalance_frequency", None) or _sec_get(reb_cfg, "frequency", "monthly")

        return dict(
            period=period,
            as_of=as_of,
            score_days=score_days,
            vol_days=vol_days,
            use_sector_limits=use_sector_limits,
            max_per_sector=max_per_sector,
            gap_filter=gap_filter,
            rebalance=rebalance_frequency,
            max_active_names=max_active_names,
        )

    def _apply_norm_to_cfg(self, norm: dict, *, as_of_str: str) -> None:
        cfg = self.cfg

        def _assign_attr(obj, name, value):
            try:
                object.__setattr__(obj, name, value)
            except Exception:
                setattr(obj, name, value)

        _assign_attr(cfg, "score_days", int(norm["score_days"]))
        _assign_attr(cfg, "vol_days", int(norm["vol_days"]))
        _assign_attr(cfg, "use_sector_limits", bool(norm["use_sector_limits"]))
        _assign_attr(cfg, "max_per_sector", int(norm["max_per_sector"]) if norm["max_per_sector"] is not None else None)
        _assign_attr(cfg, "rebalance_frequency", norm["rebalance"])
        _assign_attr(cfg, "period", norm["period"])
        _assign_attr(cfg, "max_active_names",
                     int(norm["max_active_names"]) if norm["max_active_names"] is not None else 0)

    def _build_params(self, norm: dict) -> "CalcParams":
        """
        Baut CalcParams ausschließlich aus norm + cfg.
        norm kommt aus _normalize_cfg und enthält bereits
        period, as_of, score_days, vol_days, use_sector_limits, max_per_sector, rebalance, ...
        """
        cfg = self.cfg

        params = CalcParams(
            # Basis
            as_of=str(norm["as_of"]),
            period=norm["period"],
            adjusted=bool(getattr(cfg, "adjusted", True)),

            score_days=int(norm["score_days"]),
            vol_days=int(norm["vol_days"]),

            # === Filter (müssen identisch zum Backtester sein!) ===
            use_under_sma=bool(getattr(cfg, "use_under_sma", False)),
            sma_days=int(getattr(cfg, "sma_days", 200)),
            gap_filter=norm["gap_filter"],
            min_price=float(getattr(cfg, "min_price", 0.0)),
            min_volume=float(getattr(cfg, "min_volume", 0.0)),

            # === Limits & Auswahl ===
            use_sector_limits=bool(norm["use_sector_limits"]),
            max_per_sector=(
                int(norm["max_per_sector"])
                if norm["max_per_sector"] is not None
                else None
            ),
            top_k=int(cfg.top_k),
            buffer_k=int(cfg.buffer_k),
            max_active_names=int(getattr(self.cfg, "max_active_names", 0) or 0),

            # === Finalisierung / Sizing ===
            include_cash=bool(getattr(cfg, "include_cash", False)),
            weight_round_step=float(getattr(cfg, "weight_round_step", 0.0)),
            max_turnover_cap=trade_number(cfg.max_turnover_cap, norm["as_of"], "max_turnover_cap"),
            friction_eps=trade_number(cfg.friction_eps, norm["as_of"], "friction_eps"),
            friction_eps_pct=float(getattr(cfg, "friction_eps_pct", 0.0)),
            cost_bps=trade_number(getattr(cfg, "cost_bps", 0.0), norm["as_of"], "cost_bps"),
            slippage_bps=trade_number(getattr(cfg, "slippage_bps", 0.0), norm["as_of"], "slippage_bps"),

            # === Meta ===
            rebalance=norm["rebalance"],
            max_lookback_days=getattr(cfg, "max_lookback_days", None),
            min_history_days=getattr(cfg, "min_history_days", 0),

            dump_scores=True,
            dump_selection=bool(getattr(cfg, "dump_selection", False)),
            dump_weights=bool(getattr(cfg, "dump_weights", False) or getattr(cfg, "dump_friction_debug", False)),
            dump_tag="RUN",
            dump_directory=Path(cfg.save_dir) / "dumps" if self.offline else None,
        )

        observe_runtime(cfg, "RUN", params,
                        gate_ticker="^GSPC", gate_adjusted=False,
                        gate_enabled=bool(cfg.require_above_sma),
                        legacy_exposure_active=False, legacy_voltarget_active=False,
                        legacy_diagnostics_status="not_supported_in_runner",
                        cadence="exchange_interval_end_with_force_override",
                        force_rebalance=cfg.force_rebalance,
                        sizing="equal_initial_weights", turnover_cap_effect="legacy_diagnostic_only",
                        cost_booking_method="none", cost_d4_basis="snapshot_weight_diagnostic")
        return params

    # ---------------------------
    # Main
    # ---------------------------
    def run(self, *, qualified_accounting: QualifiedAccountingObservation | None = None):
        if qualified_accounting is not None:
            return self._observe_qualified_accounting(qualified_accounting)
        observe_runtime(self.cfg, "RUN", core_invoked=False, core_params_constructed=False,
                        decision=None, decision_confirmed=False, data_quality_status="pending", data_quality=[], execution_status=None,
                        signal_as_of=None, signal_forced=None, decision_time=None, execution_date=None, execution_time=None,
                        turnover_d4=None, cost_d4_estimate=None, cost_booked=None)
        try:
            if self.offline:
                self.offline.open()
                self.universe_name = "datastore_v1"
                self.universe_file = self.offline.universe_file
                self.universe_meta_file = self.offline.sector_file
                self._open_store(self.offline.state_dir)
            result = self._run_validated()
        except DataQualityError as error:
            if self.offline:
                self.offline.finish("blocked", error)
            if not self.offline or self.offline.output_ready:
                write_quality_failure(self.cfg, "RUN", error)
            raise
        except Exception as error:
            if self.offline:
                self.offline.finish("blocked", error)
            raise
        if self.offline:
            self.offline.finish("verified")
        return result

    def _run_validated(self) -> None:

        # optional: run_id einmalig
        setup_logging(self.cfg.verbose, lib_debug=self.cfg.lib_debug, log_file=self.cfg.save_dir / "run.log")

        cfg = self.cfg
        norm = self._normalize_cfg(as_of_str=getattr(cfg, "as_of", None))
        requested = norm["as_of"]
        now = pd.Timestamp.now(tz="UTC")
        signal_cutoff = observation_time(requested, now)
        later_as_of = getattr(cfg, "execution_as_of", None)
        execution_cutoff = observation_time(later_as_of, now) if later_as_of else signal_cutoff
        if execution_cutoff < signal_cutoff:
            raise ValueError("execution_as_of cannot precede as_of")

        day = observation_day(signal_cutoff)
        calendar = trading_calendar(TRADING_VENUE, day - pd.Timedelta(days=45), day, "rebalance")
        last_complete = latest_complete_session(calendar, signal_cutoff)
        forced = cfg.force_rebalance
        if forced:
            signal_day = last_complete
        else:
            signal_day = scheduled_signal_days(calendar, day - pd.Timedelta(days=45), last_complete,
                                               norm["rebalance"])[-1]
        # A later invocation can observe an older outstanding execution, at its original close.
        state_dir = self.offline.state_dir if self.offline else cfg.save_dir
        proposal = None
        pending_files = [] if later_as_of else sorted(Path(state_dir).glob("RUN_timing_pending_*.json"))
        for pending in pending_files:
            pending_day = pd.Timestamp(pending.stem.removeprefix("RUN_timing_pending_"))
            if pending_day > last_complete:
                break
            pending_calendar = trading_calendar(TRADING_VENUE, pending_day, day, "rebalance")
            pending_event = rebalance_time(pending_calendar, pending_day)
            if execution_cutoff >= daily_bar_available_at(pending_event.execution_date, pending_calendar.tz):
                proposal = self._read_execution_proposal(pending, pending_day)
                if proposal is None:
                    continue
                signal_day, calendar = pending_day, pending_calendar
                break

        event = rebalance_time(calendar, signal_day)
        ready = execution_cutoff >= daily_bar_available_at(event.execution_date, calendar.tz)
        as_of_str = signal_day.date().isoformat()
        pending_file = state_dir / f"RUN_timing_pending_{as_of_str}.json"
        if proposal is None and pending_file.exists():
            proposal = self._read_execution_proposal(pending_file, signal_day)
        if self.offline and proposal is not None and proposal.get("dataset_id") != self.offline.package.dataset_id:
            raise DataQualityError([quality_issue("PACKAGE_PENDING_DATASET_MISMATCH", as_of_str,
                                                   "rebalance", field="dataset_id")])
        signal_forced = proposal["forced"] if proposal is not None else forced
        timing = dict(event.evidence("awaiting_validation" if ready else "pending"), signal_forced=signal_forced)
        if self.offline:
            timing["execution_available_at"] = self.offline.execution_boundary(event, calendar)
            self.offline.evidence["events"].append(timing)
            self.offline.require_strategy_range(signal_day, event.execution_date if ready else signal_day, cfg.adjusted)
        observe_runtime(cfg, "RUN", **timing, requested_as_of=requested, execution_as_of=later_as_of,
                        execution_observed_through=execution_cutoff.isoformat(), force_rebalance=forced)

        norm["as_of"] = as_of_str
        self._apply_norm_to_cfg(norm, as_of_str=as_of_str)
        for obj in (self.data, self.engine):
            if hasattr(obj, "set_as_of"):
                obj.set_as_of(signal_day)
            elif hasattr(obj, "as_of"):
                setattr(obj, "as_of", signal_day)

        # A snapshot is dated at execution. Its signal date owns the cadence interval.
        snapshot_bound = event.execution_date if ready else signal_day
        last_snapshot = self.store.load_positions_snapshot_before(snapshot_bound + pd.Timedelta(days=1))
        if last_snapshot is not None:
            last_signal = last_snapshot.signal_as_of
            if ready and last_snapshot.as_of == event.execution_date and last_signal != signal_day:
                raise DataQualityError([quality_issue("EXECUTION_SNAPSHOT_CONFLICT", event.execution_date, "positions",
                    field="snapshot", signal_as_of=as_of_str)])
            if last_signal is None and not signal_forced:
                last_signal = last_snapshot.as_of
            if last_signal is not None and cadence_period(last_signal, norm["rebalance"]) == cadence_period(signal_day, norm["rebalance"]):
                timing["execution_status"] = "already_confirmed"
                observe_runtime(cfg, "RUN", execution_status="already_confirmed")
                logging.info("Signalintervall %s bereits bestätigt.", cadence_period(signal_day, norm["rebalance"]))
                self._print_existing_positions(last_snapshot)
                pending_file.unlink(missing_ok=True)
                return

        logging.debug(
            "CFG(normalized/TOML): period=%s as_of=%s top_k=%s buffer_k=%s "
            "score_days=%s vol_days=%s use_sector_limits=%s max_per_sector=%s",
            norm["period"],
            norm["as_of"],
            cfg.top_k,
            cfg.buffer_k,
            norm["score_days"],
            norm["vol_days"],
            norm["use_sector_limits"],
            norm["max_per_sector"],
        )

        tickers = self.load_tickers()
        sector_map = self._load_sector_map()
        if bool(getattr(self.cfg, "use_sector_limits", True)) and self.cfg.sector_limits:
            raise DataQualityError([quality_issue("UNSUPPORTED_SPECIFIC_SECTOR_LIMITS", as_of_str,
                "configuration", field="sector_limits")])
        observe_runtime(self.cfg, "RUN", universe_tickers=sorted(tickers),
                        universe_file=str(self.universe_file),
                        sector_meta_file=str(self.universe_meta_file),
                        sector_mapping=sector_map)
        logging.info("Starte Bewertung (%d Ticker)...", len(tickers))
        logging.info(
            "Universe: name=%s file=%s len=%d hash=%s",
            self.universe_name,
            self.universe_file,
            len(tickers),
            universe_hash(tickers),
        )
        has_sector_meta = bool(sector_map)
        # Sichtbare Zusammenfassung der Sektor-Settings
        limits_active = bool(getattr(self.cfg, "use_sector_limits", True)) and has_sector_meta and (
                (self.cfg.max_per_sector is not None and self.cfg.max_per_sector > 0)
                or bool(self.cfg.sector_limits)
        )

        print(
            f"Sektor-Limits: {'AKTIV' if limits_active else 'inaktiv'} | "
            f"use_sector_limits={getattr(self.cfg, 'use_sector_limits', True)} | "
            f"max_per_sector={self.cfg.max_per_sector} | "
            f"sector_limits={self.cfg.sector_limits or '-'} | "
            f"meta={self.universe_meta_file}"
        )

        decision = (self.offline.regime_decision(self.cfg, as_of_str, observed_at=event.decision_time)
                    if self.offline else self.data.regime_decision(self.cfg, as_of_str))
        observe_runtime(self.cfg, "RUN", decision=decision)
        action = require_confirmed_regime(decision, as_of_str)

        # === Core-Calc Callbacks ===
        def _get_prices(universe, as_of, period, adjusted):
            frame = (self.offline.load_prices(universe, as_of, period, adjusted, observed_at=event.decision_time)
                     if self.offline else self.data.load_prices(universe, as_of, period, adjusted))
            return prices_through(frame, as_of)

        def _get_sectors(universe):
            # identische Meta wie oben geladen (sector_map)
            return {t: sector_map.get(t, "UNKNOWN") for t in universe}

        # === CalcParams aus normalisierter cfg ===
        cfg = self.cfg  # Kurzalias

        logging.debug(
            "CFG(normalized): period=%s as_of=%s top_k=%s buffer_k=%s score_days=%s vol_days=%s "
            "use_sector_limits=%s max_per_sector=%s",
            norm["period"], norm["as_of"], self.cfg.top_k, self.cfg.buffer_k,
            norm["score_days"], norm["vol_days"],
            norm["use_sector_limits"], norm["max_per_sector"],
        )

        # --- 2) CalcParams aus norm bauen ---
        params = self._build_params(norm)

        debug_dir = Path(cfg.save_dir) / "debug" if self.offline else Path("aktien_oop/debug")
        debug_dir.mkdir(exist_ok=True, parents=True)

        cp_path = debug_dir / f"RUN_CalcParams_{as_of_str}.json"
        with cp_path.open("w", encoding="utf-8") as f:
            json.dump(asdict(params), f, indent=2, sort_keys=True, default=str)
        logging.debug("RUN CalcParams dump: %s", cp_path)

        # === prev_holdings für Turnover-Buffer (aus Snapshot VOR as_of) ===
        prev_snapshot = self._previous_snapshot_for_signal(signal_day)
        prev_df = None if prev_snapshot is None else prev_snapshot.positions
        old_w = self._weights_from_positions(prev_df, as_of_str)
        prev_holdings = list(old_w)

        is_first_run = _is_first_run(prev_snapshot)
        if is_first_run:
            logging.info(
                "[RUN] first_run_no_prev_state=True (no positions before as_of=%s)",
                as_of_str
            )

        logging.debug("prev_df rows=%s cols=%s",
                      0 if prev_df is None else len(prev_df),
                      [] if prev_df is None else list(prev_df.columns))
        logging.debug("old_w n=%d sample=%s", len(old_w), list(old_w.items())[:5])
        logging.debug("prev_holdings n=%d tickers=%s", len(prev_holdings), prev_holdings)

        as_of_regime = as_of_str
        observe_runtime(self.cfg, "RUN", params, decision=decision,
                        core_params_constructed=True,
                        cash_yield_annual=self.cfg.cash_yield_annual,
                        previous_snapshot=None if prev_snapshot is None else {
                            "execution_date": str(prev_snapshot.as_of.date()),
                            "origin": prev_snapshot.origin,
                            "signal_as_of": (
                                None if prev_snapshot.signal_as_of is None else str(prev_snapshot.signal_as_of.date())
                            ),
                        })
        # Jetzt erst der Core-Call:
        if action == "PROCEED":
            observe_runtime(self.cfg, "RUN", core_invoked=True)
            weights, scores = calculate_portfolio(
                tickers, params, _get_prices, _get_sectors, prev_holdings=prev_holdings, prev_weights=old_w
            )
        else:
            # HOLD / SELL -> kein Core Call
            scores = None
            held = [t for t, w in old_w.items() if t != "CASH" and float(w) > 0]
            if action == "HOLD" and prev_snapshot is None:
                raise DataQualityError([quality_issue("UNKNOWN_PREVIOUS_STATE", as_of_regime, "positions", field="holdings")])
            if held:
                probe = (self.offline.strategy(sorted(held), signal_day, signal_day, event.decision_time,
                                               "signal_held", adjusted=params.adjusted)
                         if self.offline else _get_prices(held, params.as_of, params.period, params.adjusted))
                validate_prices(probe, held, as_of_regime, 1, "portfolio_prices", held=held)
            if action == "HOLD":
                # Portfolio unverändert weiterführen
                weights = dict(old_w)  # old_w ist dein Snapshot BEFORE as_of
            elif action == "SELL":
                if bool(getattr(self.cfg, "include_cash", False)):
                    weights = {"CASH": 1.0}
                else:
                    weights = {}
            else:
                raise DataQualityError([quality_issue("UNKNOWN_REGIME", as_of_regime, "regime")])

        validate_trading_symbols((ticker for ticker in weights if isinstance(ticker, str)), as_of_str)
        weights = validate_trade_weights(weights, as_of_str, "target_weights",
                                        require_complete=action == "PROCEED", normalize_symbols=True)
        observe_runtime(self.cfg, "RUN", data_quality_status="valid",
                        friction_weights=None if scores is None else scores.attrs.get("friction_weights"),
                        data_quality=[] if scores is None else scores.attrs.get("data_quality", []))
        if proposal is not None:
            proposed_target = validate_trade_weights(proposal["target_weights"], as_of_str, "target_weights",
                                                     normalize_symbols=True)
            proposed_previous = validate_trade_weights(proposal["old_weights"], as_of_str, "old_weights",
                                                       normalize_symbols=True)
            if (proposed_target != weights or proposed_previous != old_w
                    or proposal["regime"]["action"] != action or proposal["frequency"] != norm["rebalance"]):
                raise DataQualityError([quality_issue("SIGNAL_CHANGED_SINCE_PROPOSAL", as_of_str,
                    "rebalance", field="target_weights", execution_date=timing["execution_date"])])
        if not ready:
            if proposal is None:
                evidence = {"dataset_id": self.offline.package.dataset_id,
                            "configuration_evidence": evidence_snapshot(cfg),
                            "execution_available_at": timing["execution_available_at"]} if self.offline else {}
                # A target from an unknown start cannot be resumed as an execution plan.
                kind = "RUN_target" if is_first_run else "RUN"
                write_pending_timing(state_dir, kind, event, weights, regime=decision, forced=forced,
                                     old_weights=old_w, previous_state_known=not is_first_run,
                                     frequency=norm["rebalance"], **evidence)
            logging.info("Signal %s ermittelt, Ausführung am %s ausstehend.", as_of_str, timing["execution_date"])
            return

        names = sorted({ticker for book in (old_w, weights) for ticker, weight in book.items()
                        if ticker != "CASH" and weight > 0})
        execution_observation = {"observed_at": execution_cutoff} if self.offline else {}
        execution_prices = self.data.load_prices(names, timing["execution_date"], "1d", params.adjusted,
                                                 exact_close=True, **execution_observation) if names else None
        validate_execution_prices(execution_prices, event, old_w, weights)
        if is_first_run:
            raise DataQualityError([quality_issue("UNKNOWN_PREVIOUS_STATE", as_of_regime, "positions",
                                                   field="holdings")])
        turnover_d4 = full_budget_turnover(old_w, weights, action=action)
        cost_d4_estimate = transaction_cost_rate(turnover_d4, params.cost_bps, params.slippage_bps)
        timing["execution_status"] = "validated_model_close"
        if self.offline:
            self.offline.record()
        observe_runtime(self.cfg, "RUN", **timing, decision_confirmed=True,
                        turnover_d4=turnover_d4, cost_d4_estimate=cost_d4_estimate)

        as_of_str = params.as_of  # "YYYY-MM-DD"
        safe_as_of = norm["as_of"]

        if isinstance(scores, pd.Series):
            df_scores = scores.to_frame(name="score_adj")
            df_scores.index.name = "ticker"
            df_scores = df_scores.reset_index().sort_values(["score_adj", "ticker"], ascending=[False, True], kind="mergesort")
            df_scores.to_csv(debug_dir / f"RUN_scores_{safe_as_of}.csv", index=False)

        # auch die finalen Gewichte dumpen
        if isinstance(weights, dict):
            rows = [{"ticker": str(k), "weight": float(v)} for k, v in weights.items()]
            df_w = pd.DataFrame(rows, columns=["ticker", "weight"])
            if not df_w.empty:
                df_w = df_w.sort_values("weight", ascending=False)
            df_w.to_csv(debug_dir / f"RUN_weights_{safe_as_of}.csv", index=False)

            friction_weights = scores.attrs.get("friction_weights") if isinstance(scores, pd.Series) else None
            if friction_weights is not None:
                _write_runner_friction_debug(
                    debug_dir=debug_dir,
                    as_of_str=safe_as_of,
                    prev_weights={str(k): float(v) for k, v in old_w.items()},
                    final_weights={str(k): float(v) for k, v in weights.items()},
                    friction_eps=params.friction_eps,
                    friction_weights=friction_weights,
                    dump_directory=params.dump_directory,
                )

        logging.debug(
            "[DEBUG/RUN] calculate_portfolio -> %d Namen, Beispiele: %s",
            len(weights),
            list(itertools.islice(weights.items(), 0, 5)),
        )

        if not weights or sum(abs(v) for v in weights.values()) == 0.0:
            logging.error("Core returned EMPTY weights. universe=%d  as_of=%s", len(tickers), params.as_of)

        # === 'sel' DataFrame aus den Ergebnissen bauen (für Logs/Output) ===
        sel_ticks = list(weights.keys())
        sel = pd.DataFrame({"ticker": list(weights.keys())})
        sel["weight"] = sel["ticker"].map(lambda t: float(weights.get(t, 0.0)))
        if isinstance(scores, (pd.Series, dict)):
            sel["score"] = sel["ticker"].map(lambda t: float(scores.get(t, np.nan)))
            rank_input = pd.Series(sel["score"].to_numpy(), index=sel["ticker"].astype(str).to_numpy(), dtype=float)
            stable_ranks = _rank_desc_stable(rank_input)
            sel["rank"] = sel["ticker"].map(lambda t: int(stable_ranks[str(t)])).astype("Int64")
        else:
            sel["score"] = np.nan
            # bei HOLD/SELL ist rank nicht wirklich relevant -> 1 als Fallback oder NaN
            sel["rank"] = 1

        # Anzeige: Prozent
        sel["allocation_pct"] = (sel["weight"] * 100.0).round(2)

        # As-of Spalte Logs
        sel.insert(0, "as_of", as_of_str)

        # Sektoren für Ansicht
        if sector_map:
            sel["sector"] = sel["ticker"].map(sector_map).fillna("Unknown")

        # Ausgabe
        want = ["as_of", "ticker"]
        if "sector" in sel.columns: want.append("sector")
        want += ["rank", "score", "allocation_pct"]
        print("\nNeues Portfolio (Turnover-Puffer aktiv):\n")
        print(sel[want])

        df = sel.copy()
        # ===== /Gemeinsame Kernberechnung =====

        # --- Decision-Bundle (Runner) ---
        if getattr(self.cfg, "dump_decision_bundles", False):
            # alte Gewichte (aus letzter positions.csv)
            # neue Gewichte (aus aktueller Auswahl)
            new_w = {str(k): float(v) for k, v in weights.items() if float(v) > 0.0}

            # --- LOCKSTEP: RUN-Parameter/Universe-Check ---

            ticks = self.load_tickers()
            univ_sha = universe_hash(ticks)

            turnover_raw = None
            turnover_eff = None
            if not is_first_run:
                turnover_raw = weight_turnover(old_w, weights)
                turnover_eff = legacy_capped_turnover(turnover_raw, params.max_turnover_cap)

            logging.info(
                "[LOCKSTEP][RUN] as_of=%s top_k=%d buffer_k=%d use_sector_limits=%s max_per_sector=%s "
                "score_days=%d vol_days=%d adjusted=%s universe_name=%s universe_file=%s "
                "universe_len=%d universe_hash=%s",
                as_of_str,
                self.cfg.top_k,
                self.cfg.buffer_k,
                norm["use_sector_limits"],
                norm["max_per_sector"],
                norm["score_days"],
                norm["vol_days"],
                params.adjusted,
                self.universe_name,
                str(self.universe_file),
                len(tickers),
                univ_sha,
            )

            # --- /LOCKSTEP ---

            # Bundle schreiben – nutzt den oben berechneten as_of_str
            self._write_decision_bundle(
                as_of_str,  # besser als norm["as_of"], weil ggf. gepadded auf last_dt
                old_w,
                weights,  # direkt die dict-weights nehmen
                regime=decision,  # falls du decision schon erzeugst (HOLD/SELL/PROCEED)
                turnover_raw=turnover_raw,
                turnover_eff=turnover_eff,
                turnover_d4=turnover_d4,
                cost_d4_estimate=cost_d4_estimate,
                first_run_no_prev_state=is_first_run,
                timing=timing,
            )

        self.store.append_csv(self.store.topk_log, sel)
        run_row = pd.DataFrame([{
            "as_of": as_of_str,
            "adjusted": self.cfg.adjusted, "period": self.cfg.period, "days_win": self.cfg.days_win,
            "gap_th": self.cfg.gap_th, "adv_min": self.cfg.adv_min_dollars,
            "top_k": self.cfg.top_k, "buffer_k": self.cfg.buffer_k,
            "universe_name": self.universe_name,
            "universe_file": str(self.universe_file),
            "universe_len": len(tickers),
            "universe_hash": universe_hash(tickers),
            "num_universe": len(tickers), "num_pass": len(df),
            "fail_counts": dict(self.engine.fail_counts),
            "sector_limits_active": limits_active,
        }])

        self.store.append_csv(self.store.runs_log, run_row)

        # JSONL-Meta mit Sektor-Counts der Auswahl (falls verfügbar)
        sector_counts = {}
        if sector_map:
            sector_counts = sel["ticker"].map(sector_map).fillna("Unknown").value_counts().to_dict()
        meta = {
            "as_of": as_of_str,
            **timing,
            "universe_name": self.universe_name,
            "universe_file": str(self.universe_file),
            "universe_len": len(tickers),
            "universe_hash": universe_hash(tickers),
            "universe_size": len(tickers),
            "num_pass": int(len(df)),
            "adjusted": self.cfg.adjusted,
            "period": self.cfg.period,
            "days_win": self.cfg.days_win,
            "gap_th": self.cfg.gap_th,
            "adv_min_dollars": self.cfg.adv_min_dollars,
            "top_k": self.cfg.top_k,
            "buffer_k": self.cfg.buffer_k,
            "sector_limits_active": limits_active,
            "max_per_sector": self.cfg.max_per_sector,
            "sector_limits": self.cfg.sector_limits,
            "sector_meta_file": str(self.universe_meta_file),
            "selected_sector_counts": sector_counts,
            "fail_counts": dict(self.engine.fail_counts),
        }

        try:
            self.store.append_jsonl(self.store.runs_meta_jsonl, meta)  # type: ignore[attr-defined]
        except Exception:
            pass

        # aktuelles Portfolio kompakt speichern
        #self.store.write_positions(sel[["as_of", "ticker", "allocation_pct", "rank", "score"]])

        # ==== BEGIN DEBUG: Sichtbar machen, wer warum rausfliegt ====
        # Wir versuchen, eine DataFrame-Quelle zu finden, die die Filter-Flags enthält.
        # Typische Kandidaten-Variablen heißen bei dir z.B. df_all, universe_df, candidates_df.
        _df_candidates = None
        for _name in ("df_all", "universe_df", "candidates_df", "df"):
            if _name in locals():
                _df_candidates = locals()[_name]
                break
            if _name in globals():
                _df_candidates = globals()[_name]
                break

        if isinstance(_df_candidates, pd.DataFrame):
            dfu = _df_candidates.copy()

            # Hilfsfunktion: nimm den ersten existierenden Spaltennamen
            def _first_col(cands):
                for c in cands:
                    if c in dfu.columns:
                        return c
                return None

            # Mögliche Spaltennamen, je nachdem wie du die Flags nennst
            col_ticker = _first_col(("ticker", "symbol", "Ticker"))
            col_under = _first_col(("under_sma", "below_sma200", "under_200dma", "under200"))
            col_gap = _first_col(("gap", "gap_fail", "gapped"))

            removed_by = {}

            def _collect(mask_or_col, reason):
                if mask_or_col is None:
                    return []
                # bool-Maske oder Spaltenname erlauben
                if isinstance(mask_or_col, str):
                    if mask_or_col not in dfu.columns:
                        return []
                    m = dfu[mask_or_col].astype(bool)
                else:
                    m = mask_or_col.astype(bool)

                if col_ticker and col_ticker in dfu.columns:
                    tickers = dfu.loc[m, col_ticker].astype(str).tolist()
                else:
                    # Fallback: Indexnamen als "Ticker"
                    tickers = dfu.index[m].astype(str).tolist()

                for t in tickers:
                    removed_by.setdefault(t, []).append(reason)
                return tickers

            out_under = _collect(col_under, "under_sma") if col_under else []
            out_gap = _collect(col_gap, "gap") if col_gap else []

            # Schöne, gekürzte Ausgaben (nicht die ganze Wall of Text)
            def _preview(lst, n=30):
                return ", ".join(lst[:n]) + (" …" if len(lst) > n else "")

            if out_under:
                logging.debug(f"[FILTER/DBG] removed by under_sma: {len(out_under)} → {_preview(out_under)}")
            else:
                logging.debug("[FILTER/DBG] removed by under_sma: 0")

            if out_gap:
                logging.debug(f"[FILTER/DBG] removed by gap     : {len(out_gap)} → {_preview(out_gap)}")
            else:
                logging.debug("[FILTER/DBG] removed by gap     : 0")

            # Aggregierte Sicht: Ticker → Gründe
            if removed_by:
                # Nur bis zu 40 Beispiele drucken
                examples = list(removed_by.items())[:40]
                pretty = ", ".join([f"{t}({','.join(reasons)})" for t, reasons in examples])
                if len(removed_by) > 40:
                    pretty += " …"
                logging.debug(f"[FILTER/DBG] total removed: {len(removed_by)} → {pretty}")
            else:
                logging.debug("[FILTER/DBG] total removed: 0")
        else:
            logging.debug("[FILTER/DBG] Kein Kandidaten-DataFrame gefunden – Debug-Ausgabe übersprungen.")
        # ==== END DEBUG ====

        logging.info("Filter-Statistik: %s", dict(self.engine.fail_counts))

        self.store.save_positions(sel.assign(as_of=event.execution_date),
                                  snapshot_as_of=event.execution_date, signal_as_of=signal_day,
                                  origin="RUN")
        pending_file.unlink(missing_ok=True)

        filter_stats = locals().get("filter_stats", {})

        self.store.append_run(
            universe_size=len(df),  # Anzahl nach Scoring/Filter
            top_k=self.cfg.top_k,
            buffer_k=self.cfg.buffer_k,
            max_per_sector=self.cfg.max_per_sector,
            sector_limits_on=bool(sector_map),  # True, wenn Sektor-Map geladen war
            tickers_file=str(self.universe_file),
            sector_meta_file=str(self.universe_meta_file),
            filters=filter_stats,  # landet in meta_json
        )

        print("Positions:", self.store.positions_path)
        print("Runs log:", self.store.runs_log)
        print("TopK log:", self.store.topk_log)
        print("Meta:", self.store.runs_meta_jsonl)

