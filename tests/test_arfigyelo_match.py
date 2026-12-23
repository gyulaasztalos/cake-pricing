"""Finding a SPAR / Auchan receipt article in the árfigyelő by name and shop, and
the chef's pick handing its component over to the daily sync.

The feed rows below are copied from the live árfigyelő (2026-12-09), trimmed to
the columns the app reads; each matcher rule is pinned by the case it came from.
"""

from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal
from io import BytesIO

import openpyxl
import pytest

from app.services.arfigyelo_match import FeedIndex

HEADER = [
    "Termék azonosító", "Termék név", "Kategória azonosító", "Kategória név",
    "Üzletlánc név", "Egység", "Kiszerelés", "Minimum ár", "Maximum ár",
]  # fmt: skip

# (id, name, category, chain, unit, pack, price)
ROWS = [
    (
        "5998200462344",
        "MIZO TEJFÖL 20% 330 g QQ",
        "Tejföl 20% zsírtart.",
        "Spar",
        "kg",
        "0,33",
        "449",
    ),
    (
        "5998200462344",
        "MIZO TEJFÖL 20% 330 g QQ",
        "Tejföl 20% zsírtart.",
        "Tesco",
        "kg",
        "0,33",
        "448",
    ),
    ("5998200487064", "Mizo tejföl 20% 400 g", "Tejföl 20% zsírtart.", "Spar", "kg", "0,4", "449"),
    ("5998200462320", "Mizo tejföl 12% 330 g", "Tejföl 12% zsírtart.", "Spar", "kg", "0,33", "465"),
    (
        "5998200999999",
        "Mizo tejföl 20% 330 g",
        "Tejföl 20% zsírtart.",
        "Auchan",
        "kg",
        "0,33",
        "399",
    ),
    (
        "4014500520544",
        "Zott Jogobella élőflórás, zsíros, mascarpone ízű joghurt 150 g",
        "Gyümölcsjoghurt",
        "Spar",
        "kg",
        "0,15",
        "158",
    ),
    (
        "5998200751134",
        "PÖTTYÖS GURU CITROMKRÉMMEL 0% HOZZ. CUKOR 30 g",
        "Túródesszert",
        "Spar",
        "kg",
        "0,03",
        "199",
    ),
    ("5998501351057", "Koronás porcukor 500 g", "Porcukor", "Spar", "kg", "0,5", "399"),
    ("5999033897709", "SPAR búzafinomliszt BL 55 1 kg", "Finomliszt", "Spar", "kg", "1", "196"),
    (
        "5999086455109",
        "Auchan Kedvenc friss tojás A osztály M méret 10 db",
        "Tojás",
        "Auchan",
        "db",
        "10",
        "999",
    ),
    (
        "5999086467010",
        "Auchan Kedvenc friss tojás A osztály M méret 10 db",
        "Tojás",
        "Auchan",
        "db",
        "10",
        "999",
    ),
    ("5999086453136", "Auchan Kedvenc UHT tej 2,8% 1 l", "Tartós tej", "Auchan", "l", "1", "349"),
    (
        "3245678704370",
        "Auchan Tipp baba lemosó tej 300 ml",
        "Babaápolás",
        "Auchan",
        "l",
        "0,3",
        "899",
    ),
    (
        "5999033897792",
        "S-Budget UHT habtejszín 30% 200 ml",
        "Habtejszín",
        "Spar",
        "l",
        "0,2",
        "359",
    ),
]


def _xlsx(rows=ROWS) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(HEADER)
    for pid, name, category, chain, unit, pack, price in rows:
        ws.append([pid, name, "1", category, chain, unit, pack, price, price])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture(scope="module")
def index() -> FeedIndex:
    return FeedIndex.from_xlsx(_xlsx())


def _ids(index, name, source):
    return [m.product.product_id for m in index.matches(name, source)]


# --- the matcher -------------------------------------------------------------


def test_reads_one_product_per_id_with_every_chain(index):
    mizo = index.products["5998200462344"]
    assert mizo.chains == {"spar", "tesco"}
    assert (mizo.pack, mizo.unit) == (Decimal(330), "g")
    assert index.catalog()["5998200462344"] == (Decimal(330), "g")


