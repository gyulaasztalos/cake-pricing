"""SPAR receipts (MySPAR "Megosztás" PDFs): the parser, the PDF layer, matching
and the multi-file upload.

The fixture is INVENTED content in the real layout (three real receipts,
2025-10 → 2026-04, were read to learn it; none is in the repo — they carry the
store, register and receipt numbers). The PDF is built from it at test time
with WeasyPrint, which pypdf reads back as the same monospace rows the MySPAR
PDFs give.
"""

from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal
from html import escape
from pathlib import Path

import pytest

from app.services import purchases, receipts_spar
from app.services.receipts import MAX_PDF_BYTES, MAX_PDF_PAGES, ReceiptFormatError

FIXTURE = Path(__file__).parent / "fixtures" / "spar_receipt_hu.txt"
TEXT = FIXTURE.read_text(encoding="utf-8")
needs_db = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)


def _pdf(text: str = TEXT, pages: int = 1) -> bytes:
    from weasyprint import HTML

    body = "".join(
        f"<pre style='font-family: monospace; font-size: 9pt; break-after: page'>"
        f"{escape(text)}</pre>"
        for _ in range(pages)
    )
    return HTML(string=body).write_pdf()


def _with_rows(*rows: str) -> str:
    """The fixture with extra rows in the article block, before Összeg."""
    return TEXT.replace("Összeg:", "\n".join(rows) + "\nÖsszeg:", 1)


# --- parser ---------------------------------------------------------------------


def test_lines_and_deposits_add_up_to_osszeg():
    receipt = receipts_spar.parse_text(TEXT)
    assert receipt.reconciles
    assert receipt.unreadable_rows == 0
    assert receipt.subtotal == Decimal(5194 - 250)  # deposits are not articles
    assert [ln.name for ln in receipt.lines] == [
        "MASCARPONE 250G",
        "S-BUDGET TÚRÓ 500G",
        "COCA-COLA ZERO 4*0,33L",
        "CUKORDEKOR VÉRES SZEM25G",
        "SPAR HAMB.MELSZKR.290G",
        "NATURAQUA ÁSV.VÍZ 1,5L",
    ]


def test_a_line_is_one_piece_at_the_amount_paid():
    line = receipts_spar.parse_text(TEXT).lines[3]
    assert (line.quantity, line.unit_price, line.amount) == (Decimal(1), Decimal(1499), 1499)
    assert not line.weighed


def test_the_name_is_the_article_id():
    """No article number is printed: spacing differences must not split an article."""
    assert receipts_spar.parse_text(TEXT).lines[0].article_id == "MASCARPONE 250G"
    assert receipts_spar.article_id(" mascarpone   250g ") == "MASCARPONE 250G"


def test_date_is_local_budapest_time_and_ticket_id_is_set():
    receipt = receipts_spar.parse_text(TEXT)
    assert receipt.date == dt.datetime(2026, 7, 2, 7, 5, tzinfo=dt.UTC)  # CEST = UTC+2
    assert receipt.ticket_id == "101/123456/0001/00001/202607020905"


def test_without_its_numbers_a_receipt_gets_no_id_and_is_never_deduplicated():
    assert receipts_spar.parse_text(TEXT.replace("TRSZ:123456", "")).ticket_id == ""


@pytest.mark.parametrize(
    "row",
    [
        "     2 X 199",  # a quantity line: the next amount would be a multi-buy total
        " C00 MYSPAR KUPON                       -100",  # a coupon: negative
        " C00 MYSPAR KUPON                   -    100",  # negative, sign spaced off
        "0,564 KG X 999 FT/KG",  # a weighed line
    ],
)
def test_an_unseen_row_marks_the_receipt_unreadable(row):
    receipt = receipts_spar.parse_text(_with_rows(row))
    assert receipt.unreadable_rows == 1


def _multibuy(article: str, deposit: str) -> str:
    """A receipt holding one article row and the deposit row after it."""
    total = sum(int(r.rsplit("  ", 1)[1].replace(" ", "")) for r in (article, deposit))
    head, tail = TEXT.split("Összeg:", 1)
    block_start = head.index("---- NEM ADÓÜGYI BIZONYLAT ----") + 31
    tail = tail.split("\n", 1)[1]
    return (
        f"{head[:block_start]}\n{article}\n{deposit}\n"
        f"Összeg:                             {total:,} FT\n{tail}".replace(",", " ")
    )


