"""Artificial data only. The M2.18i shared price pool must never reach BT/RUN as a static universe."""
import json
from types import SimpleNamespace

import pytest

from aktien_oop import historical_research as history
from aktien_oop.market_data_validation import DataQualityError, trading_calendar
from aktien_oop.offline_prices import OfflinePrices
from aktien_oop.price_datastore import compute_dataset_id
from aktien_oop.tools import build_sp500_sequence as builder
from aktien_oop.tools import sharadar_pilot as p


NAMES = ("AAA", "BBB")


def write_package(directory, *, source=None):
    """A sequence-shaped V1 package; with source it is an ordinary package without the marker."""
    days = list(trading_calendar("XNYS", p.START, builder.END, "test")
                .sessions_in_range(p.START, builder.END).strftime("%Y-%m-%d"))
    bars = {t: {d: (10, 10) for d in days} for t in (*NAMES, "SPY", "^GSPC")}
    key, files = builder.package_files({t: {"sector": "test"} for t in NAMES}, days, bars, "0" * 64)
    if source is not None:
        manifest = json.loads(files["manifest.json"])
        manifest["source"] = source
        key = manifest["dataset_id"] = compute_dataset_id(manifest)
        files["manifest.json"] = p.json_bytes(manifest)
    directory.mkdir()
    for name, data in files.items():
        (directory / name).write_bytes(data)
    return key


def open_offline(tmp_path, kind, package, dataset_id):
    cfg = SimpleNamespace(price_package=str(package), dataset_id=dataset_id,
                          save_dir=tmp_path / f"{kind}-out", decisions_dir=tmp_path / f"{kind}-decisions")
    offline = OfflinePrices(cfg, kind)
    return offline, offline.open


@pytest.mark.parametrize("kind", ["BT", "RUN"])
@pytest.mark.parametrize("identified_by", ["source_marker", "pinned_id", "study_id"])
def test_sequence_package_is_blocked_at_shared_offline_entry(tmp_path, monkeypatch, kind, identified_by):
    if identified_by == "source_marker":
        key = write_package(tmp_path / "package")
    else:
        key = write_package(tmp_path / "package", source="ordinary research package")
        if identified_by == "study_id":
            monkeypatch.setattr(history, "STUDY_PINS", (history.StudyPin(2022, key, "a" * 64, "b" * 64),))
        else:
            monkeypatch.setattr(history, "SEQUENCE_ID", key)
    offline, open_ = open_offline(tmp_path, kind, tmp_path / "package", key)
    with pytest.raises(DataQualityError) as raised:
        open_()
    issue, = raised.value.diagnostics
    assert (issue["code"], issue["field"], issue["dataset_id"]) == ("PACKAGE_SEQUENCE_STAGE_B_ONLY", "dataset_id", key)
    assert offline.output_ready is False and offline.evidence["status"] == "blocked"
    assert not (tmp_path / f"{kind}-out").exists() and not (tmp_path / f"{kind}-decisions").exists()


@pytest.mark.parametrize("kind", ["BT", "RUN"])
def test_ordinary_research_package_still_opens(tmp_path, kind):
    key = write_package(tmp_path / "package", source="ordinary research package")
    offline, open_ = open_offline(tmp_path, kind, tmp_path / "package", key)
    open_()
    assert offline.output_ready is True and offline.evidence["status"] == "verified"
    assert offline.evidence["dataset_id"] == key and offline.evidence["universe"] == list(NAMES)
    assert not history.is_sequence_package(offline.package)
