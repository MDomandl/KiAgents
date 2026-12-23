"""Synthetic selection scenarios for M3.30 MR3 (shared by the reference freeze and its test).

The reference file ``fixtures/m330_mr3_reference.json`` was produced by
``freeze()`` with the core *before* the additive selection-evidence change; the
test recomputes every scenario and requires bit-identical weights and scores.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import math
from pathlib import Path

import pandas as pd

from aktien_oop import core_calc as core
from aktien_oop.market_data_validation import DataQualityError, trading_calendar

AS_OF = "2025-06-30"
REFERENCE = Path(__file__).parent / "fixtures" / "m330_mr3_reference.json"
SECTORS = ("Tech", "Health", "Finance", "Energy", "Industry", "Utilities", "Staples", "Materials")
TICKERS = [f"T{i:02d}" for i in range(30)]


def sessions(count=320):
    calendar = trading_calendar("XNYS", "2023-06-01", AS_OF, "test")
    days = calendar.sessions_in_range(pd.Timestamp("2023-06-01"), pd.Timestamp(AS_OF)).tz_localize(None)
    return days[-count:]


def prices(*, gap=None, short=None, count=320):
    days = sessions(count)
    data = {}
    for i, ticker in enumerate(TICKERS):
        drift = 0.0001 + 0.00009 * ((i * 7) % 11)
        wave = 0.04 + 0.01 * (i % 5)
        data[ticker] = [50.0 * math.exp(drift * t + wave * math.sin(t / (9 + i))) for t in range(len(days))]
    frame = pd.DataFrame(data, index=days)
    if gap:
        frame.loc[frame.index[-1], gap] *= 1.2
    if short:
        frame.loc[frame.index[:-200], short] = math.nan
    return frame


def sectors(unknown=()):
    mapping = {t: SECTORS[i % len(SECTORS)] for i, t in enumerate(TICKERS)}
    for ticker in unknown:
        mapping[ticker] = "UNKNOWN"
    return mapping


@contextmanager
def fixed_scores(values):
    """Replace compute_scores by a fixed score vector (selection logic only)."""
    original = core.compute_scores
    core.compute_scores = lambda close, p: pd.Series(values, dtype=float).reindex(close.columns)
    try:
        yield
    finally:
        core.compute_scores = original


V2 = core.balanced_v2_params(AS_OF, adjusted=True)
V1 = core.CalcParams(AS_OF, "800D", True, 200, 63, gap_filter=0.12, top_k=12, buffer_k=3,
                     max_per_sector=3, friction_eps=0.0015)
EQUAL9 = {t: 1 / 9 for t in ("T00", "T03", "T07", "T11", "T15", "T19", "T22", "T26", "T29")}
LADDER = {t: float(30 - i) for i, t in enumerate(TICKERS)}  # T00 best ... T29 worst


def scenarios():
    """name -> kwargs for ``run``. Covers V2 and legacy V1 paths."""
    return {
        "v2_initial": dict(p=V2),
        "v2_held_equal9": dict(p=V2, prev_weights=EQUAL9),
        "v2_gap_and_short": dict(p=V2, gap="T05", short="T08", prev_weights=EQUAL9),
        "v2_unknown_sector": dict(p=V2, unknown=("T02",), prev_weights=EQUAL9),
        "v2_ladder_keepers_18_19": dict(p=V2, scores=LADDER, prev_weights={"T17": .5, "T18": .5}),
        "v2_ladder_sector_full": dict(p=V2, scores=LADDER,
                                      prev_weights={"T00": .25, "T08": .25, "T16": .25, "T24": .25}),
        "v2_ladder_friction": dict(p=V2, scores=LADDER,
                                   prev_weights={**{t: 1 / 9 for t in ("T00", "T01", "T02", "T03", "T04", "T05",
                                                                        "T06", "T07")},
                                                 "T08": 1 / 9 - 0.001, "T29": 0.001}),
        "v1_initial": dict(p=V1),
        "v1_buffer": dict(p=V1, prev_holdings=["T29", "T03", "T12"], prev_weights=EQUAL9),
        "v1_ladder_friction": dict(p=V1, scores=LADDER, prev_holdings=["T13", "T14"],
                                   prev_weights={"T00": .3, "T13": .3, "T14": .3, "CASH": .1}),
    }


def run(*, p, gap=None, short=None, unknown=(), scores=None, prev_holdings=None, prev_weights=None):
    frame = prices(gap=gap, short=short)
    mapping = sectors(unknown)
    args = (TICKERS, p, lambda *_: frame, lambda _: mapping, prev_holdings, prev_weights)
    if scores is None:
        return core.calculate_portfolio(*args)
    with fixed_scores(scores):
        return core.calculate_portfolio(*args)


def _hex_map(values):
    return {str(k): float(v).hex() for k, v in values.items()}


def snapshot(result):
    """Exact, JSON-able form of (weights, scores) including the pre-existing attrs."""
    weights, scores = result
    out = {"weights": _hex_map(weights),
           "scores": {str(k): (None if pd.isna(v) else float(v).hex()) for k, v in scores.items()},
           "data_quality": scores.attrs.get("data_quality", [])}
    if "candidate_weights" in scores.attrs:
        out["candidate_weights"] = _hex_map(scores.attrs["candidate_weights"])
    return out


def compute_all():
    results = {}
    for name, kwargs in scenarios().items():
        try:
            results[name] = snapshot(run(**kwargs))
        except DataQualityError as error:
            results[name] = {"error": [item["code"] for item in error.diagnostics]}
    return results


def freeze():
    REFERENCE.parent.mkdir(exist_ok=True)
    REFERENCE.write_text(json.dumps(compute_all(), indent=1, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    freeze()
