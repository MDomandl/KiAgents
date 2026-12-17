from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pytest

from aktien_oop.market_data_validation import DataQualityError, daily_bar_available_at
from aktien_oop.tools import sharadar_pilot as pilot


def fixture_archives(raw, monkeypatch, fault=""):
    sessions = pilot.trading_calendar("XNYS", pilot.START, pilot.END, "test").sessions_in_range(
        pilot.START, pilot.END)
    members = [(pilot.SNAPSHOT, "historical", n) for n in pilot.SYMBOLS]
    if fault == "current":
        members[0] = ("2026-12-16", "current", pilot.SYMBOLS[0])
    if fault == "removed":
        members.append((pilot.SIGNAL, "removed", pilot.SYMBOLS[0]))
    tables = {
        "sp500": [("date", "action", "ticker"), *members],
        "tickers": [("table", "ticker", "sector", "currency"),
                    *(("stocks", n, "" if fault == "sector" else "test", "USD")
                      for n in pilot.SYMBOLS)],
    }
    for table, names in (("stocks", pilot.SYMBOLS), ("funds", ("SPY", "^GSPC"))):
        tables[table] = [("ticker", "date", "close", "closeadj", "closeunadj"),
                         *((n, day, 300000 + 100*i + j, 500000 + 100*i + j, 9)
                           for i, day in enumerate(sessions.strftime("%Y-%m-%d"))
                           for j, n in enumerate(names))]
    if fault == "duplicate":
        tables["stocks"].append(tables["stocks"][-1])
    if fault == "gap":
        tables["funds"].pop()
    inventory = []
    for name, records in tables.items():
        path = raw / f"{name}.csv.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr(name + ".csv", pilot.csv_bytes(records))
        inventory.append(f"{pilot.digest(path.read_bytes())}  {path.name}\n")
    data = "".join(inventory).encode()
    (raw / "SHA256SUMS").write_bytes(data)
    monkeypatch.setattr(pilot, "INVENTORY", pilot.digest(data))
    if fault == "hash":
        (raw / "stocks.csv.zip").write_bytes(b"changed")


@pytest.fixture
def local_directory():
    # V1 locks every ancestor on Windows. The shared user TEMP tree may be busy.
    with TemporaryDirectory(dir=Path.cwd()) as directory:
        yield Path(directory)


def test_pilot(local_directory, monkeypatch):
    tmp_path = local_directory
    fixture_archives(tmp_path, monkeypatch)
    output = tmp_path / "pilot"
    key, count, warmup = pilot.build(tmp_path, output)
    assert count == 569 and warmup >= 260
    verify = pilot.verify

    def replace_after_check(raw, snapshot):
        verify(raw, snapshot)
        (raw / "stocks.csv.zip").write_bytes(b"replaced")

    monkeypatch.setattr(pilot, "verify", replace_after_check)
    assert pilot.build(tmp_path, tmp_path / "copy")[0] == key
    with pytest.raises(FileExistsError):
        pilot.build(tmp_path, output)
    package = pilot.load_price_package(output, expected_dataset_id=key)
    assert not package.binding_eligible and package.universe_as_of.isoformat() == pilot.SNAPSHOT
    assert set(package.sectors.values()) == {"test"}
    for role, names, price, basis in [
        ("strategy_close", pilot.SYMBOLS, 500000, "adjusted_close"),
        ("benchmark_close", ("SPY",), 500000, "adjusted_close"),
        ("regime_close", ("^GSPC",), 300001, "provider_close"),
    ]:
        info = package.series[role]
        request = dict(role=role, price_basis=basis, tickers=names, start=info.start, end=info.end)
        available = daily_bar_available_at(info.end)
        frame = package.read_prices(**request, observed_at=available).prices
        assert tuple(frame.columns) == names
        for j, name in enumerate(names):
            assert frame[name].tolist() == [price + 100*i + j for i in range(count)]
        with pytest.raises(DataQualityError, match="PACKAGE_CLOSE_NOT_YET_AVAILABLE"):
            package.read_prices(**request, observed_at=available - timedelta(seconds=1))


@pytest.mark.parametrize("fault,message", [
    ("current", "Historical membership"), ("removed", "Membership changed"),
    ("sector", "Invalid stock metadata"), ("duplicate", "duplicate session"),
    ("gap", "Missing price"), ("hash", "SHA256 mismatch"),
])
def test_failure_leaves_no_package(tmp_path, monkeypatch, fault, message):
    fixture_archives(tmp_path, monkeypatch, fault)
    with pytest.raises(ValueError, match=message):
        pilot.build(tmp_path, tmp_path / "pilot")
    assert not (tmp_path / "pilot").exists()
