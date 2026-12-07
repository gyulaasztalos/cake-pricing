"""Lidl receipts → purchase lines. The first source of the purchase import.

Input is the file the chef downloads from lidl.hu ("Nyugtáim") with the
bookmarklet on the Vásárlások page: `{"source": "lidl.hu", "tickets": [...]}`,
each ticket carrying `id`, `date` and the receipt's `htmlPrintedReceipt` — a
monospace HTML copy of the paper slip whose purchase lines are
<span id="purchase_list_line_N"> elements with the article's data as data-*:

    <span id="purchase_list_line_28" class="article" data-art-id="0059587"
          data-art-quantity="6" data-unit-price="499,00" data-tax-type="B"
          data-art-description="PILOS VAJ">    6,000 db  *        499,00 Ft /db </span>
    <span id="purchase_list_line_29" class="article" ...same data-*...
          >PILOS VAJ                     2&nbsp;994  B00</span>
    <span id="purchase_list_line_63" class="discount" ...>LIDL PLUS KEDVEZMÉNY  -189 eB00</span>

Validated against 380 real Hungarian receipts (2021-06 → 2026-12): the article
lines of every one add up to its printed RÉSZÖSSZEG. What that took:
  * the INDENTED quantity line ("6,000 db * 499,00 Ft /db", "0,564 kg * …") comes
    BEFORE the article line and repeats its data-*: it is never an article, or
    every multi-buy counts twice. An UNindented repeat is a genuine second scan;
  * amounts are whole forints with a NBSP thousands separator ("2 994");
  * VAT codes "C00", and "eB00" on discount lines;
  * basket-level Lidl Plus discounts sit in a separate `purchase_summary` block
    and belong to no article;
  * a name containing quotes ('"MILBONA" GOUDA SA') breaks the attribute, leaving
    no data-art-description: the printed name is used instead;
  * names are upper case and cut at 18 characters, so there is no pack size.

Only the SHELF price (data-unit-price, before coupons) is used for pricing: a
one-off coupon must not become the cost basis of future offers.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from html import unescape
from html.parser import HTMLParser
from typing import Any

SOURCE = "lidl"

_LINE_ID = re.compile(r"^purchase_list_line_(\d+)$")
# Trailing amount + optional VAT code. Thousands only as exact 3-digit groups,
# so "SPAGETTI 500   355" is not read as 500355.
_AMOUNT = re.compile(
    r"(-?\d{1,3}(?:[  ]\d{3})+(?:,\d{1,2})?|-?\d+(?:[.,]\d{1,2})?)"  # 1 299 | 499 | 2,19
    r"\s*(?:[a-z]?[A-Z]\d{0,2})?\s*$"  # B, C00, eB00
)
_SUMMARY = re.compile(r'<span id="purchase_summary_\d+"[^>]*>(.*?)</span>', re.S)
_SUMMARY_AMOUNT = re.compile(r"(-?\d{1,3}(?:[  ]\d{3})*|-?\d+)\s*(?:Ft|[a-z]?[A-Z]\d{0,2})?\s*$")
# Line sum vs RÉSZÖSSZEG: whole forints, so only rounding of weighed lines.
_TOLERANCE = Decimal("2.5")


class ReceiptFormatError(ValueError):
    """The uploaded file is not a lidl.hu receipt export."""


def to_decimal(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    cleaned = "".join(raw.split()).replace(" ", "").replace(",", ".")
    try:
        return Decimal(cleaned) if cleaned else None
    except InvalidOperation:
        return None


@dataclass
class ReceiptLine:
    article_id: str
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
    subtotal: Decimal | None = None  # RÉSZÖSSZEG

    @property
    def line_sum(self) -> Decimal:
        return sum((ln.amount - ln.discount for ln in self.lines), Decimal(0))

    @property
    def reconciles(self) -> bool:
        """Do the parsed lines add up to the receipt's own subtotal?"""
        return self.subtotal is not None and abs(self.line_sum - self.subtotal) <= _TOLERANCE


