"""Auchan receipts → purchase lines. The third source of the purchase import.

Input is the receipt PDF the Auchan app gives for one purchase made with the
Bizalomkártya: a text PDF (no scan, no OCR needed), the paper slip re-printed in
a monospace font over 2-3 pages (the article block may break across a page,
the last page is often blank), one text row per receipt row:

            MH Magyarország Kft.                    ← the company (any store)
             Auchan Példaváros                      ← the store: varies, never parsed
       -----       NYUGTA       -----               ← the article block starts
      ÁFA MEGNEVEZÉS                                ← column headers
    MENNYISÉG * EGYSÉGÁR                   ÉRTÉK
      C00 HELLMANNS CHILIS SZ.             1 219    ← VAT code, name, amount (1 piece)
     eC00 Bizalompont kedvezmény              -1    ← a discount on the line above
      A00 AN 10DB M.A.TOJAS L                       ← name only …
    3 db * 914 Ft/db                       2 742    ← … its quantity row
      E00 VISSZAVALTASI DIJ                  200    ← bottle deposit
    ÖSSZESEN:                          33 122 Ft    ← the block ends
    …card slip, loyalty block…
    Felhasználó 022001     Üzlet: 023Szám: 98815    ← store number, transaction
    Dátum: 2026.10.17.   Pénztár: 653 Idő: 18:21    ← register (and when it opened)
    NYUGTASZÁM:                       0018/00134
    2026.10.17.                            18:29    ← local time of the receipt

The same register layout as the SPAR szupermarket's (receipts_spar.py), so:
  * the amount is the SHELF price — a quantity of 1 is not printed, more is the
    `n db * unit Ft/db  amount` row under a name-only row, which must multiply
    out; discounts are their own rows and go to the line's `discount`, never into
    the price. So no "fizetett ár" badge;
  * no article number: the normalised name is the id. Auchan cuts names at 20
    characters, so different products can share one ("PP ORGANZA SZALAG GL" at
    299 and at 269 on one receipt) — import_receipts skips a name seen at two
    prices on one receipt rather than pick one.

Rules, from three real receipts (2026-10 → 2026-11, one store):
  * articles − discounts + deposits = ÖSSZESEN exactly;
  * a discount row follows its article (several may stack): `eC00 … -n` lowers
    it (Bizalompont kedvezmény, Bizalom bónusz kedv., a multi-buy promotion);
    `fC00 … n` (positive, seen once, +1 Ft) takes back part of the rounded
    loyalty-point discount and raises it again;
  * `VISSZAVALTASI DIJ` (bottle deposit) rows are not articles. Unlike SPAR's
    older layout they say nothing about the quantity — Auchan prints it — so a
    4-pack's 200 Ft deposit after a single line is just a deposit, never a split;
  * ANY other row inside the article block — a weight (kg) row, a negative
    amount on an article row, a discount after a deposit — is a layout not yet
    seen: the receipt's prices are NOT imported and it is reported as
    unreadable, so a real sample can teach the parser.

The shop is told by the word "Auchan" in the header, never by the city (one
chain, many stores): every store is the one source "auchan", whose article
names are chain-wide. The store NUMBER (Üzlet) goes into the ticket id, so the
same register and receipt numbers at two stores are never mistaken for one
receipt.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.services.receipts import (
    Receipt,
    ReceiptFormatError,
    ReceiptLine,
    article_id_from_name,
    pdf_text,
    to_decimal,
)

SOURCE = "auchan"

_LOCAL_TZ = ZoneInfo("Europe/Budapest")

_SHOP = re.compile(r"\bAuchan\b", re.I)  # "Auchan Budakalász": NOT "OKAUCHAN APP"
_BLOCK_START = re.compile(r"^-{3,}\s+NYUGTA\s+-{3,}$", re.I)
_HEADER = re.compile(r"^(?:-{3,}|ÁFA\s+MEGNEVEZÉS|MENNYISÉG\s+\*\s+EGYSÉGÁR\s+ÉRTÉK)$", re.I)
_AMOUNT = r"(\d{1,3}(?:[  ]\d{3})*)"  # whole forints, "2 742"
# VAT code, name, at least two spaces, amount. The name may not END in a minus:
# "X  -  100" is a negative row, not +100.
_ARTICLE = re.compile(rf"^([A-Z]\d\d)\s+(\S.*?[^\s-])\s{{2,}}{_AMOUNT}$")
_NAME_ONLY = re.compile(r"^([A-Z]\d\d)\s+(\S.*\S)$")
_QUANTITY = re.compile(rf"^(\d{{1,4}})\s+db\s+\*\s+{_AMOUNT}\s+Ft/db\s{{2,}}{_AMOUNT}$", re.I)
# e = a discount (negative), f = a discount taken back (positive).
_DISCOUNT = re.compile(rf"^([ef])[A-Z]\d\d\s+(\S.*?\S)\s{{2,}}(-?){_AMOUNT}$")
_DEPOSIT = re.compile(r"^VISSZAV[AÁ]LT[AÁ]SI\s+D[IÍ]J$", re.I)
_TOTAL = re.compile(rf"^ÖSSZESEN:\s+{_AMOUNT}\s*Ft$", re.I)
_WHEN = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})\.\s+(\d{1,2}):(\d{2})$")
_STORE = re.compile(r"\bÜzlet:\s*(\d+)")
_REGISTER = re.compile(r"\bPénztár:\s*(\d+)")
_RECEIPT_NO = re.compile(r"^NYUGTASZÁM:\s*(\S+)$")


def recognises(text: str) -> bool:
    """Is this PDF text an Auchan receipt? Read from the header (above the
    article block), where the store line says "Auchan <city>"."""
    for row in text.splitlines():
        row = row.strip()
        if _BLOCK_START.match(row):
            return False
        if _SHOP.search(row):
            return True
    return False


def parse_text(text: str) -> Receipt:
    if not recognises(text):
        raise ReceiptFormatError("not an Auchan receipt")
    rows = [row.strip() for row in text.splitlines()]
    try:
        start = next(i for i, row in enumerate(rows) if _BLOCK_START.match(row))
    except StopIteration:
        raise ReceiptFormatError("no article block on the receipt") from None

    lines: list[ReceiptLine] = []
    deposits = Decimal(0)
    total: Decimal | None = None
    unknown = 0
    after_article = False  # may a discount row come now?
    pending = ""  # a name-only row waiting for its quantity row
    end = len(rows)

    def add(name: str, count: int, unit: Decimal, amount: Decimal) -> None:
        nonlocal deposits, after_article
        if _DEPOSIT.match(name):
            deposits += amount
            after_article = False
            return
        lines.append(
            ReceiptLine(
                article_id=article_id_from_name(name),
                name=name,
                quantity=Decimal(count),
                unit_price=unit,
                amount=amount,
                weighed=False,
            )
        )
        after_article = True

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
                    after_article = False
                else:
                    add(name, count, unit, amount)
                continue
            unknown += 1  # a name without its quantity row; read this row on its own
            after_article = False
        if _HEADER.match(row):
            continue
        if match := _DISCOUNT.match(row):
            kind, _, minus, raw = match.groups()
            value = to_decimal(raw)
            if value is None or not after_article or (kind == "e") != (minus == "-"):
                unknown += 1
            else:
                lines[-1].discount += value if kind == "e" else -value
            continue  # still after the article: discounts stack
        if match := _ARTICLE.match(row):
            amount = to_decimal(match.group(3))
            if amount is not None:
                add(" ".join(match.group(2).split()), 1, amount, amount)
                continue
        if match := _NAME_ONLY.match(row):
            pending = " ".join(match.group(2).split())
            continue
        unknown += 1
        after_article = False
    if pending:
        unknown += 1
    if total is None:
        raise ReceiptFormatError("no ÖSSZESEN on the receipt")

    store = register = receipt_no = ""
    when: dt.datetime | None = None
    for row in rows[end + 1 :]:
        if match := _STORE.search(row):
            store = match.group(1)
        if match := _REGISTER.search(row):
            register = match.group(1)
        if match := _RECEIPT_NO.match(row):
            receipt_no = match.group(1)
        if when is None and (match := _WHEN.match(row)):
            y, mo, d, h, mi = (int(x) for x in match.groups())
            try:
                when = dt.datetime(y, mo, d, h, mi, tzinfo=_LOCAL_TZ)
            except ValueError:
                raise ReceiptFormatError("a receipt has no valid date") from None
    if when is None:
        raise ReceiptFormatError("a receipt has no valid date")

    # Store + register + receipt number + time: what tells two receipts apart,
    # across stores too. Empty (= never de-duplicated) unless all were read.
    parts = [store, register, receipt_no]
    ticket_id = "/".join([*parts, f"{when:%Y%m%d%H%M}"]) if all(parts) else ""
    return Receipt(
        ticket_id=ticket_id,
        date=when,
        lines=lines,
        subtotal=total - deposits,
        unreadable_rows=unknown,
    )


def parse_pdf(data: bytes) -> Receipt:
    return parse_text(pdf_text(data))