def test_only_the_receipts_own_shop(index):
    """The Auchan-only 'Mizo tejföl 20% 330 g' is not offered for a SPAR receipt."""
    assert "5998200999999" not in _ids(index, "MIZO TEJFÖL 20% 330G", "spar")
    assert _ids(index, "MIZO TEJFÖL 20% 330G", "auchan") == ["5998200999999"]
    assert _ids(index, "MIZO TEJFÖL 20% 330G", "lidl") == []  # not in the feed at all


def test_same_pack_first_other_packs_below_other_fat_left_out(index):
    ids = _ids(index, "MIZO TEJFÖL 20% 330G", "spar")
    assert ids == ["5998200462344", "5998200487064"]  # 330 g, then the 400 g pack
    assert "5998200462320" not in ids  # 12%: half the score, below the best by far


def test_the_product_type_must_be_on_the_receipt(index):
    """A mascarpone-flavoured yoghurt is not mascarpone; a dessert ending in
    'CUKOR' is not porcukor — but a 'BÚZAFINOMLISZT' is a Finomliszt."""
    assert _ids(index, "MASCARPONE 250G", "spar") == []
    assert _ids(index, "PORCUKOR 500G", "spar") == ["5998501351057"]
    assert _ids(index, "SPAR BÚZAFINOMLISZT 1KG", "spar") == ["5999033897709"]


def test_auchan_an_prefix_and_duplicate_eans(index):
    """'AN' is Auchan's own label; one product under two EANs is ONE option."""
    assert len(_ids(index, "AN 10DB M.A.TOJAS L", "auchan")) == 1


def test_a_percentage_the_product_lacks_ranks_it_out(index):
    assert _ids(index, "AN TEJ 2,8% 1L", "auchan") == ["5999086453136"]


def test_dotted_abbreviation(index):
    assert _ids(index, "S-BUDGET HABTEJSZ.30%", "spar") == ["5999033897792"]


# --- import, proposals, apply (Postgres) -------------------------------------

db = pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL")
SOON = dt.datetime.now(dt.UTC) + dt.timedelta(days=1)


@pytest.fixture
def session():
    from app.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


def _component(session, name, amount, price, unit="g"):
    from app.models import Component, ComponentPrice, Group

    gid = session.query(Group).filter_by(name="Töltelék").one().id
    c = Component(name=name, group_id=gid, unit=unit, type="ingredient")
    session.add(c)
    session.flush()
    session.add(
        ComponentPrice(
            component_id=c.id,
            base_amount=Decimal(amount),
            base_price=Decimal(price),
            effective_date=dt.datetime.now(dt.UTC) - dt.timedelta(days=30),
        )
    )
    session.commit()
    return c


def _import_spar(session, index, name="MIZO TEJFÖL 20% 330G", price="499"):
    from app.services import purchases
    from app.services.receipts import Receipt, ReceiptLine

    receipt = Receipt(
        ticket_id=f"spar-{name}",
        date=SOON,
        lines=[ReceiptLine(name, name, Decimal(1), Decimal(price), Decimal(price), False)],
        subtotal=Decimal(price),
    )
    feed_prices = {"5998200462344": Decimal(449)}  # 5998200487064: rows disagree
    purchases.import_receipts(
        session, "spar", [receipt], index.catalog(), feed_prices, matcher=index
    )
    session.commit()
    from app.models import PurchaseArticle

    return session.query(PurchaseArticle).filter_by(source="spar", external_id=name).one()


def _open_row(session, component):
    from app.models import ComponentPrice

    return (
        session.query(ComponentPrice)
        .filter_by(component_id=component.id, expiration_date=None)
        .one()
    )


@db
def test_import_stores_the_matches(clean_db, session, index):
    article = _import_spar(session, index)
    assert article.arfigyelo_id is None
    assert [(m["id"], m["pack"], m["unit"], m["price"]) for m in article.arfigyelo_matches] == [
        ("5998200462344", "330", "g", "449"),  # the median across chains
        ("5998200487064", "400", "g", None),  # rows disagree: no trusted price
    ]


