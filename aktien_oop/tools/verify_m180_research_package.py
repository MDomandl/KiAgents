"""Exercise AP2a's pinned Datastore V1 package in an offline process."""

import argparse
from datetime import date, timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd
from pandas.testing import assert_frame_equal

from aktien_oop.backtest import _build_cfg_from_config_and_cli, parse_args as parse_bt_args
from aktien_oop.config import Config
from aktien_oop.core_calc import CalcParams
from aktien_oop.market_data_validation import DataQualityError, daily_bar_available_at, trading_calendar
from aktien_oop.price_datastore import compute_dataset_id, load_price_package
from aktien_oop.rebalance import rebalance_time, scheduled_signal_days
from aktien_oop.tools.m180_research_package import END_EXCLUSIVE, ROLES, SECTORS, START, UNIVERSE_DATE


def require(condition, message):
    if not condition:
        raise ValueError(message)


def expect_block(code, operation, *args, **kwargs):
    try:
        operation(*args, **kwargs)
    except DataQualityError as error:
        require([item["code"] for item in error.diagnostics] == [code],
                f"Expected {code}, got {error.diagnostics!r}")
    else:
        raise ValueError(f"Expected {code}, but operation succeeded")


def read_window(package, role, start, end, observed_at):
    tickers, _, basis, _, _ = ROLES[role]
    return package.read_prices(role=role, price_basis=basis, tickers=tickers,
                               start=start, end=end, observed_at=observed_at)


def verify_roles(package):
    results = {}
    feeds = {}
    for role, (tickers, venue, basis, _, _) in ROLES.items():
        last_day = END_EXCLUSIVE - timedelta(days=1)
        calendar = trading_calendar(venue, START, last_day, role)
        sessions = calendar.sessions_in_range(pd.Timestamp(START), pd.Timestamp(last_day)).tz_localize(None)
        start, end = sessions[0].date(), sessions[-1].date()
        middle = len(sessions) // 2
        overlap_start, overlap_end = sessions[middle - 15].date(), sessions[middle + 14].date()
        later = daily_bar_available_at(end, calendar.tz)
        window = read_window(package, role, start, end, later)
        require((window.dataset_id, window.role, window.calendar, window.price_basis)
                == (package.dataset_id, role, venue, basis), f"{role}: wrong window metadata")
        frame = window.prices
        require(frame.index.equals(sessions) and tuple(frame.columns) == tickers,
                f"{role}: wrong sessions or tickers")
        left = read_window(package, role, start, overlap_end,
                           daily_bar_available_at(overlap_end, calendar.tz)).prices
        right = read_window(package, role, overlap_start, end, later).prices
        assert_frame_equal(left.iloc[-30:], right.iloc[:30], check_exact=True)
        assert_frame_equal(frame, pd.concat([left, right.iloc[30:]]), check_exact=True)
        expect_block("PACKAGE_CLOSE_NOT_YET_AVAILABLE", read_window, package, role, end, end,
                     later - timedelta(microseconds=1))
        other_basis = "adjusted_close" if basis == "provider_close" else "provider_close"
        expect_block("PACKAGE_PRICE_BASIS_MISMATCH", package.read_prices, role=role,
                     price_basis=other_basis, tickers=tickers, start=end, end=end, observed_at=later)
        results[role] = {"calendar": venue, "price_basis": basis, "rows": len(frame),
                         "tickers": tickers, "start": start.isoformat(), "end": end.isoformat(),
                         "overlap_sessions_checked": 30,
                         "last_d6_available_at": later.isoformat(),
                         "decoded_values_sha256": sha256(frame.to_numpy(dtype="<f8").tobytes()).hexdigest()}
        feeds[role] = frame
    us, de = feeds["benchmark_close"].index, feeds["benchmark2_close"].index
    require(len(us.difference(de)) and len(de.difference(us)), "Expected distinct US and Xetra sessions")
    return results