class _Spans(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: dict[int, dict[str, Any]] = {}
        self._stack: list[int | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "span":
            return
        amap = {k: v or "" for k, v in attrs}
        match = _LINE_ID.match(amap.get("id", ""))
        if not match:
            self._stack.append(self._stack[-1] if self._stack else None)
            return
        n = int(match.group(1))
        line = self.lines.setdefault(n, {"text": "", "classes": set(), "attrs": {}})
        line["classes"].update(amap.get("class", "").split())
        line["attrs"].update({k: v for k, v in amap.items() if k.startswith("data-")})
        self._stack.append(n)

    def handle_endtag(self, tag: str) -> None:
        if tag == "span" and self._stack:
            self._stack.pop()

    def handle_data(self, data: str) -> None:
        if self._stack and self._stack[-1] is not None:
            self.lines[self._stack[-1]]["text"] += data


def _trailing_amount(text: str) -> Decimal | None:
    match = _AMOUNT.search(text.rstrip())
    return to_decimal(match.group(1)) if match else None


def parse_lines(html: str) -> list[ReceiptLine]:
    spans = _Spans()
    spans.feed(html)
    out: list[ReceiptLine] = []
    for n in sorted(spans.lines):
        line = spans.lines[n]
        attrs, text, classes = line["attrs"], line["text"], line["classes"]
        if "discount" in classes:
            amount = _trailing_amount(text)
            if out and amount is not None:
                out[-1].discount += abs(amount)
            continue
        art_id = attrs.get("data-art-id")
        if "article" not in classes or not art_id or text[:1].isspace():
            continue  # not an article, or its indented quantity/weight detail line
        quantity_raw = attrs.get("data-art-quantity") or "1"
        quantity = to_decimal(quantity_raw) or Decimal(1)
        unit_price = to_decimal(attrs.get("data-unit-price")) or Decimal(0)
        amount = _trailing_amount(text)
        if amount is None:
            amount = (unit_price * quantity).quantize(Decimal(1))
        description = attrs.get("data-art-description")
        if description:
            name = description.strip()
        else:  # attribute broken by quotes in the name: use the printed text
            name = _AMOUNT.sub("", text.rstrip()).replace('"', "").strip()
        # Non-food names end in "' '0521991" (and "-0502092" in other countries).
        name = re.sub(rf"(?:-|\s*' ')\s*{re.escape(art_id)}$", "", name).strip()
        out.append(
            ReceiptLine(
                article_id=art_id,
                name=name,
                quantity=quantity,
                unit_price=unit_price,
                amount=amount,
                weighed="," in quantity_raw or "." in quantity_raw,
            )
        )
    return out


def parse_subtotal(html: str) -> Decimal | None:
    """The amount the article lines must add up to.

    RÉSZÖSSZEG when printed. Receipts from 2021 print no subtotal, only the total
    (FIZETENDŐ; later ÖSSZESEN): then the total plus the basket-level discounts
    printed between them gives the same figure.
    """
    subtotal = total = None
    basket_discount = Decimal(0)
    for raw in _SUMMARY.findall(html):
        text = unescape(re.sub(r"<[^>]+>", "", raw)).strip()
        match = _SUMMARY_AMOUNT.search(text)
        amount = to_decimal(match.group(1)) if match else None
        if amount is None:
            continue
        label = text.upper()
        if label.startswith("RÉSZÖSSZEG"):
            subtotal = amount
        elif label.startswith(("FIZETENDŐ", "ÖSSZESEN")) and total is None:
            total = amount
        elif amount < 0 and ("KEDVEZMÉNY" in label or "KUPON" in label):
            basket_discount += -amount
    if subtotal is not None:
        return subtotal
    return total + basket_discount if total is not None else None


def parse_ticket(ticket: dict[str, Any]) -> Receipt:
    if isinstance(ticket.get("ticket"), dict):  # raw lidl.hu detail response
        ticket = {**ticket["ticket"], "id": ticket["ticket"].get("id", ticket.get("id"))}
    html = str(ticket.get("htmlPrintedReceipt") or "")
    try:
        date = dt.datetime.fromisoformat(str(ticket["date"]).replace("Z", "+00:00"))
    except (KeyError, ValueError) as exc:
        raise ReceiptFormatError("a receipt has no valid date") from exc
    if date.tzinfo is None:
        date = date.replace(tzinfo=dt.UTC)
    return Receipt(
        ticket_id=str(ticket.get("id") or ""),
        date=date,
        lines=parse_lines(html),
        subtotal=parse_subtotal(html),
    )


def parse_export(data: Any) -> Iterator[Receipt]:
    """The bookmarklet's file → receipts. Raises ReceiptFormatError on any other file."""
    tickets = data.get("tickets") if isinstance(data, dict) else None
    if not isinstance(tickets, list):
        raise ReceiptFormatError("not a lidl.hu receipt export (no 'tickets' list)")
    for ticket in tickets:
        if not isinstance(ticket, dict):
            raise ReceiptFormatError("a receipt entry is not an object")
        yield parse_ticket(ticket)
