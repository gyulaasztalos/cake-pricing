"""Auchan receipts (the Auchan app's receipt PDFs): the parser, the PDF layer,
matching, and the upload / Shortcut paths.

The fixture is INVENTED content in the real layout (three real receipts,
2026-10 → 2026-11, were read to learn it; none is in the repo — they carry the
store, register, card and receipt numbers). The PDF is built from it at test
time with WeasyPrint, over several pages like the real ones.
"""

from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal
from html import escape
from pathlib import Path

import pytest

from app.services import purchases, receipts_auchan
from app.services.receipts import ReceiptFormatError

FIXTURES = Path(__file__).parent / "fixtures"
TEXT = (FIXTURES / "auchan_receipt_hu.txt").read_text(encoding="utf-8")
SPAR = (FIXTURES / "spar_receipt_hu_szupermarket.txt").read_text(encoding="utf-8")
needs_db = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)


def _pdf(text: str = TEXT, break_before: str = "  C00 KRISTALYCUKOR 1KG") -> bytes:
    """Like the real ones: the article block breaks across a page, and the last
    page is blank."""
    from weasyprint import HTML

    head, sep, tail = text.partition(break_before)
    pages = [head, sep + tail] if sep else [text]
    body = "".join(
        f"<pre style='font-family: monospace; font-size: 9pt; break-after: page'>"
        f"{escape(page)}</pre>"
        for page in pages
    )
    return HTML(string=body + "<p>&nbsp;</p>").write_pdf()


def _with(old: str, new: str, text: str = TEXT) -> str:
    assert old in text
    return text.replace(old, new, 1)


# --- parser ---------------------------------------------------------------------


def test_articles_discounts_and_deposits_add_up_to_osszesen():
    receipt = receipts_auchan.parse_text(TEXT)
    assert receipt.unreadable_rows == 0
    assert receipt.reconciles
    assert receipt.subtotal == Decimal(9688 - 500)  # deposits are not articles
    assert [ln.name for ln in receipt.lines] == [
        "MASCARPONE 250G",
        "AN 10DB M.A.TOJAS L",
        "KRISTALYCUKOR 1KG",
        "HABTEJSZIN 30% 500ML",
        "ETCSOKOLADE 100G",
        "SZENTK. CSENDES 1,5L",
        "COCA-COLA ZERO4X0.33",
        "PP ORGANZA SZALAG GL",
        "PP ORGANZA SZALAG GL",
    ]  # no VISSZAVALTASI DIJ


def test_prices_are_shelf_prices_and_discounts_stay_out_of_them():
    receipt = receipts_auchan.parse_text(TEXT)
    mascarpone, eggs, sugar, cream, choc, water, cola, _, _ = receipt.lines
    assert (mascarpone.quantity, mascarpone.unit_price, mascarpone.discount) == (1, 899, 2)
    assert (eggs.quantity, eggs.unit_price, eggs.amount, eggs.discount) == (3, 914, 2742, 1)
    assert (sugar.quantity, sugar.unit_price, sugar.discount) == (2, 350, 0)
    assert (cream.unit_price, cream.discount) == (1499, 300)  # Bizalom bónusz
    assert (water.quantity, water.unit_price, water.discount) == (6, 239, 240)  # promotion
    assert not receipt.paid_prices  # no "fizetett ár" badge
    assert not any(ln.weighed for ln in receipt.lines)
    # An f row takes back 1 Ft of a rounded loyalty discount: it RAISES the line.
    assert (choc.unit_price, choc.discount) == (699, -1)


def test_a_packs_deposit_after_a_single_line_is_never_a_split():
    """Auchan prints the quantity: 200 Ft after a 4-pack is one pack's bottles,
    not four packs (SPAR's older layout would split there)."""
    cola = receipts_auchan.parse_text(TEXT).lines[6]
    assert (cola.quantity, cola.unit_price, cola.amount) == (1, 1189, 1189)


def test_the_name_is_the_article_id():
    assert receipts_auchan.parse_text(TEXT).lines[1].article_id == "AN 10DB M.A.TOJAS L"


