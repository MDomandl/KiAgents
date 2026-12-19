"""Synthetic diagnostics for the offline M2.18h.2 audit."""

import pytest

from aktien_oop.tools.check_complex_actions import check_return, classify, identities, momentum_windows


def test_combined_split_distribution_and_rounding():
    assert check_return((50, 45, 100), (44, 45, 44), 6, 2) == 0
    assert abs(check_return((50, 45, 100), (44, 45.001, 44), 6, 2)) < 1
    for cash, split in [(0, 2), (12, 2), (6, 1), (6, 0), (float("nan"), 2)]:
        with pytest.raises(ValueError):
            check_return((50, 45, 100), (44, 45, 44), cash, split)


def test_two_legs_parent_only():
    bars = {"A": {"1": (), "2": ()}, "B": {"2": ()}}
    events = [row for child in ("B", "C") for row in [
        ("2", "spinoff", "A", child, ".5"),
        ("2", "spunofffrom", child, "A", ".5"),
        ("2", "spinoffdividend", "A", child, "3")]]
    cash, splits, spins = classify(events, bars, set(bars))
    assert cash == {("A", "2"): 6} and not splits
    assert spins == {("A", "2"): [("B", .5), ("C", .5)]}
    for bad in [events[:-1], events[1:], events + events, [("2", "unknown", "A", "", "")],
                [("2", "acquisitionby", "A", "C", "")], [("2", "listed", "A", "", "")]]:
        with pytest.raises(ValueError):
            classify(bad, bars, set(bars))


def test_alias_chain():
    changes = {("A", "2021-01-01"): {"tickerchangeto": "A", "tickerchangefrom": "B"},
               ("A", "2020-01-01"): {"tickerchangeto": "B", "tickerchangefrom": "C"}}
    events = [("2020-01-01", k, "A", v, "") for k, v in changes["A", "2020-01-01"].items()]
    identities(changes, {"A"}, events)
    changes["A", "2020-01-01"]["tickerchangeto"] = "D"
    with pytest.raises(ValueError):
        identities(changes, {"A"}, events)


def test_external_alias_and_original_punctuation():
    changes = {("B", "2020-01-01"): {"tickerchangeto": "B", "tickerchangefrom": "A"}}
    event = ("2020-01-01", "tickerchangefrom", "B", "A", "")
    assert identities(changes, {"A"}, [event]).total() == 1
    with pytest.raises(ValueError, match="coverage"):
        identities({}, {"A"}, [event])
    with pytest.raises(ValueError, match="Broken"):
        identities({("A.B", "2021-01-01"): {"tickerchangeto": "A-B", "tickerchangefrom": "C"}},
                   {"A.B"}, [])


def test_child_only_and_mixed_parent():
    events = [("2", "spinoff", "A", "B", ".5"), ("2", "spunofffrom", "B", "A", ".5"),
              ("2", "spinoffdividend", "A", "B", "3")]
    assert classify(events, {"B": {}}, {"B"}) == ({}, {}, {})
    with pytest.raises(ValueError, match="Mixed"):
        classify(events + [("2", "dividend", "A", "", "1")], {"A": {"1": (), "2": ()}}, {"A"})


def test_momentum_boundaries():
    def windows(d):
        return momentum_windows(range(201), 200, d)

    assert windows(0) == []
    assert windows(1) == windows(100) == ["long"]
    assert windows(150) == ["long", "mid"]
    assert windows(179) == ["long", "mid", "short"]
    assert windows(180) == windows(200) == ["mid", "short"]


def test_review_does_not_backdate_exclusions():
    from aktien_oop.tools.check_complex_actions import reviewed_roles

    for symbol, day in [("A", "2020-11-02"), ("SPY", "2020-10-30")]:
        with pytest.raises(ValueError, match="Unresolved"):
            reviewed_roles([], {symbol}, {(symbol, day): [("B", 1)]})
    with pytest.raises(ValueError, match="Unknown"):
        reviewed_roles([("2020-10-30", "unknown", "A", "", "")], {"A"}, {})