@db
def test_linked_articles_are_searched_again_on_the_next_import(clean_db, session, index):
    """Articles linked before name matching existed get their options from ANY
    later import of the same shop, without being bought again."""
    from app.services import purchases

    article = _import_spar(session, index)
    tejfol = _component(session, "Tejföl", "330", "520")
    purchases.link(session, article, tejfol, Decimal(330))
    article.arfigyelo_matches = None
    session.commit()
    _import_spar(session, index, name="PORCUKOR 500G", price="399")
    session.refresh(article)
    assert article.arfigyelo_matches[0]["id"] == "5998200462344"


@db
def test_proposal_offers_rebased_options_and_none(clean_db, session, index):
    from app.services import purchases

    article = _import_spar(session, index)
    tejfol = _component(session, "Tejföl", "100", "150")  # 1,50 Ft / g
    purchases.link(session, article, tejfol, Decimal(330))
    session.commit()
    (mp,) = purchases.match_proposals(session)
    assert mp.component.id == tejfol.id
    assert [(o.product_id, o.base_amount, o.base_price, o.from_feed) for o in mp.options] == [
        ("5998200462344", Decimal(330), Decimal(449), True),
        ("5998200487064", Decimal(400), Decimal(600), False),  # current unit price × pack
    ]
    # The receipt price is still proposed: picking none keeps receipt pricing.
    (prop,), ids = purchases.proposals(session)
    assert prop.component.id == tejfol.id and ids == []


@db
def test_options_in_another_unit_are_not_offered(clean_db, session, index):
    from app.services import purchases

    article = _import_spar(session, index)
    tejfol = _component(session, "Tejföl", "1", "2", unit="db")
    purchases.link(session, article, tejfol, Decimal(1))
    session.commit()
    assert purchases.match_proposals(session) == []


@db
def test_picking_a_product_hands_the_component_over(clean_db, session, index):
    from app.services import purchases

    article = _import_spar(session, index)
    tejfol = _component(session, "Tejföl", "100", "150")
    purchases.link(session, article, tejfol, Decimal(330))
    session.commit()
    changed, ids = purchases.apply(
        session, {tejfol.id}, set(), {tejfol.id: "5998200462344"}
    )  # the receipt price is ticked too: the handover wins
    session.commit()
    assert (changed, ids) == (0, 1)
    session.refresh(tejfol)
    assert tejfol.product_id == "5998200462344"
    row = _open_row(session, tejfol)
    assert (row.base_amount, row.base_price) == (Decimal(330), Decimal(449))
    assert purchases.match_proposals(session) == []


@db
def test_an_id_that_was_not_offered_is_ignored(clean_db, session, index):
    from app.services import purchases

    article = _import_spar(session, index)
    tejfol = _component(session, "Tejföl", "100", "150")
    purchases.link(session, article, tejfol, Decimal(330))
    session.commit()
    assert purchases.apply(session, set(), set(), {tejfol.id: "5998200462320"}) == (0, 0)
    session.commit()
    session.refresh(tejfol)
    assert tejfol.product_id is None


@db
def test_page_shows_the_dropdown_and_the_post_applies_it(clean_db, session, index):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services import purchases

    article = _import_spar(session, index)
    tejfol = _component(session, "Tejföl", "100", "150")
    purchases.link(session, article, tejfol, Decimal(330))
    session.commit()
    client = TestClient(app)
    html = client.get("/purchases").text
    assert f'data-match="{tejfol.id}"' in html
    assert "egyik sem" in html
    assert f'value="{tejfol.id}:5998200462344"' in html
    option = html.split(f'value="{tejfol.id}:5998200462344"', 1)[1].split("</option>", 1)[0]
    # The árfigyelő's own name and its median price for its pack.
    assert option == ">MIZO TEJFÖL 20% 330 g QQ — 330 g = 449\xa0Ft"
    # One block: the receipt's price line first, the dropdown under it.
    block = html.split('data-proposal="price"', 1)[1].split("</li>", 1)[0]
    assert f'name="price" value="{tejfol.id}"' in block
    assert block.index("MIZO TEJFÖL 20% 330G") < block.index(f'data-match="{tejfol.id}"')
    resp = client.post(
        "/purchases/apply",
        data={"match": [f"{tejfol.id}:5998200462344", "junk", "x:1", ""]},
        follow_redirects=False,
    )
    assert resp.status_code == 303 and "ids=1" in resp.headers["location"]
    session.refresh(tejfol)
    assert tejfol.product_id == "5998200462344"