def test_date_is_local_budapest_time_and_ticket_id_carries_the_store():
    receipt = receipts_auchan.parse_text(TEXT)
    assert receipt.date == dt.datetime(2026, 11, 20, 9, 5, tzinfo=dt.UTC)  # CET = UTC+1
    assert receipt.ticket_id == "099/601/0001/00001/202611201005"
    other_store = _with("Üzlet: 099", "Üzlet: 042")
    assert receipts_auchan.parse_text(other_store).ticket_id.startswith("042/601/")


@pytest.mark.parametrize(
    "drop", ["Üzlet: 099", "Pénztár: 601", "NYUGTASZÁM:                       0001/00001"]
)
def test_without_its_numbers_a_receipt_gets_no_id_and_is_never_deduplicated(drop):
    assert receipts_auchan.parse_text(_with(drop, "")).ticket_id == ""


def test_the_city_plays_no_part():
    """One chain, many stores: another store's receipt reads the same."""
    other = TEXT.replace("Példaváros", "Másikfalu").replace("PÉLDAVÁROS", "MÁSIKFALU")
    a, b = receipts_auchan.parse_text(TEXT), receipts_auchan.parse_text(other)
    assert [ln.article_id for ln in a.lines] == [ln.article_id for ln in b.lines]


def test_recognised_by_the_auchan_header_only():
    assert receipts_auchan.recognises(TEXT)
    assert not receipts_auchan.recognises(SPAR)
    # The OKAUCHAN app line in the footer is not the shop's header.
    assert not receipts_auchan.recognises(_with("Auchan Példaváros", "Példaváros"))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # a weighed quantity row: not seen yet
        ("2 db * 350 Ft/db                         700", "0,512 kg * 1 299 Ft/kg   665"),
        # a quantity row that does not multiply out
        ("2 db * 350 Ft/db                         700", "2 db * 350 Ft/db   701"),
        # a name with no quantity row after it
        ("2 db * 350 Ft/db                         700\n", ""),
        # a discount after a deposit, not an article
        (
            "  E00 VISSZAVALTASI DIJ                  200",
            "  E00 VISSZAVALTASI DIJ                  200\n eC00 Valami kedv.   -100",
        ),
        # an e row that is not negative, an f row that is
        (" eC00 Bizalompont kedvezmény              -2", " eC00 Bizalompont kedvezmény   2"),
        (" fC00 Bizalompont kedvezmény               1", " fC00 Bizalompont kedvezmény  -1"),
        # a negative amount on an article row
        ("  C00 MASCARPONE 250G                    899", "  C00 MASCARPONE 250G   -899"),
        # a row of no known shape
        ("  C00 MASCARPONE 250G                    899", "VALAMI ÚJ SOR"),
    ],
)
def test_rows_that_do_not_fit_make_it_unreadable(old, new):
    assert receipts_auchan.parse_text(_with(old, new)).unreadable_rows >= 1


@pytest.mark.parametrize(
    "text",
    [
        SPAR,  # a SPAR receipt
        TEXT.replace("ÖSSZESEN:", "Összes:"),  # no total
        TEXT.replace("       -----       NYUGTA       -----\n", ""),  # no article block
        TEXT.replace("2026.11.20.                            10:05", "november 20."),  # no date
        TEXT.replace("2026.11.20.                            10:05", "2026.13.20.   10:05"),
    ],
)
def test_other_text_is_refused(text):
    with pytest.raises(ReceiptFormatError):
        receipts_auchan.parse_text(text)


# --- the PDF layer ----------------------------------------------------------------


def test_pdf_round_trip_across_a_page_break():
    from io import BytesIO

    from pypdf import PdfReader

    data = _pdf()
    assert len(PdfReader(BytesIO(data)).pages) == 3  # split block + a blank page
    receipt = receipts_auchan.parse_pdf(data)
    assert receipt.unreadable_rows == 0 and receipt.reconciles and len(receipt.lines) == 9


# --- matching --------------------------------------------------------------------


def test_auchans_own_label_does_not_count():
    assert purchases.similarity("AN 10DB M.A.TOJAS L", "Tojás") == 1.0
    assert purchases.similarity("KRISTALYCUKOR 1KG", "Kristálycukor") == 1.0


