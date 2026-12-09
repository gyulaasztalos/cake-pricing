"""What every receipt source parses into: shop-neutral receipts and lines.

Each shop has its own parser module (receipts_lidl.py, receipts_spar.py,
receipts_auchan.py) that turns its export into these;
app/services/purchases.py imports them without knowing which shop they came from.
The PDF shops (SPAR, Auchan) share the text layer below.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from io import BytesIO

# Line sum vs the printed subtotal: whole forints, so only rounding of weighed lines.
_TOLERANCE = Decimal("2.5")

MAX_PDF_BYTES = 2 * 1024 * 1024  # a real one is ~25 KB: bounds the PDF parser's work
# A SPAR receipt is 1 page; an Auchan one 2-3 (the last often blank) for ~30
# lines, so 10 leaves room for a big shop and still refuses a whole document.
MAX_PDF_PAGES = 10


class ReceiptFormatError(ValueError):
    """The uploaded file is not a receipt export this app can read."""


def pdf_text(data: bytes) -> str:
    """The text of a receipt PDF (a text PDF: the slip re-printed in a monospace
    font, one text row per receipt row). ReceiptFormatError on anything that is
    not a small, readable, unencrypted PDF."""
    from pypdf import PdfReader  # imported here: only the PDF uploads need it

    if len(data) > MAX_PDF_BYTES:
        raise ReceiptFormatError("PDF too large for a receipt")
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise ReceiptFormatError("encrypted PDF")
        if not 0 < len(reader.pages) <= MAX_PDF_PAGES:
            raise ReceiptFormatError("not a one-receipt PDF")
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except ReceiptFormatError:
        raise
    except Exception as exc:  # pypdf raises many types on a malformed file: a 422, never a 500
        raise ReceiptFormatError("unreadable PDF") from exc


def article_id_from_name(name: str) -> str:
    """For a receipt with no article number (SPAR, Auchan): the name, spacing
    normalised, is the id."""
    return " ".join(name.split()).upper()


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
    article_id: str  # the shop's article number, or (SPAR, Auchan) its normalised name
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
