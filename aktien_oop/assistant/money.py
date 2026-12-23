"""Amounts, currencies and exchange rates with explicit origin.

Amounts are kept as ``Decimal`` so that user input and exchange files
round-trip exactly. Conversion to floats happens only at the strategy
boundary. No currency is assumed implicitly: every amount carries its own.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Context, Decimal, InvalidOperation
import re

_CURRENCY = re.compile(r"[A-Z]{3}")
# Explicit limits instead of the ambient decimal context, which would round
# silently beyond 28 digits and lets huge exponents expand on export.
MAX_INTEGER_DIGITS = 15
MAX_DECIMALS = 10
_EXACT = Context(prec=MAX_INTEGER_DIGITS + MAX_DECIMALS + 5)


class AssistantInputError(ValueError):
    """Rejected user or file input. ``code`` is stable, ``field`` names the input."""

    def __init__(self, code: str, field: str, detail: str = ""):
        self.code = code
        self.field = field
        self.detail = detail
        super().__init__(f"{code}: {field}" + (f" ({detail})" if detail else ""))


def currency(value, field: str = "currency") -> str:
    if not isinstance(value, str) or _CURRENCY.fullmatch(value) is None:
        raise AssistantInputError("INVALID_CURRENCY", field, repr(value))
    return value


def decimal_value(value, field: str, *, positive: bool = False, non_negative: bool = False) -> Decimal:
    """Parse a finite decimal. Floats are rejected to avoid silent binary rounding."""
    if isinstance(value, bool) or isinstance(value, float):
        raise AssistantInputError("INVALID_NUMBER", field, repr(value))
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise AssistantInputError("INVALID_NUMBER", field, repr(value)) from None
    if not number.is_finite():
        raise AssistantInputError("INVALID_NUMBER", field, repr(value))
    if positive and number <= 0:
        raise AssistantInputError("NONPOSITIVE_NUMBER", field, str(number))
    if non_negative and number < 0:
        raise AssistantInputError("NEGATIVE_NUMBER", field, str(number))
    if number == 0:
        return Decimal(0)
    if number.adjusted() >= MAX_INTEGER_DIGITS:
        raise AssistantInputError("NUMBER_TOO_LARGE", field, f"max {MAX_INTEGER_DIGITS} integer digits")
    if number.adjusted() < -MAX_DECIMALS:
        raise AssistantInputError("NUMBER_TOO_PRECISE", field, f"max {MAX_DECIMALS} decimals")
    if len(number.as_tuple().digits) > _EXACT.prec:
        raise AssistantInputError("NUMBER_TOO_PRECISE", field, f"max {MAX_DECIMALS} decimals")
    # Exact here: the digit count is below the context precision, so no rounding.
    canonical = number.normalize(_EXACT)
    if canonical.as_tuple().exponent < -MAX_DECIMALS:
        raise AssistantInputError("NUMBER_TOO_PRECISE", field, f"max {MAX_DECIMALS} decimals")
    return canonical


def exact_sum(values, field: str) -> Decimal:
    """Sum validated decimals independent of the ambient decimal context."""
    total = Decimal(0)
    for value in values:
        total = _EXACT.add(total, decimal_value(value, field))
    return decimal_value(total, field)


def decimal_text(value: Decimal) -> str:
    """Stable plain-notation text for storage and export."""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str

    def __post_init__(self):
        object.__setattr__(self, "amount", decimal_value(self.amount, "amount"))
        currency(self.currency)


@dataclass(frozen=True)
class FxRate:
    """Units of ``quote`` per one unit of ``base`` at ``as_of``, with its source."""

    base: str
    quote: str
    rate: Decimal
    as_of: date
    source: str

    def __post_init__(self):
        currency(self.base, "base")
        currency(self.quote, "quote")
        if self.base == self.quote:
            raise AssistantInputError("INVALID_FX_PAIR", "quote", self.quote)
        object.__setattr__(self, "rate", decimal_value(self.rate, "rate", positive=True))
        if type(self.as_of) is not date:
            raise AssistantInputError("INVALID_DATE", "as_of", repr(self.as_of))
        if not isinstance(self.source, str) or not self.source.strip():
            raise AssistantInputError("MISSING_SOURCE", "source")