def test_a_20_character_auchan_name_is_cut():
    limit = purchases.NAME_LIMITS["auchan"]
    assert "haz" in purchases._abbreviated("MASCARPONE TEJSZ HAZ", limit)  # 20: cut
    assert "ha" not in purchases._abbreviated("MASCARPONE TEJSZ HA", limit)  # 19: whole


# --- importing (DB) ----------------------------------------------------------------


@pytest.fixture
def session():
    from app.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.routers import purchases as router

    monkeypatch.setattr(router, "_feed_catalog", lambda: ({}, {}, None))
    return TestClient(app)


def _post(client, *files):
    return client.post(
        "/purchases/import", files=[("files", f) for f in files], follow_redirects=False
    )


def _articles(session):
    from app.models import PurchaseArticle

    return {
        (a.source, a.external_id): a.last_unit_price for a in session.query(PurchaseArticle).all()
    }


@needs_db
def test_an_auchan_receipt_imports_shelf_prices(clean_db, session, client):
    resp = _post(client, ("Példaváros_2026-11-20-10-05_nyugta.pdf", _pdf(), "application/pdf"))
    assert resp.status_code == 303 and "unreadable=0" in resp.headers["location"]
    found = _articles(session)
    assert found[("auchan", "AN 10DB M.A.TOJAS L")] == Decimal(914)
    assert found[("auchan", "SZENTK. CSENDES 1,5L")] == Decimal(239)  # not (1434 − 240) / 6
    assert not any("VISSZAVALTASI" in name for _, name in found)
    page = client.get("/purchases?q=mascarpone")
    assert "MASCARPONE 250G" in page.text and "data-paid-price" not in page.text
    latest = client.get("/purchases").text
    assert 'data-source="auchan"' in latest and "2026-11-20" in latest


@needs_db
def test_one_cut_name_at_two_prices_on_one_receipt_is_not_priced(clean_db, session, client):
    """PP ORGANZA SZALAG GL at 299 and at 269: two products, no way to tell
    which is which. Neither price is taken."""
    _post(client, ("a.pdf", _pdf(), "application/pdf"))
    assert ("auchan", "PP ORGANZA SZALAG GL") not in _articles(session)


@needs_db
def test_spar_and_auchan_pdfs_in_one_upload(clean_db, session, client):
    resp = _post(
        client,
        ("spar.pdf", _pdf(SPAR, break_before="\0"), "application/pdf"),
        ("auchan.pdf", _pdf(), "application/pdf"),
    )
    assert resp.status_code == 303
    assert {source for source, _ in _articles(session)} == {"spar", "auchan"}
    assert ("spar", "MASCARPONE 250G") in _articles(session)
    assert ("auchan", "MASCARPONE 250G") in _articles(session)  # one name, two shops


@needs_db
def test_a_receipt_shared_twice_counts_once_but_another_stores_does_not(clean_db, session, client):
    other_store = _with("Üzlet: 099", "Üzlet: 042")
    resp = _post(
        client,
        ("a.pdf", _pdf(), "application/pdf"),
        ("a copy.pdf", _pdf(), "application/pdf"),
        ("b.pdf", _pdf(other_store), "application/pdf"),
    )
    assert "receipts=2&" in resp.headers["location"]


@needs_db
def test_an_unreadable_auchan_receipt_imports_no_price(clean_db, session, client):
    weighed = _with("2 db * 350 Ft/db                         700", "0,512 kg * 1 367 Ft/kg   700")
    resp = _post(client, ("w.pdf", _pdf(weighed), "application/pdf"))
    assert "unreadable=1" in resp.headers["location"]
    assert _articles(session) == {}


@needs_db
def test_the_shortcut_endpoint_takes_an_auchan_pdf(clean_db, session, client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "receipts_token", "test-receipts-token")
    resp = client.post(
        "/api/purchases/receipts",
        content=_pdf(),
        headers={"Authorization": "Bearer test-receipts-token"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.text.startswith("1 nyugta beolvasva:")
    assert ("auchan", "MASCARPONE 250G") in _articles(session)
