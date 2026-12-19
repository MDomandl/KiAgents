"""Pinned research prices and run evidence for the BT/RUN entry points."""

from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re

import pandas as pd

from .configuration_evidence import evidence_snapshot, observe_runtime, plain
from .core_calc import _period_to_days
from .data_client import decide_regime, regime_above_sma
from .historical_research import is_sequence_package
from .market_data_validation import DataQualityError, daily_bar_available_at, quality_issue, trading_calendar
from .price_datastore import load_price_package
from .rebalance import latest_complete_session, validate_trading_symbols


ROOT = Path(__file__).resolve().parent
BENCHMARK_ROLES = ("benchmark_close", "benchmark2_close")


def offline_requested(cfg):
    return getattr(cfg, "price_package", None) is not None or getattr(cfg, "dataset_id", None) is not None


def add_price_package_arguments(parser):
    parser.add_argument("--price-package", help="Absolute path to a Datastore V1 research package")
    parser.add_argument("--dataset-id", help="Expected sha256:… ID of that exact package")


def _fail(code, field, **details):
    raise DataQualityError([quality_issue(code, None, "price_datastore", field=field, **details)])


class OfflinePrices:
    def __init__(self, cfg, kind):
        self.cfg = cfg
        self.kind = kind

    def open(self):
        self.output_ready = False
        self.evidence = {
            "mode": "offline", "dataset_id": getattr(self.cfg, "dataset_id", None),
            "package_path": getattr(self.cfg, "price_package", None),
            "status": "blocked", "binding_eligible": False, "windows": [], "events": [],
        }
        path, dataset_id = self.evidence["package_path"], self.evidence["dataset_id"]
        if not path or not dataset_id:
            _fail("PACKAGE_PIN_REQUIRED", "price_package/dataset_id")
        # Preserve the input path for the V1 reader's absolute path and reparse checks.
        self.package = load_price_package(path, expected_dataset_id=dataset_id)
        if is_sequence_package(self.package):
            # Its universe is the union of all dates, not a membership valid at any BT/RUN as-of.
            _fail("PACKAGE_SEQUENCE_STAGE_B_ONLY", "dataset_id", dataset_id=self.package.dataset_id)
        path = Path(path)
        self.series = self.package.series
        self.evidence.update(
            dataset_id=self.package.dataset_id, package_path=str(path), purpose=self.package.purpose,
            manifest_path=str(path / "manifest.json"), manifest_id=self.package.dataset_id,
            source=self.package.source, retrieved_at=self.package.retrieved_at.isoformat(),
            price_history_provenance=self.package.price_history_provenance,
            universe_provenance=self.package.universe_provenance,
            universe_as_of=self.package.universe_as_of.isoformat(), universe=list(self.package.universe),
            sectors=dict(self.package.sectors), roles=plain({role: asdict(info) for role, info in self.series.items()}),
        )
        validate_trading_symbols(self.package.universe, self.package.universe_as_of)
        prefix = getattr(self.cfg, "decision_prefix", self.kind)
        if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", prefix):
            _fail("PACKAGE_UNSAFE_OUTPUT", "decision_prefix")
        save_dir = Path(self.cfg.save_dir).resolve()
        if save_dir == ROOT:
            save_dir = ROOT / "offline_runs" / self.package.dataset_id.removeprefix("sha256:") / self.kind
        decisions = Path(self.cfg.decisions_dir).resolve()
        if decisions == ROOT / "decisions":
            decisions = save_dir / "decisions"
        state = save_dir / f"offline-{dataset_id.removeprefix('sha256:')}"
        paths = (save_dir, decisions, state, save_dir / "dumps", save_dir / "debug")
        protected = (path, ROOT.parent / "artifacts")
        for output in paths:
            if any(output.resolve().is_relative_to(p) or p.is_relative_to(output.resolve()) for p in protected):
                _fail("PACKAGE_UNSAFE_OUTPUT", "save_dir/decisions_dir", output_dir=str(output))
        object.__setattr__(self.cfg, "save_dir", save_dir)
        object.__setattr__(self.cfg, "decisions_dir", decisions)
        self.state_dir = state
        save_dir.mkdir(parents=True, exist_ok=True)
        self.output_ready = True
        self.evidence["status"] = "verified"
        self.record()

    @property
    def universe_file(self):
        return Path(self.evidence["package_path"]) / "universe.json"

    @property
    def sector_file(self):
        return Path(self.evidence["package_path"]) / "sectors.csv"

    def record(self):
        observe_runtime(self.cfg, self.kind, price_package=self.evidence)

    def finish(self, status, error=None):
        runtime = (evidence_snapshot(self.cfg) or {}).get("runtime") or {}
        self.evidence.update(status=status, execution_status=runtime.get("execution_status"),
                             decision_confirmed=runtime.get("decision_confirmed", False),
                             data_quality=runtime.get("data_quality", []))
        for field in ("requested_start", "requested_end", "requested_as_of", "execution_as_of",
                      "execution_observed_through", "execution_available_at"):
            if field in runtime:
                self.evidence[field] = runtime[field]
        if error is not None:
            self.evidence["decision_confirmed"] = False
            self.evidence["diagnostics"] = getattr(error, "diagnostics", [
                quality_issue("OFFLINE_RUN_FAILED", None, "price_datastore", field=type(error).__name__)
            ])
            self.evidence["data_quality"] = self.evidence["diagnostics"]
            observe_runtime(self.cfg, self.kind, data_quality_status="invalid", decision_confirmed=False,
                            data_quality=self.evidence["diagnostics"])
        self.record()
        if self.output_ready:
            path = Path(self.cfg.save_dir) / f"{self.kind}_price_package.json"
            payload = plain(self.evidence) | {"configuration_evidence": evidence_snapshot(self.cfg)}
            path.write_text(json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
                            encoding="utf-8")
        print("[PRICE_PACKAGE] " + json.dumps(plain(self.evidence), sort_keys=True, allow_nan=False), flush=True)

    def _read(self, role, basis, tickers, start, end, observed_at, use, *, requested=None):
        start, end = pd.Timestamp(start).date(), pd.Timestamp(end).date()
        query = {"use": use, "role": role, "price_basis": basis, "tickers": list(tickers),
                 "requested_start": str(requested[0] if requested else start),
                 "requested_end": str(requested[1] if requested else end),
                 "observed_at": observed_at.isoformat()}
        self.evidence["windows"].append(query)
        try:
            window = self.package.read_prices(role=role, price_basis=basis, tickers=tickers,
                                              start=start, end=end, observed_at=observed_at)
        except DataQualityError as error:
            query["diagnostics"] = error.diagnostics
            self.record()
            raise
        frame = window.prices
        query.update(calendar=window.calendar, sessions=len(frame), query_start=start.isoformat(),
                     query_end=end.isoformat(), used_start=str(frame.index[0].date()) if len(frame) else None,
                     used_end=str(frame.index[-1].date()) if len(frame) else None,
                     values_sha256=sha256(frame.to_numpy(dtype="<f8").tobytes()).hexdigest())
        self.record()
        return frame

    def strategy(self, tickers, start, end, observed_at, use, *, adjusted=True):
        basis = "adjusted_close" if adjusted else "provider_close"
        return self._read("strategy_close", basis, tickers, start, end, observed_at, use)

    def require_strategy_range(self, start, end, adjusted):
        info = self.series["strategy_close"]
        if not adjusted:
            _fail("PACKAGE_PRICE_BASIS_MISMATCH", "price_basis", role="strategy_close",
                  expected=info.price_basis)
        if not info.start <= pd.Timestamp(start).date() <= pd.Timestamp(end).date() <= info.end:
            _fail("PACKAGE_WINDOW_OUTSIDE_COVERAGE", "start/end", role="strategy_close",
                  start=str(start), end=str(end))

    def load_prices(self, tickers, as_of, period, adjusted, *, observed_at, exact_close=False):
        end = pd.Timestamp(as_of)
        start = end if exact_close else end - pd.Timedelta(days=_period_to_days(period))
        return self.strategy(tickers, start, end, observed_at, "execution" if exact_close else "signal",
                             adjusted=adjusted)

    def regime_decision(self, cfg, as_of, *, observed_at):
        return decide_regime(self, cfg, as_of, observed_at=observed_at)

    def sp500_above_200dma(self, as_of, sma_days, period, *, observed_at):
        end = pd.Timestamp(as_of)
        start = end - pd.Timedelta(days=_period_to_days(period))
        info = self.series.get("regime_close")
        if info and info.calendar != "XNYS":
            _fail("PACKAGE_REGIME_CALENDAR_MISMATCH", "calendar", calendar=info.calendar)
        frame = self._read("regime_close", "provider_close", ("^GSPC",), start, end, observed_at, "regime")
        ok, self.regime_diagnostics = regime_above_sma(frame, as_of, sma_days, "price_datastore:^GSPC")
        return ok

    def benchmark(self, ticker, start, end, observed_at, *, diagnostic=False):
        roles = BENCHMARK_ROLES
        matches = [(role, self.series[role]) for role in roles
                   if role in self.series and ticker in self.series[role].tickers]
        if len(matches) != 1:
            _fail("PACKAGE_BENCHMARK_ROLE_UNRESOLVED", "ticker", ticker=ticker, roles=list(roles))
        (role, info), = matches
        expected_calendar = {"SXR8.DE": "XETR", "SPY": "XNYS", "^GSPC": "XNYS"}.get(ticker)
        if expected_calendar and info.calendar != expected_calendar:
            _fail("PACKAGE_BENCHMARK_CALENDAR_MISMATCH", "calendar", ticker=ticker, calendar=info.calendar)
        basis = "adjusted_close"
        first, last = pd.Timestamp(start), pd.Timestamp(end)
        calendar = trading_calendar(info.calendar, first, last, role)
        # On an XETR holiday the comparison can start from the last actual XETR close.
        aligned_start = first if diagnostic else calendar.date_to_session(first, direction="previous")
        available = latest_complete_session(calendar, observed_at)
        return self._read(role, basis, (ticker,), aligned_start, min(last, available), observed_at,
                          "legacy_diagnostic" if diagnostic else "benchmark",
                          requested=(first.date(), last.date()))

    @staticmethod
    def execution_boundary(event, calendar):
        return daily_bar_available_at(event.execution_date, calendar.tz).isoformat()
