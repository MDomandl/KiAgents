"""M3.30 MR3: additive balanced_v2 selection evidence; weights and scores stay bit-identical."""

import json

import pytest

from aktien_oop.tests import m330_selection_scenarios as sc

STATUSES = {"data_excluded", "no_score", "gap_excluded", "selected", "cut_after_nine", "sector_blocked", "below_cut"}


@pytest.fixture(scope="module")
def reference():
    return json.loads(sc.REFERENCE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def results():
    return {name: sc.run(**kwargs) for name, kwargs in sc.scenarios().items()}


def evidence(results, name):
    return results[name][1].attrs["selection_evidence"]


def test_weights_scores_and_attrs_bit_identical_to_frozen_reference(reference, results):
    assert set(reference) == set(sc.scenarios())
    for name, result in results.items():
        assert sc.snapshot(result) == reference[name], name


def test_legacy_v1_has_no_evidence(results):
    for name in ("v1_initial", "v1_buffer", "v1_ladder_friction"):
        assert "selection_evidence" not in results[name][1].attrs


@pytest.mark.parametrize("name", [n for n in sc.scenarios() if n.startswith("v2_")])
def test_evidence_is_complete_and_consistent(results, name):
    weights, scores = results[name]
    data = scores.attrs["selection_evidence"]
    json.dumps(data, allow_nan=False)  # plain, storable types
    assert data["contract"] == "balanced_v2" and data["version"] == 1
    assert data["rules"] == {"top_k": 15, "buffer_k": 3, "buffer_cutoff": 18, "max_active_names": 9,
                             "max_per_sector": 2, "gap_filter": 0.12, "friction_eps": 0.0015}
    held = {t for t, w in (sc.scenarios()[name].get("prev_weights") or {}).items() if w > 0}
    candidates = data["candidates"]
    assert set(candidates) == set(sc.TICKERS) | held
    assert {entry["status"] for entry in candidates.values()} <= STATUSES
    selected = {t for t, e in candidates.items() if e["status"] == "selected"}
    assert selected == set(scores.attrs["candidate_weights"]) == set(weights)
    for ticker, entry in candidates.items():
        assert entry["held"] == (ticker in held)
        if entry["status"] == "selected":
            assert entry["position"] <= 9 and entry["final_weight"] == weights[ticker]
        if entry["status"] == "cut_after_nine":
            assert 10 <= entry["position"] <= 15 and entry["final_weight"] is None
        if entry["status"] in {"selected", "cut_after_nine", "sector_blocked", "below_cut"}:
            assert entry["rank"] is not None and entry["score"] is not None
    picked = sorted((e["position"], t) for t, e in candidates.items() if e["picked"])
    assert [position for position, _ in picked] == list(range(1, len(picked) + 1))


def test_gap_and_data_exclusions(results):
    data = evidence(results, "v2_gap_and_short")["candidates"]
    assert data["T05"]["status"] == "gap_excluded" and data["T05"]["return_1d"] > 0.12
    assert data["T05"]["rank"] is None
    assert data["T08"]["status"] == "data_excluded" and data["T08"]["codes"] == ["NONFINITE_PRICE"]
    unknown = evidence(results, "v2_unknown_sector")["candidates"]["T02"]
    assert unknown["status"] == "data_excluded" and unknown["codes"] == ["UNKNOWN_SECTOR"]
    assert unknown["sector"] is None


def test_buffer_rank_18_keeps_rank_19_does_not(results):
    data = evidence(results, "v2_ladder_keepers_18_19")["candidates"]
    assert (data["T17"]["rank"], data["T17"]["in_buffer"], data["T17"]["picked"]) == (18, True, "keeper")
    assert data["T17"]["position"] == 1 and data["T17"]["status"] == "selected"
    assert (data["T18"]["rank"], data["T18"]["in_buffer"], data["T18"]["picked"]) == (19, False, None)
    assert data["T18"]["status"] == "below_cut"


def test_nine_name_cut_and_sector_limit_in_fill(results):
    data = evidence(results, "v2_ladder_keepers_18_19")["candidates"]
    # Picked: T17 (keeper), then T00..T08; T09 (Health, third after T17 and T01) is blocked.
    assert data["T07"]["position"] == 9 and data["T07"]["status"] == "selected"
    assert data["T08"]["position"] == 10 and data["T08"]["status"] == "cut_after_nine"
    assert data["T09"]["status"] == "sector_blocked" and data["T09"]["sector"] == "HEALTH"


def test_competing_keepers_in_full_sector(results):
    data = evidence(results, "v2_ladder_sector_full")["candidates"]  # T00, T08, T16, T24 are all Tech
    assert data["T00"]["picked"] == data["T08"]["picked"] == "keeper"
    assert data["T16"]["in_buffer"] and data["T16"]["status"] == "sector_blocked"
    assert data["T24"]["in_buffer"] is False and data["T24"]["status"] == "below_cut"


def test_friction_takeover(results):
    weights, scores = results["v2_ladder_friction"]
    data = scores.attrs["selection_evidence"]["candidates"]
    assert data["T08"]["friction_kept"] and data["T08"]["candidate_weight"] == pytest.approx(1 / 9)
    assert data["T08"]["final_weight"] == weights["T08"] < 1 / 9
    assert data["T29"]["friction_kept"] is False and data["T29"]["final_weight"] is None
    assert data["T29"]["previous_weight"] == 0.001


# --- edge cases (review MR3-04) ------------------------------------------------------


def ladder(**changes):
    return dict(p=sc.V2, scores={**sc.LADDER, **changes.pop("scores", {})}, **changes)


def test_ties_are_ranked_by_ticker():
    _, scores = sc.run(**ladder(scores={"T00": 29.0}))  # T00 and T01 tie at 29
    data = scores.attrs["selection_evidence"]["candidates"]
    assert (data["T00"]["rank"], data["T01"]["rank"]) == (1, 2)


def test_held_title_without_score_and_cash_in_previous_weights():
    _, scores = sc.run(**ladder(scores={"T03": float("nan")}, prev_weights={"T03": .5, "CASH": .5}))
    data = scores.attrs["selection_evidence"]["candidates"]
    assert data["T03"]["status"] == "no_score" and data["T03"]["held"] and data["T03"]["rank"] is None
    assert "CASH" not in data


def test_gap_excluded_held_title():
    _, scores = sc.run(p=sc.V2, gap="T05", prev_weights={"T05": 1.0})
    entry = scores.attrs["selection_evidence"]["candidates"]["T05"]
    assert entry["status"] == "gap_excluded" and entry["held"] and entry["in_buffer"] is None


def test_full_keeper_slots_are_recorded():
    held = {f"T{i:02d}": 1 / 18 for i in range(18)}  # all within the 18-rank buffer
    _, scores = sc.run(**ladder(prev_weights=held))
    data = scores.attrs["selection_evidence"]["candidates"]
    assert all(data[f"T{i:02d}"]["picked"] == "keeper" for i in range(15))
    for ticker in ("T15", "T16", "T17"):
        assert data[ticker]["in_buffer"] and data[ticker]["keeper_outcome"] == "top_k_full"
        assert data[ticker]["status"] == "below_cut"


def test_unchanged_weights_are_not_a_friction_takeover():
    same = {f"T{i:02d}": 1 / 9 for i in range(9)}
    weights, scores = sc.run(**ladder(prev_weights=same))
    data = scores.attrs["selection_evidence"]["candidates"]
    assert weights.keys() == same.keys()
    assert not any(data[t]["friction_kept"] for t in same)


def test_held_reflects_the_keeper_input():
    _, scores = sc.run(**ladder(prev_holdings=["T17"], prev_weights={"T01": 1.0}))
    data = scores.attrs["selection_evidence"]["candidates"]
    assert data["T17"]["held"] and data["T17"]["picked"] == "keeper" and data["T17"]["previous_weight"] == 0.0
    assert not data["T01"]["held"] and data["T01"]["previous_weight"] == 1.0