def test_a_multibuy_is_read_back_from_its_bottle_deposit():
    """Real receipt: NATURAQUA 1 194 then DRS 300 = six bottles at 199."""
    receipt = receipts_spar.parse_text(
        _multibuy(" C00 NATURAQUA ÁSV.VÍZ 1,5L            1 194", " E00 DRS GÖNGYÖLEG         300")
    )
    assert receipt.unreadable_rows == 0 and receipt.reconciles
    line = receipt.lines[0]
    assert (line.quantity, line.unit_price, line.amount) == (6, Decimal(199), Decimal(1194))


def test_a_pack_bought_twice_is_split_by_its_named_bottle_count():
    receipt = receipts_spar.parse_text(
        _multibuy(
            " C00 COCA-COLA ZERO 4*0,33L            1 998", " E00 DRS GÖNGYÖLEG 4 DB         400"
        )
    )
    assert (receipt.lines[0].quantity, receipt.lines[0].unit_price) == (2, Decimal(999))


def test_one_packs_deposit_changes_nothing():
    line = receipts_spar.parse_text(TEXT).lines[2]  # COLA 4*0,33L + DRS 4 DB 200
    assert (line.quantity, line.unit_price) == (1, Decimal(999))


@pytest.mark.parametrize(
    ("article", "deposit"),
    [
        (" C00 NATURAQUA ÁSV.VÍZ 1,5L            1 195", " E00 DRS GÖNGYÖLEG         300"),
        (" C00 NATURAQUA ÁSV.VÍZ 1,5L              199", " E00 DRS GÖNGYÖLEG          75"),
    ],
)
def test_a_deposit_that_does_not_fit_makes_the_receipt_unreadable(article, deposit):
    assert receipts_spar.parse_text(_multibuy(article, deposit)).unreadable_rows == 1


def test_a_multibuy_deposit_after_no_article_is_unreadable():
    text = _with_rows(" E00 DRS GÖNGYÖLEG                       100")  # follows a deposit
    assert receipts_spar.parse_text(text).unreadable_rows == 1


@pytest.mark.parametrize(
    "text",
    [
        "Bármi más szöveg\nÖsszeg: 100 FT",  # not SPAR
        TEXT.replace("---- NEM ADÓÜGYI BIZONYLAT ----", "NEM ADÓÜGYI BIZONYLAT"),
        TEXT.replace("Összeg:", "Végösszeg:"),
        TEXT.replace("2026.07.02.", "2026.13.02."),
        TEXT.replace("2026.07.02.", "július 2."),
    ],
)
def test_other_text_is_refused(text):
    with pytest.raises(ReceiptFormatError):
        receipts_spar.parse_text(text)


# --- the szupermarket layout (quantity rows, discount rows, ÖSSZESEN) -------------

SUPER = (Path(__file__).parent / "fixtures" / "spar_receipt_hu_szupermarket.txt").read_text(
    encoding="utf-8"
)


def _super_with(old: str, new: str) -> str:
    assert old in SUPER
    return SUPER.replace(old, new, 1)


def test_the_szupermarket_layout_reads_and_reconciles():
    receipt = receipts_spar.parse_text(SUPER)
    assert receipt.unreadable_rows == 0
    assert receipt.reconciles  # lines − discounts + deposits + coupon net = ÖSSZESEN
    assert [ln.name for ln in receipt.lines] == [
        "NATURAQUA ÁSV.VÍZ 1,5L",
        "MASCARPONE 250G",
        "COCA-COLA ZERO 4*0,33L",
        "S-BUDGET TÚRÓ 500G",
        "SPAR MÉLYALMOS TOJÁS10DB",
    ]  # no DRS, no MYSPAR KUPON


def test_a_quantity_row_gives_the_shelf_price_and_the_discount_stays_out_of_it():
    water, _, _, turo, _ = receipts_spar.parse_text(SUPER).lines
    assert (water.quantity, water.unit_price, water.amount) == (6, 199, 1194)
    assert water.discount == 300  # the "KEDV." row: never folded into the price
    assert (turo.quantity, turo.unit_price, turo.discount) == (2, 719, 288)


