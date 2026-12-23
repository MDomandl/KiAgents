"""Holdings exchange format ``aktien_oop.holdings.v1`` (M-15, A-05).

Layout (UTF-8, comma separated, ``.`` as decimal separator)::

    format=aktien_oop.holdings.v1
    holdings_status=listed
    as_of=2026-12-22
    currency=USD
    type,symbol,quantity,amount,currency,settlement_currency
    position,BRK.B,10,,,EUR
    cash,,,1000.5,USD,

The column ``settlement_currency`` is optional (five columns are accepted).
It applies to positions only; a cash row must leave it empty, because a cash
balance settles in its own currency and nothing may be dropped silently. Several cash rows of one currency (for example two USD
accounts) are summed exactly into one balance per currency.

``currency`` in the header is the depot's strategy currency and must match
the target depot. Parsing never touches storage; importing is
``parse_holdings`` followed by a repository append, which is a no-op for an
identical repeat.
"""

import csv
from datetime import date
from decimal import Decimal
import io

from .holdings import HoldingsContent, Position
from .money import AssistantInputError, Money, currency, decimal_text, decimal_value, exact_sum

FORMAT_ID = "aktien_oop.holdings.v1"
HEADER_KEYS = ("format", "holdings_status", "as_of", "currency")
COLUMNS = ("type", "symbol", "quantity", "amount", "currency", "settlement_currency")
MAX_BYTES = 1024 * 1024


def parse_holdings(data: bytes | str, *, strategy_currency: str) -> HoldingsContent:
    if isinstance(data, bytes):
        if len(data) > MAX_BYTES:
            raise AssistantInputError("FILE_TOO_LARGE", "file", f"> {MAX_BYTES} bytes")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise AssistantInputError("INVALID_ENCODING", "file", "UTF-8 expected") from None
    else:
        text = data.removeprefix("\ufeff")
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise AssistantInputError("FILE_TOO_LARGE", "file", f"> {MAX_BYTES} bytes")
    lines = text.splitlines()
    header, offset = {}, 0
    for offset, line in enumerate(lines):
        if not line.strip():
            continue
        if "=" not in line or "," in line.split("=", 1)[0]:
            break
        key, value = (part.strip() for part in line.split("=", 1))
        if key not in HEADER_KEYS:
            raise AssistantInputError("UNKNOWN_HEADER", key)
        if key in header:
            raise AssistantInputError("CONFLICTING_HEADER", key, "given more than once")
        header[key] = value
    else:
        offset = len(lines)
    missing = [key for key in HEADER_KEYS if key not in header]
    if missing:
        raise AssistantInputError("MISSING_HEADER", ",".join(missing))
    if header["format"] != FORMAT_ID:
        raise AssistantInputError("UNSUPPORTED_FORMAT", "format", header["format"])
    try:
        as_of = date.fromisoformat(header["as_of"])
    except ValueError:
        raise AssistantInputError("INVALID_DATE", "as_of", header["as_of"]) from None
    if currency(header["currency"], "currency") != strategy_currency:
        raise AssistantInputError("CURRENCY_MISMATCH", "currency",
                                  f"file {header['currency']}, depot {strategy_currency}")

    reader = csv.reader(io.StringIO("\n".join(lines[offset:])), strict=True)
    try:
        rows = [row for row in reader if any(cell.strip() for cell in row)]
    except csv.Error as exc:
        raise AssistantInputError("INVALID_CSV", "rows", str(exc)) from None
    header_row = tuple(cell.strip() for cell in rows[0]) if rows else ()
    if header_row not in (COLUMNS, COLUMNS[:-1]):
        raise AssistantInputError("INVALID_COLUMNS", "columns", ",".join(COLUMNS) + " expected")
    width = len(header_row)
    positions, cash = [], {}
    for number, row in enumerate(rows[1:], start=offset + 2):
        if len(row) != width:
            raise AssistantInputError("INVALID_ROW", f"line {number}", "wrong number of columns")
        cells = [cell.strip() for cell in row] + [""] * (len(COLUMNS) - width)
        kind, symbol, quantity, amount, row_currency, settlement = cells
        where = f"line {number}"
        if kind == "position":
            if amount or row_currency:
                raise AssistantInputError("INVALID_ROW", where, "position rows carry no amount or currency")
            positions.append(Position.from_input(
                symbol, decimal_value(quantity, f"{where} quantity", positive=True),
                currency(settlement, f"{where} settlement_currency") if settlement else None))
        elif kind == "cash":
            if symbol or quantity or settlement:
                raise AssistantInputError("INVALID_ROW", where, "cash rows carry only amount and currency")
            code = currency(row_currency, f"{where} currency")
            value = decimal_value(amount, f"{where} amount", non_negative=True)
            cash[code] = exact_sum((cash.get(code, Decimal(0)), value), f"{where} amount")
        else:
            raise AssistantInputError("INVALID_ROW_TYPE", where, repr(kind))
    return HoldingsContent(as_of=as_of, status=header["holdings_status"],
                           positions=tuple(positions),
                           cash=tuple(Money(value, code) for code, value in cash.items()))


def format_holdings(content: HoldingsContent, *, strategy_currency: str) -> str:
    """Deterministic export; ``parse_holdings`` of the result yields equal content."""
    buffer = io.StringIO()
    buffer.write(f"format={FORMAT_ID}\n")
    buffer.write(f"holdings_status={content.status}\n")
    buffer.write(f"as_of={content.as_of.isoformat()}\n")
    buffer.write(f"currency={currency(strategy_currency, 'currency')}\n")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS)
    for position in content.positions:
        writer.writerow(("position", position.symbol, decimal_text(position.quantity), "", "",
                         position.settlement_currency or ""))
    for money in content.cash:
        writer.writerow(("cash", "", "", decimal_text(money.amount), money.currency, ""))
    return buffer.getvalue()
