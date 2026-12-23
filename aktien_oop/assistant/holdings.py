"""User holdings: areas, depots, settings and immutable holdings revisions.

A revision is a state, not a capital flow (A-07). Differences between two
revisions are never interpreted as return. Without any revision the holdings
of a depot are unknown; an empty depot needs the explicit status
``explicit_empty``.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import re

from ..config import normalize_ticker
from .money import AssistantInputError, Money, currency, decimal_text, decimal_value

HOLDINGS_STATUSES = ("explicit_empty", "listed")
REVISION_ORIGINS = ("manual", "import", "adoption", "inflow")
# Origins whose evidence (adoption contract, inflow event) exists only from MR8 on.
RESERVED_ORIGINS = ("adoption", "inflow")
COST_MODES = ("included", "display_only")
TIMING_DEFAULTS = {"interval": "monthly", "rebalance_date": "first_session_after_signal",
                   "entry": "last_signal_actual_holdings"}

# Only the US share classes .A and .B are dotted US symbols, as in
# rebalance.validate_trading_symbols. Any other dotted suffix is a Yahoo venue
# (SXR8.DE, VOD.L, RELIANCE.NS) and is preserved; config.normalize_ticker
# would otherwise turn it into SXR8-DE and lose the venue (M330-407).
US_SHARE_CLASSES = frozenset({"A", "B"})
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.\-^=]{0,24}")
_ID = re.compile(r"[a-z0-9][a-z0-9_\-]{0,63}")


def instrument_symbol(raw) -> str:
    """Provider symbol in Yahoo notation for user input. Venue suffixes are preserved."""
    text = _symbol_format(raw)
    if "." in text and text.rsplit(".", 1)[1] not in US_SHARE_CLASSES:
        return text
    return normalize_ticker(text)


def _symbol_format(raw) -> str:
    if not isinstance(raw, str):
        raise AssistantInputError("INVALID_SYMBOL", "symbol", repr(raw))
    text = raw.strip().upper()
    if not text or _SYMBOL.fullmatch(text) is None or text == "CASH":
        raise AssistantInputError("INVALID_SYMBOL", "symbol", repr(raw))
    return text


def identifier(value, field_name: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise AssistantInputError("INVALID_ID", field_name, repr(value))
    return value


def display_name(value, field_name: str = "name") -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120:
        raise AssistantInputError("INVALID_NAME", field_name, repr(value))
    return value.strip()


def _date(value, field_name: str) -> date:
    if type(value) is not date:
        raise AssistantInputError("INVALID_DATE", field_name, repr(value))
    return value


@dataclass(frozen=True)
class Area:
    area_id: str
    name: str

    def __post_init__(self):
        identifier(self.area_id, "area_id")
        object.__setattr__(self, "name", display_name(self.name))


@dataclass(frozen=True)
class Depot:
    depot_id: str
    area_id: str
    name: str
    strategy_currency: str  # from the assigned strategy's catalog entry, never assumed here
    display_currency: str = "EUR"

    def __post_init__(self):
        identifier(self.depot_id, "depot_id")
        identifier(self.area_id, "area_id")
        object.__setattr__(self, "name", display_name(self.name))
        currency(self.strategy_currency, "strategy_currency")
        currency(self.display_currency, "display_currency")


@dataclass(frozen=True)
class DepotSettings:
    """Versioned per-depot proposal settings. Defaults are application conventions.

    Costs default to zero so that no undocumented cost model is applied; the
    UI shows the values on every proposal. Only the timing defaults are
    accepted in M3 (F1); the fields exist so later choices need no migration.
    """

    fee_bps: Decimal = Decimal(0)
    slippage_bps: Decimal = Decimal(0)
    tolerance_pp: Decimal = Decimal("0.15")
    cost_mode: str = "included"
    quantity_decimals: int = 0
    interval: str = TIMING_DEFAULTS["interval"]
    rebalance_date: str = TIMING_DEFAULTS["rebalance_date"]
    entry: str = TIMING_DEFAULTS["entry"]

    def __post_init__(self):
        for name in ("fee_bps", "slippage_bps", "tolerance_pp"):
            object.__setattr__(self, name, decimal_value(getattr(self, name), name, non_negative=True))
        if self.cost_mode not in COST_MODES:
            raise AssistantInputError("INVALID_COST_MODE", "cost_mode", repr(self.cost_mode))
        if type(self.quantity_decimals) is not int or not 0 <= self.quantity_decimals <= 8:
            raise AssistantInputError("INVALID_DENOMINATION", "quantity_decimals", repr(self.quantity_decimals))
        for name, default in TIMING_DEFAULTS.items():
            if getattr(self, name) != default:
                raise AssistantInputError("UNSUPPORTED_TIMING_RULE", name, repr(getattr(self, name)))

    def as_record(self) -> dict:
        return {"fee_bps": decimal_text(self.fee_bps), "slippage_bps": decimal_text(self.slippage_bps),
                "tolerance_pp": decimal_text(self.tolerance_pp), "cost_mode": self.cost_mode,
                "quantity_decimals": self.quantity_decimals, "interval": self.interval,
                "rebalance_date": self.rebalance_date, "entry": self.entry}

    @classmethod
    def from_record(cls, record: dict) -> "DepotSettings":
        return cls(**{**record, "fee_bps": Decimal(record["fee_bps"]),
                      "slippage_bps": Decimal(record["slippage_bps"]),
                      "tolerance_pp": Decimal(record["tolerance_pp"])})


@dataclass(frozen=True)
class StrategyAssignment:
    depot_id: str
    strategy_id: str
    strategy_version: str
    valid_from: date

    def __post_init__(self):
        identifier(self.depot_id, "depot_id")
        identifier(self.strategy_id, "strategy_id")
        if not isinstance(self.strategy_version, str) or not self.strategy_version.strip():
            raise AssistantInputError("INVALID_STRATEGY_VERSION", "strategy_version")
        _date(self.valid_from, "valid_from")


@dataclass(frozen=True)
class Position:
    """A holding of a resolved provider symbol.

    ``symbol`` must already be the stored identity (format check only). User
    input goes through ``Position.from_input``, which resolves aliases once;
    stored revisions are rebuilt without re-resolving, so a later alias change
    never alters history (MR1-02).
    """

    symbol: str
    quantity: Decimal
    settlement_currency: str | None = None
    raw_symbol: str = ""

    def __post_init__(self):
        object.__setattr__(self, "symbol", _symbol_format(self.symbol))
        raw = self.raw_symbol or self.symbol
        if not isinstance(raw, str):
            raise AssistantInputError("INVALID_SYMBOL", "raw_symbol", repr(raw))
        object.__setattr__(self, "raw_symbol", raw.strip())
        object.__setattr__(self, "quantity", decimal_value(self.quantity, "quantity", positive=True))
        if self.settlement_currency is not None:
            currency(self.settlement_currency, "settlement_currency")

    @classmethod
    def from_input(cls, raw_symbol, quantity, settlement_currency: str | None = None) -> "Position":
        return cls(instrument_symbol(raw_symbol), quantity, settlement_currency,
                   raw_symbol.strip() if isinstance(raw_symbol, str) else raw_symbol)


@dataclass(frozen=True)
class HoldingsContent:
    """The user-relevant state of a depot at ``as_of``; compared for no-op detection."""

    as_of: date
    status: str
    positions: tuple[Position, ...] = ()
    cash: tuple[Money, ...] = ()

    def __post_init__(self):
        _date(self.as_of, "as_of")
        if self.status not in HOLDINGS_STATUSES:
            raise AssistantInputError("INVALID_HOLDINGS_STATUS", "status", repr(self.status))
        positions = tuple(self.positions)
        cash = tuple(self.cash)
        seen = {}
        for position in positions:
            if not isinstance(position, Position):
                raise AssistantInputError("INVALID_POSITION", "positions")
            if position.symbol in seen:
                raise AssistantInputError("DUPLICATE_SYMBOL", "positions",
                                          f"{seen[position.symbol]} / {position.raw_symbol} -> {position.symbol}")
            seen[position.symbol] = position.raw_symbol
        currencies = set()
        for money in cash:
            if not isinstance(money, Money) or money.amount < 0:
                raise AssistantInputError("INVALID_CASH", "cash")
            if money.currency in currencies:
                raise AssistantInputError("DUPLICATE_CASH_CURRENCY", "cash", money.currency)
            currencies.add(money.currency)
        if self.status == "explicit_empty" and positions:
            raise AssistantInputError("EMPTY_STATUS_WITH_POSITIONS", "status")
        if self.status == "listed" and not positions:
            raise AssistantInputError("LISTED_WITHOUT_POSITIONS", "status",
                                      "cash-only holdings need holdings_status=explicit_empty")
        object.__setattr__(self, "positions", tuple(sorted(positions, key=lambda p: p.symbol)))
        object.__setattr__(self, "cash", tuple(sorted(cash, key=lambda m: m.currency)))

    def as_record(self) -> dict:
        return {
            "as_of": self.as_of.isoformat(),
            "status": self.status,
            "positions": [{"symbol": p.symbol, "quantity": decimal_text(p.quantity),
                           "settlement_currency": p.settlement_currency, "raw_symbol": p.raw_symbol}
                          for p in self.positions],
            "cash": [{"amount": decimal_text(m.amount), "currency": m.currency} for m in self.cash],
        }

    def record_hash(self) -> str:
        """Hash of the complete stored record, including the original input spelling."""
        return sha256(canonical_json(self.as_record()).encode("utf-8")).hexdigest()

    def content_hash(self) -> str:
        """Hash of the economic state for no-op detection. The raw input spelling does not count."""
        record = self.as_record()
        for position in record["positions"]:
            del position["raw_symbol"]
        return sha256(canonical_json(record).encode("utf-8")).hexdigest()

    @classmethod
    def from_record(cls, record: dict) -> "HoldingsContent":
        return cls(
            as_of=date.fromisoformat(record["as_of"]),
            status=record["status"],
            positions=tuple(Position(p["symbol"], Decimal(p["quantity"]), p["settlement_currency"],
                                     p.get("raw_symbol", "")) for p in record["positions"]),
            cash=tuple(Money(Decimal(m["amount"]), m["currency"]) for m in record["cash"]),
        )


@dataclass(frozen=True)
class HoldingsRevision:
    depot_id: str
    revision_no: int
    content: HoldingsContent
    origin: str
    predecessor_no: int | None
    created_at: str
    correction_reason: str | None = None
    content_sha256: str = field(default="", compare=False)

    def __post_init__(self):
        identifier(self.depot_id, "depot_id")
        if self.origin not in REVISION_ORIGINS:
            raise AssistantInputError("INVALID_REVISION_ORIGIN", "origin", repr(self.origin))
        if not self.content_sha256:
            object.__setattr__(self, "content_sha256", self.content.content_hash())


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