def test_szupermarket_date_and_ticket_id():
    receipt = receipts_spar.parse_text(SUPER)
    assert receipt.date == dt.datetime(2026, 10, 12, 8, 38, tzinfo=dt.UTC)  # CEST
    assert receipt.ticket_id == "101/4321/0001/00002/202610121038"
    # Without a receipt number, the register + transaction + time still identify it.
    no_number = _super_with("NYUGTASZÁM: 0001/00002\n", "")
    assert receipts_spar.parse_text(no_number).ticket_id == "101/4321/202610121038"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # a quantity row that does not multiply out
        ("6 DB * 199 Ft/DB                       1 194", "6 DB * 199 Ft/DB   1 200"),
        # a name with no quantity row after it
        ("6 DB * 199 Ft/DB                       1 194\n", ""),
        # a weighed quantity row: not seen yet
        ("2 DB * 719 Ft/DB                       1 438", "2,000 KG * 719 Ft/KG   1 438"),
        # a quantity row with no name above it
        ("  A00 SPAR MÉLYALMOS TOJÁS10DB           889", "2 DB * 1 Ft/DB   2"),
        # a discount with no article above it (a deposit is not one)
        (
            "  E00 DRS GÖNGYÖLEG 4 DB                 200",
            "  E00 DRS GÖNGYÖLEG 4 DB                 200\n eC00 VALAMI KEDV.   -100",
        ),
        # an explicit quantity the deposit contradicts
        ("6 DB * 50 Ft/DB                          300", "5 DB * 50 Ft/DB   250"),
    ],
)
def test_szupermarket_rows_that_do_not_fit_make_it_unreadable(old, new):
    assert receipts_spar.parse_text(_super_with(old, new)).unreadable_rows >= 1


def test_szupermarket_multipack_bought_once_is_not_split():
    """Code review: the deposit split (an older-layout guess) read a single 6-pack
    at 1 194 Ft as 6 × 199 — six times too cheap. Here the quantity is printed."""
    text = _super_with(
        "  C00 NATURAQUA ÁSV.VÍZ 1,5L\n6 DB * 199 Ft/DB                       1 194",
        "  C00 NATURAQUA 6X1,5L                 1 194",
    )
    receipt = receipts_spar.parse_text(text)
    assert receipt.unreadable_rows == 0 and receipt.reconciles
    line = receipt.lines[0]
    assert (line.name, line.quantity, line.unit_price) == (
        "NATURAQUA 6X1,5L",
        1,
        Decimal(1194),
    )


def test_szupermarket_two_packs_and_their_deposit_agree():
    text = _super_with(
        "  C00 COCA-COLA ZERO 4*0,33L           1 197\n"
        "  E00 DRS GÖNGYÖLEG 4 DB                 200",
        "  C00 COCA-COLA ZERO 4*0,33L\n2 DB * 1 197 Ft/DB                     2 394\n"
        "  E00 DRS GÖNGYÖLEG\n8 DB * 50 Ft/DB                          400",
    )
    receipt = receipts_spar.parse_text(text)
    line = next(ln for ln in receipt.lines if ln.name.startswith("COCA"))
    assert receipt.unreadable_rows == 0
    assert (line.quantity, line.unit_price) == (2, Decimal(1197))


def test_szupermarket_pdf_round_trip():
    receipt = receipts_spar.parse_pdf(_pdf(SUPER))
    assert receipt.unreadable_rows == 0 and receipt.reconciles and len(receipt.lines) == 5


@needs_db
def test_a_szupermarket_receipt_imports_the_shelf_price(clean_db, session, client):
    resp = _post(client, ("s.pdf", _pdf(SUPER), "application/pdf"))
    assert resp.status_code == 303 and "unreadable=0" in resp.headers["location"]
    found = _articles(session)
    assert found[("spar", "NATURAQUA ÁSV.VÍZ 1,5L")] == Decimal(199)  # not (1194 − 300) / 6
    assert found[("spar", "S-BUDGET TÚRÓ 500G")] == Decimal(719)
    assert not any("KUPON" in name or "DRS" in name for _, name in found)


# --- the PDF layer ----------------------------------------------------------------


def test_pdf_round_trip():
    receipt = receipts_spar.parse_pdf(_pdf())
    assert receipt.reconciles and len(receipt.lines) == 6


@pytest.mark.parametrize(
    "data",
    [
        b"%PDF-1.7\nnot really a pdf",
        b"%PDF-" + b"0" * (MAX_PDF_BYTES + 1),
    ],
)
def test_broken_or_oversized_pdf_is_a_format_error(data):
    with pytest.raises(ReceiptFormatError):
        receipts_spar.parse_pdf(data)


def test_a_many_page_pdf_is_not_a_receipt():
    with pytest.raises(ReceiptFormatError):
        receipts_spar.parse_pdf(_pdf(pages=MAX_PDF_PAGES + 1))


