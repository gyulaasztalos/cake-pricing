"""SPAR receipts → purchase lines. The second source of the purchase import.

Input is the PDF the MySPAR app shares ("…" → Megosztás) for one digital
receipt: a text PDF (no scan, no OCR needed) whose single page is the paper
slip re-printed in a monospace font, one text row per receipt row:

         SPAR MAGYARORSZÁG KERESKEDELMI KFT.
              99 SM Példafalva Fő u.               ← store
           ---- NEM ADÓÜGYI BIZONYLAT ----          ← the article block starts
     C00 VÉNUSZ ÉTOLAJ 5L                  4 076    ← VAT code, name, amount
     E00 DRS GÖNGYÖLEG                        50    ← bottle deposit
    Összeg:                             4 126 FT    ← the block ends
    TRSZ:123456 PÉNZTÁR:101 PÉNZTÁROS:PELDA
    NYUGTASZÁM:0001/00001
    2026.07.02.                            09:05    ← local time

What the format does NOT give, unlike lidl.hu:
  * no article number: the article is identified by its printed name (which
    usually carries the pack size: "OREO ORIGINAL 154G", "TOJÁS10DB"), so a
    product SPAR renames comes back as a new article to link;
  * no shelf price: the amount is what was PAID, a sale price included. The
    review's ±50% rule (purchases.SUSPICIOUS_RATIO) is the guard;
  * no quantity column. A multi-buy is ONE line with the total ("NATURAQUA
    ÁSV.VÍZ 1,5L 1 194"); only the bottle deposit right after it gives the count
    away ("DRS GÖNGYÖLEG 300" = 6 × 50 Ft), so that is read back as 6 × 199.

A second register layout (a SPAR szupermarket, seen on a 2026-10 receipt) DOES
print the quantity and the shelf price, and the discounts on their own rows:

    ---- NEM ADÓÜGYI BIZONYLAT ----
      ÁFA Megnevezés                               ← column headers
    Menny. Me. Egységár                    Érték
    --------------------------------------------
      C00 SZENTK.ÁSV.SZÉNSMENT1.5L                 ← name only …
    6 DB * 239 Ft/DB                       1 434    ← … its quantity row
     eC00 SZENTKIRÁLYI KEDV.                -360    ← a discount on the line above
      E00 DRS GÖNGYÖLEG
    6 DB * 50 Ft/DB                          300
      C00 MYSPAR KUPON                         1    ← a 1 Ft coupon marker, not an article
     eC00 MASTER GOOD KEDV.                   -1
    ÖSSZESEN:                          53 278 Ft    ← the block ends
    TID: S0000000               2026.10.12 10:38    ← local time
    TRSZ: 9323 PÉNZTÁR: 104    PÉNZTÁROS: 000000

There the unit price is the SHELF price (Egységár) and the discount goes to the
line's `discount`, never into the price. Both layouts are read by the same loop.

Rules, from three real receipts (2025-10 → 2026-04) and the szupermarket one:
  * the article lines plus the DRS deposit lines add up exactly to Összeg;
  * deposit lines are not articles. A deposit is 50 Ft per bottle of the article
    above it, and a pack's names its bottles ("DRS GÖNGYÖLEG 4 DB" = 200 after
    "COLA 4*0,33L"). More than one article's worth means a multi-buy: the
    article's amount is split that many ways (it must divide evenly, and the
    deposit must follow an article, or the receipt is unreadable);
  * a quantity row must follow a name-only row and multiply out exactly
    (`n DB * unit Ft/DB  amount`); a discount row must follow an article (or a
    MYSPAR KUPON marker, whose 1 Ft and its discount are kept out of the
    articles but counted in the reconciliation); an explicit quantity and the
    deposit after it must agree;
  * ANY other row inside the article block — a weight line, a quantity row of
    another unit, a negative amount on an article row — is a layout not yet
    seen: the receipt's prices are NOT imported (they could be a multi-buy total
    or a coupon price) and the receipt is reported as unreadable, so a real
    sample can teach the parser.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from io import BytesIO
from zoneinfo import ZoneInfo

from app.services.receipts import Receipt, ReceiptFormatError, ReceiptLine, to_decimal

SOURCE = "spar"

MAX_PDF_BYTES = 2 * 1024 * 1024  # a real one is ~25 KB: bounds the PDF parser's work
_MAX_PAGES = 4  # a real one has 1

_LOCAL_TZ = ZoneInfo("Europe/Budapest")

_SHOP = re.compile(r"\bSPAR\s+MAGYARORSZ[AÁ]G\b", re.I)
_BLOCK_START = re.compile(r"^-{2,}\s+\S.*\s+-{2,}$")  # ---- NEM ADÓÜGYI BIZONYLAT ----
_AMOUNT = r"(\d{1,3}(?:[  ]\d{3})*)"  # whole forints, "4 076"
# VAT code, name, at least two spaces, amount. The name may itself contain single
# spaces and digits ("COCA-COLA ZERO 4*0,33L", "DRS GÖNGYÖLEG 4 DB").
# The name may not END in a minus: "KUPON  -  100" is a negative row, not +100.
_ARTICLE = re.compile(rf"^([A-Z]\d\d)\s+(\S.*?[^\s-])\s{{2,}}{_AMOUNT}$")
# Szupermarket layout: a name-only row, then its quantity row ("6 DB * 239 Ft/DB").
_NAME_ONLY = re.compile(r"^([A-Z]\d\d)\s+(\S.*\S)$")
_QUANTITY = re.compile(rf"^(\d{{1,4}})\s+DB\s+\*\s+{_AMOUNT}\s+Ft/DB\s{{2,}}{_AMOUNT}$", re.I)
_DISCOUNT = re.compile(rf"^e[A-Z]\d\d\s+(\S.*?\S)\s{{2,}}-{_AMOUNT}$")
# The szupermarket layout's column header: its prices are SHELF prices (Egységár).
_COLUMNS = re.compile(r"^Menny\.\s+Me\.\s+Egységár\s+Érték$", re.I)
_HEADER = re.compile(r"^(?:-{3,}|ÁFA\s+Megnevezés)$", re.I)
_COUPON = re.compile(r"^MYSPAR\s+KUPON$", re.I)
_TOTAL = re.compile(rf"^(?:Összeg|ÖSSZESEN):\s+{_AMOUNT}\s*FT$", re.I)
_DEPOSIT = re.compile(r"^DRS\s+G[ÖO]NGY[ÖO]LEG\b(?:\s+(\d+)\s*DB)?", re.I)
DEPOSIT_PER_BOTTLE = Decimal(50)  # Ft, the Hungarian DRS deposit since 2024
# "2026.07.02.   09:05" on its own row, or "TID: S…   2026.10.12 10:38".
_WHEN = re.compile(r"(?:^|\s)(\d{4})\.(\d{2})\.(\d{2})\.?\s+(\d{1,2}):(\d{2})$")
_FIELD = re.compile(r"\b(TRSZ|PÉNZTÁR|NYUGTASZÁM):\s*(\S+)")


def pdf_text(data: bytes) -> str:
    """The text of a MySPAR receipt PDF. ReceiptFormatError on anything that is
    not a small, readable, unencrypted PDF."""
    from pypdf import PdfReader  # imported here: only the SPAR upload needs it

    if len(data) > MAX_PDF_BYTES:
        raise ReceiptFormatError("PDF too large for a receipt")
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise ReceiptFormatError("encrypted PDF")
        if not 0 < len(reader.pages) <= _MAX_PAGES:
            raise ReceiptFormatError("not a one-receipt PDF")
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except ReceiptFormatError:
        raise
    except Exception as exc:  # pypdf raises many types on a malformed file: a 422, never a 500
        raise ReceiptFormatError("unreadable PDF") from exc


def article_id(name: str) -> str:
    """The receipt has no article number: the name, spacing normalised, is the id."""
    return " ".join(name.split()).upper()


def _split_multibuy(
    lines: list[ReceiptLine], deposit: Decimal, bottles: int, *, after_article: bool
) -> int:
    """A deposit worth `count` articles right after one: it was bought `count`
    times. Turns that line into count × its unit price; returns 1 (an unreadable
    row) when the numbers do not fit together, so no price is guessed."""
    count, rest = divmod(deposit, DEPOSIT_PER_BOTTLE * bottles)
    if count == 1 and not rest:
        return 0  # one article's deposit: nothing to split
    if not after_article or rest or count < 1:
        return 1
    line = lines[-1]
    if line.quantity == count:
        return 0  # its quantity row already said so (szupermarket layout)
    unit, remainder = divmod(line.amount, count)
    if remainder or line.quantity != 1:
        return 1
    line.quantity = count
    line.unit_price = unit
    return 0


def parse_text(text: str) -> Receipt:
    rows = [row.strip() for row in text.splitlines()]
    if not any(_SHOP.search(row) for row in rows):
        raise ReceiptFormatError("not a SPAR receipt")
    try:
        start = next(i for i, row in enumerate(rows) if _BLOCK_START.match(row))
    except StopIteration:
        raise ReceiptFormatError("no article block on the receipt") from None

    lines: list[ReceiptLine] = []
    deposits = Decimal(0)
    coupons = Decimal(0)  # MYSPAR KUPON markers net of their discounts: not articles
    total: Decimal | None = None
    unknown = 0
    last = ""  # what a discount row applies to: "article", "coupon" or nothing
    pending = ""  # a name-only row waiting for its quantity row
    end = len(rows)
    shelf_prices = False

    def add(name: str, count: int, unit: Decimal, amount: Decimal) -> None:
        nonlocal deposits, coupons, unknown, last
        if deposit := _DEPOSIT.match(name):
            deposits += amount
            bottles = int(deposit.group(1) or 1) or 1
            unknown += _split_multibuy(lines, amount, bottles, after_article=last == "article")
            last = ""
        elif _COUPON.match(name):
            coupons += amount
            last = "coupon"
        else:
            lines.append(
                ReceiptLine(
                    article_id=article_id(name),
                    name=name,
                    quantity=Decimal(count),
                    unit_price=unit,
                    amount=amount,
                    weighed=False,
                )
            )
            last = "article"

    for i in range(start + 1, len(rows)):
        row = rows[i]
        if not row:
            continue
        if match := _TOTAL.match(row):
            total = to_decimal(match.group(1))
            end = i
            break
        if pending:
            name, pending = pending, ""
            if match := _QUANTITY.match(row):
                count = int(match.group(1))
                unit, amount = to_decimal(match.group(2)), to_decimal(match.group(3))
                if count < 1 or unit is None or amount is None or count * unit != amount:
                    unknown += 1
                    last = ""
                else:
                    add(name, count, unit, amount)
                continue
            unknown += 1  # a name without its quantity row; read this row on its own
            last = ""
        if _COLUMNS.match(row):
            shelf_prices = True
            continue
        if _HEADER.match(row):
            continue
        if match := _DISCOUNT.match(row):
            value = to_decimal(match.group(2))
            if value is None or last not in ("article", "coupon"):
                unknown += 1
            elif last == "article":
                lines[-1].discount += value
            else:
                coupons -= value
            continue  # `last` stays: the deposit after a discounted article is its own
        if match := _ARTICLE.match(row):
            amount = to_decimal(match.group(3))
            if amount is not None:
                add(" ".join(match.group(2).split()), 1, amount, amount)
                continue
        if match := _NAME_ONLY.match(row):
            pending = " ".join(match.group(2).split())
            continue
        unknown += 1
        last = ""
    if pending:
        unknown += 1
    if total is None:
        raise ReceiptFormatError("no Összeg on the receipt")

    fields: dict[str, str] = {}
    when: dt.datetime | None = None
    for row in rows[end + 1 :]:
        fields.update(_FIELD.findall(row))
        if when is None and (match := _WHEN.search(row)):
            y, mo, d, h, mi = (int(x) for x in match.groups())
            try:
                when = dt.datetime(y, mo, d, h, mi, tzinfo=_LOCAL_TZ)
            except ValueError:
                raise ReceiptFormatError("a receipt has no valid date") from None
    if when is None:
        raise ReceiptFormatError("a receipt has no valid date")

    # Register + transaction (+ receipt number, which the szupermarket layout does
    # not print) + time: what tells two receipts apart. Empty (= never
    # de-duplicated) unless the register and the transaction were both read.
    parts = [fields.get(k, "") for k in ("PÉNZTÁR", "TRSZ")]
    if receipt_no := fields.get("NYUGTASZÁM"):
        parts.append(receipt_no)
    ticket_id = "/".join([*parts, f"{when:%Y%m%d%H%M}"]) if all(parts) else ""
    return Receipt(
        ticket_id=ticket_id,
        date=when,
        lines=lines,
        subtotal=total - deposits - coupons,
        unreadable_rows=unknown,
        paid_prices=not shelf_prices,
    )


def parse_pdf(data: bytes) -> Receipt:
    return parse_text(pdf_text(data))
