"""What every receipt source parses into: shop-neutral receipts and lines.

Each shop has its own parser module (receipts_lidl.py, receipts_spar.py) that
turns its export into these; app/services/purchases.py imports them without
knowing which shop they came from.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

# Line sum vs the printed subtotal: whole forints, so only rounding of weighed lines.
_TOLERANCE = Decimal("2.5")


class ReceiptFormatError(ValueError):
    """The uploaded file is not a receipt export this app can read."""


def to_decimal(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    cleaned = "".join(raw.split()).replace(" ", "").replace(",", ".")
    try:
        return Decimal(cleaned) if cleaned else None
    except InvalidOperation:
        return None


@dataclass
class ReceiptLine:
    article_id: str  # the shop's article number, or (SPAR) its normalised name
    name: str
    quantity: Decimal
    unit_price: Decimal  # shelf price per piece / per kg
    amount: Decimal  # printed line amount
    weighed: bool
    discount: Decimal = Decimal(0)  # item-level discounts printed below it


@dataclass
class Receipt:
    ticket_id: str
    date: dt.datetime
    lines: list[ReceiptLine] = field(default_factory=list)
    subtotal: Decimal | None = None  # what the article lines must add up to
    # Rows the parser could not place (a layout not seen yet). Such a receipt's
    # prices are not imported at all: a row it skipped may change their meaning.
    unreadable_rows: int = 0
    # The receipt prints only the price PAID (a sale price included), never the
    # shelf price: the older SPAR layout. Shown on the article as "fizetett ár".
    paid_prices: bool = False

    @property
    def line_sum(self) -> Decimal:
        return sum((ln.amount - ln.discount for ln in self.lines), Decimal(0))

    @property
    def reconciles(self) -> bool:
        """Do the parsed lines add up to the receipt's own subtotal?"""
        return self.subtotal is not None and abs(self.line_sum - self.subtotal) <= _TOLERANCE