# --- matching --------------------------------------------------------------------


def test_pack_from_a_spar_name():
    assert purchases.pack_from_name("COCA-COLA ZERO 4*0,33L") == (Decimal(1320), "ml")
    assert purchases.pack_from_name("SPAR MÉLYALMOS TOJÁS10DB") == (Decimal(10), "db")
    assert purchases.pack_from_name("CUKORDEKOR VÉRES SZEM25G") == (Decimal(25), "g")


def test_spar_brand_words_do_not_count():
    assert purchases.similarity("S-BUDGET TÚRÓ 500G", "Túró") == 1.0
    assert purchases.similarity("SPAR NATUR*PUR TEJSZÍN 200ML", "Tejszín") == 1.0


def test_the_cut_name_rule_uses_the_shops_print_limit():
    """An 18-character SPAR name is complete; at Lidl it would be cut."""
    name = "MANDULA ORLEMENY X"  # 18 characters, ends in a lone word
    assert "x" in purchases._abbreviated(name, purchases.NAME_LIMITS["lidl"])
    assert "x" not in purchases._abbreviated(name, purchases.NAME_LIMITS["spar"])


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
        "/purchases/import",
        files=[("files", f) for f in files],
        follow_redirects=False,
    )


def _articles(session):
    from app.models import PurchaseArticle

    return {
        (a.source, a.external_id): a.last_unit_price for a in session.query(PurchaseArticle).all()
    }


@needs_db
def test_upload_of_several_pdfs_imports_each_receipt_once(clean_db, session, client):
    later = TEXT.replace("TRSZ:123456", "TRSZ:123457").replace("2026.07.02.", "2026.07.09.")
    later = later.replace("899", "949").replace("5 194", "5 244")
    resp = _post(
        client,
        ("a.pdf", _pdf(), "application/pdf"),
        ("b.pdf", _pdf(later), "application/pdf"),
        ("a copy.pdf", _pdf(), "application/pdf"),  # shared twice: counted once
    )
    assert resp.status_code == 303
    assert "receipts=2&" in resp.headers["location"]
    found = _articles(session)
    assert found[("spar", "MASCARPONE 250G")] == Decimal(949)  # the later purchase
    assert ("spar", "DRS GÖNGYÖLEG") not in found
    page = client.get(resp.headers["location"])
    assert 'data-result="imported"' in page.text and "2026-07-09" in page.text


@needs_db
def test_lidl_json_and_spar_pdf_in_one_upload(clean_db, session, client):
    import json

    lidl = (Path(__file__).parent / "fixtures" / "lidl_ticket_hu.json").read_bytes()
    body = json.dumps({"source": "lidl.hu", "tickets": [json.loads(lidl)]}).encode()
    resp = _post(
        client, ("lidl.json", body, "application/json"), ("s.pdf", _pdf(), "application/pdf")
    )
    assert resp.status_code == 303
    assert {source for source, _ in _articles(session)} == {"lidl", "spar"}


@needs_db
def test_an_unreadable_receipt_imports_no_price_and_is_reported(clean_db, session, client):
    resp = _post(client, ("q.pdf", _pdf(_with_rows("     2 X 199")), "application/pdf"))
    assert resp.status_code == 303
    assert "unreadable=1" in resp.headers["location"]
    assert _articles(session) == {}
    page = client.get(resp.headers["location"])
    assert "még nem ismer" in page.text and "2026-07-02 09:05" in page.text  # which one


@needs_db
def test_a_spar_price_is_marked_as_paid_not_shelf(clean_db, session, client):
    resp = _post(client, ("s.pdf", _pdf(), "application/pdf"))
    page = client.get("/purchases?q=mascarpone")
    assert resp.status_code == 303 and "data-paid-price" in page.text


def test_only_the_older_layout_prints_paid_prices():
    assert receipts_spar.parse_text(TEXT).paid_prices
    assert not receipts_spar.parse_text(SUPER).paid_prices


@needs_db
def test_a_szupermarket_price_is_a_shelf_price_with_no_badge(clean_db, session, client):
    resp = _post(client, ("s.pdf", _pdf(SUPER), "application/pdf"))
    page = client.get("/purchases?q=mascarpone")
    assert resp.status_code == 303
    assert "MASCARPONE 250G" in page.text and "data-paid-price" not in page.text