def verify_timing(package, scratch):
    root = Path(__file__).resolve().parents[1]
    with patch.object(sys, "argv", ["BT", "--config", str(root / "backtest_config.toml")]):
        bt = _build_cfg_from_config_and_cli(parse_bt_args())
    with patch.object(sys, "argv", ["RUN", "--config", str(root / "configs/runner_config.toml"),
                                    "--save-dir", str(scratch)]):
        run = Config.from_cli()
    start, end = pd.Timestamp(bt.start), pd.Timestamp(bt.end)
    calendar = trading_calendar("XNYS", START, END_EXCLUSIVE, "ap2a")
    dates = scheduled_signal_days(calendar, start, end, bt.frequency)
    require((bt.benchmark, bt.benchmark2, bt.dual_benchmark) == ("SXR8.DE", "", False),
            "Unexpected effective BT benchmarks")
    run_day = pd.Timestamp(run.as_of)
    if not run.force_rebalance:
        require(run_day in scheduled_signal_days(calendar, run_day, run_day, run.rebalance_frequency),
                "The configured RUN date must be a scheduled signal")
    windows = {}
    for label, config, signals in (("BT", bt, dates), ("RUN", run, [run_day])):
        days = int(getattr(config, "period", "800d").lower().removesuffix("d"))
        days = max(800, days) if label == "BT" else days
        regime_horizon = config.regime_sma_days
        require(config.require_above_sma, f"{label}: expected active regime filter")
        required = max(max(config.score_days, 63) + 21, config.vol_days + 1, 100,
                       getattr(config, "min_history_days", CalcParams.min_history_days),
                       getattr(config, "sma_days", 200) if getattr(config, "use_under_sma", False) else 0)
        counts = []
        for day in signals:
            event = rebalance_time(calendar, day)
            signal, execute = day.date(), event.execution_date.date()
            since = signal - timedelta(days=days)
            for role in ("strategy_close", "regime_close"):
                expect_block("PACKAGE_CLOSE_NOT_YET_AVAILABLE", read_window, package, role, signal, signal,
                             event.decision_time - timedelta(microseconds=1))
            prices = read_window(package, "strategy_close", since, signal, event.decision_time).prices
            regime = read_window(package, "regime_close", since, signal, event.decision_time).prices
            require(len(prices) >= required and len(regime) >= regime_horizon, f"Missing warm-up for {signal}")
            counts.append(len(prices))
            for observation in (event.decision_time, event.execution_time):
                expect_block("PACKAGE_CLOSE_NOT_YET_AVAILABLE", read_window, package, "strategy_close",
                             execute, execute, observation)
            read_window(package, "strategy_close", execute, execute, daily_bar_available_at(execute, calendar.tz))
        windows[label] = {"signals": len(signals), "minimum_strategy_window_sessions": min(counts),
                          "minimum_required_sessions": required, "regime_required_sessions": regime_horizon,
                          "first_signal": signals[0].date().isoformat(),
                          "first_execution": rebalance_time(calendar, signals[0]).execution_date.date().isoformat(),
                          "last_signal": signals[-1].date().isoformat(),
                          "last_execution": rebalance_time(calendar, signals[-1]).execution_date.date().isoformat()}
    windows["BT"]["effective_benchmark"] = bt.benchmark
    windows["RUN"]["force_rebalance"] = run.force_rebalance
    return windows


def verify_rejections(directory, dataset_id, scratch):
    manifest_file = "manifest.json"
    matrix = "prices-strategy_close.csv.gz"
    with TemporaryDirectory(dir=scratch) as temp:
        altered = Path(temp) / "package"
        copytree(directory, altered)
        manifest = json.loads((altered / manifest_file).read_bytes())
        source = altered / matrix
        original = source.read_bytes()
        source.write_bytes(original + b"x")
        expect_block("PACKAGE_HASH_MISMATCH", load_price_package, altered, expected_dataset_id=dataset_id)
        source.unlink()
        expect_block("PACKAGE_FILE_MISSING", load_price_package, altered, expected_dataset_id=dataset_id)
        header, _, *remaining = gzip.decompress(original).splitlines(keepends=True)
        data = gzip.compress(b"".join([header, *remaining]), mtime=0)
        source.write_bytes(data)
        manifest["sha256"][matrix] = sha256(data).hexdigest()
        new_id = manifest["dataset_id"] = compute_dataset_id(manifest)
        (altered / manifest_file).write_text(json.dumps(manifest), encoding="utf-8")
        expect_block("PACKAGE_DATASET_ID_MISMATCH", load_price_package, altered, expected_dataset_id=dataset_id)
        expect_block("PACKAGE_MISSING_SESSION", load_price_package, altered, expected_dataset_id=new_id)
        manifest["binding_eligible"] = True
        new_id = manifest["dataset_id"] = compute_dataset_id(manifest)
        (altered / manifest_file).write_text(json.dumps(manifest), encoding="utf-8")
        expect_block("PACKAGE_NAV_NOT_AUTHORIZED", load_price_package, altered, expected_dataset_id=new_id)
    return ["PACKAGE_HASH_MISMATCH", "PACKAGE_FILE_MISSING", "PACKAGE_DATASET_ID_MISMATCH",
            "PACKAGE_MISSING_SESSION", "PACKAGE_NAV_NOT_AUTHORIZED"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("expected_dataset_id")
    parser.add_argument("scratch", type=Path)
    args = parser.parse_args()
    directory, scratch = args.package.absolute(), args.scratch.resolve()
    require(scratch.is_dir() and not scratch.is_relative_to(directory.resolve()),
            "Scratch must be an existing directory outside the published package")
    network_events = []

    def block_io(event, _args):
        if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.exec", "os.spawn"}:
            network_events.append(event)
            raise RuntimeError(f"Unexpected offline I/O: {event}")

    sys.addaudithook(block_io)
    package = load_price_package(directory, expected_dataset_id=args.expected_dataset_id)
    require(package.universe_as_of == date.fromisoformat(UNIVERSE_DATE)
            and package.universe == tuple(SECTORS) and dict(package.sectors) == SECTORS
            and package.price_history_provenance == "provider_point_in_time_unverified"
            and package.universe_provenance == "universe_point_in_time_unverified"
            and package.purpose == "strategy_research" and package.binding_eligible is False,
            "Unexpected package metadata")
    summary = {"dataset_id": package.dataset_id, "source": package.source,
               "retrieved_at": package.retrieved_at.isoformat(), "roles": verify_roles(package),
               "timing": verify_timing(package, scratch),
               "rejections": verify_rejections(directory, package.dataset_id, scratch),
               "network_or_process_events": network_events}
    require(not network_events, f"Unexpected network or process events: {network_events}")
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
