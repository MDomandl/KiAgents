"""Shared order-cost building block (plan v4 §4 "Gemeinsame Orderkostenfunktion", M330-401).

Costs follow the D4 formula of the research path: the turnover is half the L1
distance of two weight books including ``CASH`` (``core_calc.weight_turnover``),
priced with ``core_calc.transaction_cost_rate``. There is no second formula.
MR8 reuses this function for rounded trades and top-ups.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

from ..core_calc import transaction_cost_rate, weight_turnover


@dataclass(frozen=True)
class OrderCosts:
    nav: float          # reference NAV N_v before costs
    turnover: float
    fees: float
    slippage: float

    @property
    def total(self) -> float:
        return self.fees + self.slippage


def _book(values: Mapping[str, float], cash: float, nav: float) -> dict:
    book = {ticker: value / nav for ticker, value in values.items() if value}
    book["CASH"] = cash / nav
    return book


def order_costs(before_values: Mapping[str, float], before_cash: float,
                after_values: Mapping[str, float], after_cash: float,
                *, fee_bps: float, slippage_bps: float) -> OrderCosts:
    """Costs of moving from the ``before`` book to the ``after`` book at prices of ``v``.

    ``after_cash`` is the cash after the orders and before costs, so both
    books have the same reference NAV ``N_v`` (the before valuation).
    """
    nav = math.fsum([*before_values.values(), before_cash])
    if not math.isfinite(nav) or nav <= 0:
        raise ValueError("reference NAV must be positive")
    after_nav = math.fsum([*after_values.values(), after_cash])
    # Target weights may miss 1 by the core's weight-budget tolerance (1e-10).
    if not math.isclose(after_nav, nav, rel_tol=1e-9, abs_tol=0):
        raise ValueError("orders must keep the reference NAV before costs")
    turnover = weight_turnover(_book(before_values, before_cash, nav), _book(after_values, after_cash, nav))
    return OrderCosts(nav, turnover, nav * transaction_cost_rate(turnover, fee_bps, 0.0),
                      nav * transaction_cost_rate(turnover, 0.0, slippage_bps))