@needs_db
def test_a_newer_shelf_price_clears_the_badge(clean_db, session, client):
    from app.models import PurchaseArticle

    _post(client, ("old.pdf", _pdf(), "application/pdf"))  # 2026-07-02, paid price
    _post(client, ("new.pdf", _pdf(SUPER), "application/pdf"))  # 2026-10-12, shelf price
    article = session.query(PurchaseArticle).filter_by(external_id="MASCARPONE 250G").one()
    assert (article.last_unit_price, article.paid_price) == (Decimal(949), False)


@needs_db
def test_one_bad_file_refuses_the_whole_upload(clean_db, session, client):
    resp = _post(
        client,
        ("good.pdf", _pdf(), "application/pdf"),
        ("<b>bad</b>.pdf", b"%PDF-1.7 broken", "application/pdf"),
    )
    assert resp.status_code == 422
    assert "(&lt;b&gt;bad&lt;/b&gt;.pdf)" in resp.text  # named, and escaped
    assert _articles(session) == {}


# --- the iOS Shortcut endpoint (POST /api/purchases/receipts) -------------------------

API = "/api/purchases/receipts"


@pytest.fixture
def api(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "receipts_token", "test-receipts-token")
    return client, {"Authorization": "Bearer test-receipts-token"}


def test_the_receipt_api_is_off_without_a_configured_token(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "receipts_token", "")
    assert client.post(API, content=_pdf()).status_code == 503


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "test-receipts-token"}],
)
def test_the_receipt_api_refuses_a_missing_or_wrong_token(api, headers):
    client, _ = api
    assert client.post(API, content=_pdf(), headers=headers).status_code == 401


@needs_db
def test_a_shared_pdf_is_imported(clean_db, session, api):
    client, token = api
    resp = client.post(API, content=_pdf(), headers={**token, "Content-Type": "application/pdf"})
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.text.startswith("1 nyugta beolvasva:")
    assert "Vásárlások" in resp.text  # where to review the price changes
    assert ("spar", "MASCARPONE 250G") in _articles(session)


@needs_db
def test_the_import_is_committed_before_the_answer(clean_db, api, monkeypatch):
    """The Shortcut reads 200 as done, so the commit cannot wait for teardown."""
    from app.routers import purchases as router

    order: list[str] = []
    real = router.PlainTextResponse

    def spy(*args, **kwargs):
        order.append("respond")
        return real(*args, **kwargs)

    real_commit = router.Session.commit

    def commit(self):
        order.append("commit")
        return real_commit(self)

    monkeypatch.setattr(router, "PlainTextResponse", spy)
    monkeypatch.setattr(router.Session, "commit", commit)
    client, token = api
    assert client.post(API, content=_pdf(), headers=token).status_code == 200
    assert order.index("commit") < order.index("respond")


@needs_db
def test_an_unreadable_receipt_is_reported_in_the_text(clean_db, session, api):
    client, token = api
    resp = client.post(API, content=_pdf(_with_rows("     2 X 199")), headers=token)
    assert resp.status_code == 200
    assert "még nem ismer" in resp.text and "2026-07-02 09:05" in resp.text
    assert _articles(session) == {}


@needs_db
def test_an_unreachable_arfigyelo_is_mentioned(clean_db, api, monkeypatch):
    from app.routers import purchases as router

    monkeypatch.setattr(router, "_feed_catalog", lambda: None)
    client, token = api
    resp = client.post(API, content=_pdf(), headers=token)
    assert resp.status_code == 200 and "árfigyelő most nem elérhető" in resp.text


@pytest.mark.parametrize("data", [b"not a pdf", b"%PDF-1.7 broken", b'{"tickets": []}'])
def test_anything_but_a_spar_pdf_is_refused(api, data):
    client, token = api
    resp = client.post(API, content=data, headers=token)
    assert resp.status_code == 422
    assert "nem MySPAR vagy Auchan nyugta" in resp.text


def test_the_pdf_page_bound_still_applies(api):
    client, token = api
    assert client.post(API, content=_pdf(pages=MAX_PDF_PAGES + 1), headers=token).status_code == 422


def test_the_size_bound_applies_with_and_without_a_content_length(api):
    client, token = api
    big = b"%PDF-" + b"0" * MAX_PDF_BYTES
    resp = client.post(API, content=big, headers=token)
    assert resp.status_code == 413 and "túl nagy" in resp.text
    # Chunked (no Content-Length): the streamed read must stop at the bound too.
    chunks = (big[i : i + 65536] for i in range(0, len(big), 65536))
    assert client.post(API, content=chunks, headers=token).status_code == 413