@db
def test_choosing_none_changes_nothing(clean_db, session, index):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services import purchases

    article = _import_spar(session, index)
    tejfol = _component(session, "Tejföl", "100", "150")
    purchases.link(session, article, tejfol, Decimal(330))
    session.commit()
    resp = TestClient(app).post("/purchases/apply", data={"match": [""]}, follow_redirects=False)
    assert "ids=0" in resp.headers["location"]
    session.refresh(tejfol)
    assert tejfol.product_id is None


@db
def test_matches_show_under_the_receipt_line_without_a_new_price(clean_db, session, index):
    """The current price is newer than the purchase, so there is no receipt price
    to tick — the block still opens with the receipt line, then the dropdown."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models import ComponentPrice
    from app.services import purchases

    article = _import_spar(session, index)
    tejfol = _component(session, "Tejföl", "100", "150")
    row = _open_row(session, tejfol)
    row.effective_date = SOON + dt.timedelta(days=1)  # priced after the purchase
    purchases.link(session, article, tejfol, Decimal(330))
    session.commit()
    assert purchases.proposals(session) == ([], [])
    html = TestClient(app).get("/purchases").text
    block = html.split('data-proposal="match-only"', 1)[1].split("</li>", 1)[0]
    assert 'name="price"' not in block
    assert block.index("MIZO TEJFÖL 20% 330G") < block.index(f'data-match="{tejfol.id}"')
    assert session.query(ComponentPrice).filter_by(component_id=tejfol.id).count() == 1


# --- one download, one read per upload --------------------------------------------


@pytest.fixture
def feed_calls(monkeypatch):
    """The import's view of the feed, with the download and the XLSX reads counted."""
    from app.routers import purchases as router
    from app.services import price_sync

    calls = {"download": 0, "read": 0, "fail": False}
    load = openpyxl.load_workbook

    def fetch(_url):
        calls["download"] += 1
        if calls["fail"]:
            raise OSError("no network")
        return _xlsx()

    def counted(*args, **kwargs):
        calls["read"] += 1
        return load(*args, **kwargs)

    monkeypatch.setattr(router, "_feed_cached", None)
    monkeypatch.setattr(price_sync, "fetch_xlsx", fetch)
    monkeypatch.setattr(openpyxl, "load_workbook", counted)
    return calls


def test_the_feed_is_read_once_and_kept_for_the_next_upload(feed_calls):
    """It was parsed twice per upload (~2 s each), and again for every receipt."""
    from app.routers import purchases as router
    from app.services import price_sync

    first = router._feed_catalog()
    assert (feed_calls["download"], feed_calls["read"]) == (1, 1)
    assert router._feed_catalog() is first
    assert feed_calls["download"] == 1

    # The single pass reads exactly what the two separate parsers read.
    packs, prices, index = first
    separate = FeedIndex.from_xlsx(_xlsx())
    assert index.products == separate.products and packs == separate.catalog()
    expected = {k: v.value for k, v in price_sync.parse_prices(_xlsx()).items() if v.reliable}
    assert prices == expected and prices


def test_the_kept_feed_expires_and_a_failure_is_not_kept(feed_calls, monkeypatch):
    from app.routers import purchases as router

    feed_calls["fail"] = True
    assert router._feed_catalog() is None
    feed_calls["fail"] = False
    assert router._feed_catalog() is not None  # retried at once
    assert feed_calls["download"] == 2

    monkeypatch.setattr(router, "_FEED_TTL", -1.0)
    assert router._feed_catalog() is not None
    assert feed_calls["download"] == 3


def test_parallel_uploads_share_one_download(feed_calls):
    from concurrent.futures import ThreadPoolExecutor

    from app.routers import purchases as router

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: router._feed_catalog(), range(4)))
    assert feed_calls["download"] == 1 and all(r is results[0] for r in results)
