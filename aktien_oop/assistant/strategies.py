"""Strategy catalog: one entry, ``balanced_v2`` (plan v4 §4, R1, M-16, M-17, A-04, A-06).

There is no plugin framework. An entry describes identity, version,
strategy currency, timing rules, qualification and historical evidence, and
names the parameter contract the evaluation uses. The evidence values are
taken from ``docs/m219c-study.md`` (M2.19c.4); missing figures are listed as
gaps and never estimated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Mapping

from ..core_calc import BALANCED_V2, balanced_v2_params
from ..strategy_research import BALANCED_V2_PROFILE, ResearchProfile
from .timing import TimingRules

QUALIFICATION = "Prototyp / wirtschaftlich nicht qualifiziert"
EVIDENCE_SOURCE = "docs/m219c-study.md, Abschnitt M2.19c.4 (explorativ, vor unabhängigem Review)"
NOT_UNDER_REVIEW = "keine Freigabe dokumentiert"


@dataclass(frozen=True)
class YearEvidence:
    """One study year. Quotes are decimals; None means the figure is not available.

    ``signal_start`` and ``end`` bound the evaluation window (start signal to the
    last valuation); the SPY figures describe the benchmark in that window.
    """

    year: int
    signal_start: date
    end: date
    spy_window_return: float
    spy_max_drawdown: float
    spy_volatility: float
    status: str                     # COMPLETE | ABORTED | BLOCKED_DATA
    proceed_hold_sell: str | None   # booked PROCEED/HOLD/SELL
    d4_turnover: float | None
    costs_usd: float | None
    net_return: float | None
    spy_return: float | None
    max_drawdown: float | None
    note: str = ""


@dataclass(frozen=True)
class StrategyEvidence:
    source: str
    benchmark: str
    start_capital_usd: float
    fee_bps: float
    slippage_bps: float
    binding_eligible: bool
    years: tuple[YearEvidence, ...]
    gaps: tuple[str, ...]


@dataclass(frozen=True)
class StrategyEntry:
    strategy_id: str
    version: str
    name: str
    strategy_currency: str
    timing: TimingRules
    qualification: str
    approval: str
    profile: ResearchProfile
    evidence: StrategyEvidence
    description: str = ""
    params_contract: str = field(default=BALANCED_V2)

    def params(self, signal_day: str):
        """The fixed V2 parameters for a signal; strategy closes are adjusted."""
        return balanced_v2_params(signal_day, adjusted=True)


_BALANCED_V2_EVIDENCE = StrategyEvidence(
    source=EVIDENCE_SOURCE,
    benchmark="SPY adjustiert, Buy-and-Hold ohne Kosten ab Startsignal",
    start_capital_usd=10000.0,
    fee_bps=10.0,
    slippage_bps=5.0,
    binding_eligible=False,
    years=(
        YearEvidence(2015, date(2014, 12, 31), date(2015, 12, 31), 0.0125, -0.1191, 0.1543,
                     "BLOCKED_DATA", None, None, None, None, None, None, "nicht ausgeführt (Datensperre)"),
        YearEvidence(2017, date(2016, 12, 30), date(2017, 12, 29), 0.2170, -0.0261, 0.0674,
                     "ABORTED", "8/0/0", 4.4916, 69.74, None, None, None,
                     "Abbruch UNRESOLVED_HELD_RESEARCH_EVENT; Teilvergleich 30.12.2016–25.08.2017 "
                     "über 165 Bewertungen: +11,90 % gegenüber SPY +10,42 %, keine Aussage zum Gesamtjahr"),
        YearEvidence(2020, date(2019, 12, 31), date(2020, 12, 31), 0.1837, -0.3370, 0.3339,
                     "COMPLETE", "9/3/0", 5.5035, 81.21, 0.0875, 0.1837, -0.3794),
        YearEvidence(2022, date(2021, 12, 31), date(2022, 12, 30), -0.1817, -0.2450, 0.2424,
                     "COMPLETE", "4/8/0", 3.2222, 46.29, -0.0478, -0.1817, -0.1807),
    ),
    gaps=(
        "Volatilität der Strategie: in der dokumentierten Quelle nicht ausgewiesen (nur SPY)",
        "Verlustphasen (Erholungsdauer): in der dokumentierten Quelle nicht ausgewiesen",
        "Zwei vollständige Jahre erlauben keine belastbare Aussage; kein Zukunftsversprechen",
    ),
)

CATALOG: Mapping[str, StrategyEntry] = MappingProxyType({
    BALANCED_V2: StrategyEntry(
        strategy_id=BALANCED_V2,
        version="1",
        name="Balanced V2 (Momentum, 9 Titel, max. 2 je Sektor, Regimefilter)",
        strategy_currency="USD",
        timing=TimingRules(),
        qualification=QUALIFICATION,
        approval=NOT_UNDER_REVIEW,
        profile=BALANCED_V2_PROFILE,
        evidence=_BALANCED_V2_EVIDENCE,
        description="Monatliches Signal am letzten Handelstag, Ausführung am ersten Handelstag des Folgemonats; "
                    "bei S&P 500 unter der 200-Tage-Linie HOLD.",
    ),
})


def strategy_entry(strategy_id: str, version: str) -> StrategyEntry | None:
    entry = CATALOG.get(strategy_id)
    if entry is None or entry.version != version:
        return None
    return entry
