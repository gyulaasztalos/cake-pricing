"""Vásárlások against Postgres: importing, the one-price-source rule, proposals,
applying them as temporal price changes, and the page's routes."""

from __future__ import annotations

import datetime as dt
import json
import os
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services.receipts import Receipt, ReceiptLine

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)

FIXTURE = Path(__file__).parent / "fixtures" / "lidl_ticket_hu.json"
DAY = dt.timedelta(days=1)
# Purchases are dated in the FUTURE relative to the seeded prices, so "newer than
# the current price" holds regardless of the DB container's clock skew.
SOON = dt.datetime.now(dt.UTC) + DAY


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
def client():
    from app.main import app

    return TestClient(app)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """The import asks the árfigyelő which articles it publishes; never for real."""
    from app.routers import purchases as router

    monkeypatch.setattr(
        router,
        "_feed_catalog",
        lambda: ({"lidl-0059587": (Decimal(250), "g")}, {"lidl-0059587": Decimal(509)}, None),
    )


def _component(session, name, amount, price, *, unit="g", product_id=None, active=True):
    from app.models import Component, ComponentPrice, Group

    gid = session.query(Group).filter_by(name="Töltelék").one().id
    c = Component(
        name=name, group_id=gid, unit=unit, type="ingredient", product_id=product_id, active=active
    )
    session.add(c)
    session.flush()
    if price is not None:
        session.add(
            ComponentPrice(
                component_id=c.id,
                base_amount=Decimal(amount),
                base_price=Decimal(price),
                effective_date=dt.datetime.now(dt.UTC) - 30 * DAY,
            )
        )
    session.commit()
    return c


def _receipt(when, *lines):
    return Receipt(
        ticket_id=f"r{when:%Y%m%d%H%M%S}-" + "-".join(line[0] for line in lines),
        date=when,
        lines=[
            ReceiptLine(art, name, Decimal(1), Decimal(price), Decimal(price), weighed)
            for art, name, price, weighed in lines
        ],
        subtotal=sum((Decimal(p) for _a, _n, p, _w in lines), Decimal(0)),
    )


VAJ_FEED = {"lidl-0059587": (Decimal(250), "g")}


def _import(session, *receipts, feed=None, feed_prices=None):
    from app.services import purchases

    result = purchases.import_receipts(
        session, "lidl", receipts, dict(feed or {}), dict(feed_prices or {})
    )
    session.commit()
    return result


def _article(session, external_id):
    from app.models import PurchaseArticle

    return session.query(PurchaseArticle).filter_by(external_id=external_id).one()


def _link(session, external_id, component, pack, guessed=False):
    from app.services import purchases

    article = _article(session, external_id)
    purchases.link(session, article, component, Decimal(pack), guessed=guessed)
    session.commit()


def _open_price(session, component):
    from app.models import ComponentPrice

    session.expire_all()
    return (
        session.query(ComponentPrice)
        .filter_by(component_id=component.id, expiration_date=None)
        .one()
    )


# --- import -------------------------------------------------------------------------


def test_import_keeps_one_row_per_article_with_its_latest_shelf_price(clean_db, session):
    result = _import(
        session,
        _receipt(SOON - 2 * DAY, ("6009177", "MASCARPONE", "649", False)),
        _receipt(SOON, ("6009177", "MASCARPONE", "699", False)),
    )
    assert (result.receipts, result.new_articles) == (2, 1)
    art = _article(session, "6009177")
    assert (art.last_unit_price, art.last_purchase_at) == (Decimal(699), SOON)


def test_reimporting_an_older_or_overlapping_export_changes_nothing(clean_db, session):
    _import(session, _receipt(SOON, ("6009177", "MASCARPONE", "699", False)))
    result = _import(session, _receipt(SOON - 5 * DAY, ("6009177", "MASCARPONE", "599", False)))
    assert (result.new_articles, result.updated_articles) == (0, 0)
    assert _article(session, "6009177").last_unit_price == Decimal(699)


def test_import_flags_articles_the_arfigyelo_publishes(clean_db, session):
    from app.services import purchases

    receipt = _receipt(SOON, ("0059587", "PILOS VAJ", "499", False), ("6009177", "MASC", "699", 0))
    _import(session, receipt, feed=VAJ_FEED)
    vaj = _article(session, "0059587")
    assert (vaj.arfigyelo_id, vaj.arfigyelo_pack, vaj.arfigyelo_unit) == (
        "lidl-0059587",
        Decimal(250),
        "g",
    )
    assert _article(session, "6009177").arfigyelo_id is None
    # Árfigyelő unreachable (None): the last known flags are kept, not wiped.
    purchases.import_receipts(session, "lidl", [receipt], None)
    session.commit()
    assert _article(session, "0059587").arfigyelo_id == "lidl-0059587"


def test_no_receipt_is_stored(clean_db, session):
    from sqlalchemy import inspect

    _import(session, _receipt(SOON, ("6009177", "MASCARPONE", "699", False)))
    tables = set(inspect(session.get_bind()).get_table_names())
    assert not {t for t in tables if "receipt" in t or "ticket" in t}


# --- proposals ------------------------------------------------------------------------


def test_linked_component_gets_the_receipt_price_scaled_to_its_base(clean_db, session):
    from app.services import purchases

    masc = _component(session, "Mascarpone", "1000", "2800")  # priced per kg
    _import(session, _receipt(SOON, ("6009177", "MASCARPONE", "699", False)))
    _link(session, "6009177", masc, "250")
    (prop,), ids = purchases.proposals(session)
    assert ids == []
    assert (prop.old_price, prop.new_price, prop.suspicious) == (
        Decimal(2800),
        Decimal(2796),  # 699 × 1000 / 250
        False,
    )


def test_arfigyelo_components_are_never_priced_from_receipts(clean_db, session):
    from app.services import purchases

    vaj = _component(session, "Vaj", "250", "449", product_id="lidl-0059587")
    _import(session, _receipt(SOON, ("0059587", "PILOS VAJ", "499", False)))
    _link(session, "0059587", vaj, "250")
    assert purchases.proposals(session) == ([], [])
    assert vaj not in purchases.eligible_components(session)


def test_article_in_the_feed_proposes_the_termek_azonosito_instead(clean_db, session):
    from app.services import purchases

    vaj = _component(session, "Vaj", "250", "449")
    _import(session, _receipt(SOON, ("0059587", "PILOS VAJ", "499", False)), feed=VAJ_FEED)
    _link(session, "0059587", vaj, "250")
    prices, (idp,) = purchases.proposals(session)
    assert prices == []  # the sync will price it; a receipt price would be overwritten
    assert (idp.component.id, idp.arfigyelo_id, idp.usable) == (vaj.id, "lidl-0059587", True)


def test_handover_rebases_the_component_to_the_feeds_pack(clean_db, session):
    """The real case: Tojás is priced per 1 egg, Lidl's árfigyelő row is a 30-egg
    pack. The sync writes the PACK price against the base amount, so handing it
    over without rebasing would price one egg at 1 759 Ft from the next sync."""
    from app.services import purchases

    eggs = _component(session, "Tojás", "1", "85", unit="db")
    feed = {"lidl-0003031": (Decimal(30), "db")}
    _import(session, _receipt(SOON, ("0003031", "FRISS TOJÁS 30DB", "1759", False)), feed=feed)
    _link(session, "0003031", eggs, "1", guessed=True)
    _, (idp,) = purchases.proposals(session)
    assert (idp.base_amount, idp.base_price) == (Decimal(30), Decimal(2550))  # 30 × 85
    assert purchases.apply(session, set(), {eggs.id}) == (0, 1)
    session.commit()
    row = _open_price(session, eggs)
    assert (row.base_amount, row.base_price) == (Decimal(30), Decimal(2550))
    session.refresh(eggs)
    assert eggs.product_id == "lidl-0003031"


def test_handover_keeps_the_current_unit_price_not_an_old_receipt(clean_db, session):
    """The receipt may be years old; an offer saved before the next sync would be
    priced with it for good. The rebase changes the base, never the unit price."""
    from app.services import purchases

    pears = _component(session, "Körte", "500", "550")  # 1,10 Ft / g today
    feed = {"lidl-0080298": (Decimal(1000), "g")}
    old_receipt = _receipt(SOON - 900 * DAY, ("0080298", "KÖRTE KG PIROS", "499", True))
    _import(session, old_receipt, feed=feed)
    _link(session, "0080298", pears, "1000")
    purchases.apply(session, set(), {pears.id})
    session.commit()
    row = _open_price(session, pears)
    assert (row.base_amount, row.base_price) == (Decimal(1000), Decimal(1100))  # not 499


def test_handover_of_an_unpriced_component_uses_the_receipt(clean_db, session):
    from app.services import purchases

    banana = _component(session, "Banán", None, None)  # never priced
    feed = {"lidl-0080000": (Decimal(1000), "g")}
    _import(session, _receipt(SOON, ("0080000", "BANÁN KG", "699", True)), feed=feed)
    _link(session, "0080000", banana, "1000")
    purchases.apply(session, set(), {banana.id})
    session.commit()
    row = _open_price(session, banana)
    assert (row.base_amount, row.base_price) == (Decimal(1000), Decimal(699))


def test_handover_in_a_different_unit_is_refused_and_receipts_keep_pricing(clean_db, session):
    """The real case: 'Tej' is kept in g, the árfigyelő lists Lidl's milk in ml.
    The handover is refused — and the component must not lose receipt pricing
    too, or it would have no price source at all."""
    from app.services import purchases

    milk = _component(session, "Tej", "1000", "250")
    feed = {"lidl-0002501": (Decimal(1000), "ml")}
    _import(session, _receipt(SOON, ("0002501", "UHT TEJ 2,8%", "315", False)), feed=feed)
    _link(session, "0002501", milk, "1000")
    (prop,), (idp,) = purchases.proposals(session)
    assert idp.usable is False
    assert (prop.component.id, prop.new_price) == (milk.id, Decimal(315))
    assert purchases.apply(session, {milk.id}, {milk.id}) == (1, 0)
    session.commit()
    session.refresh(milk)
    assert milk.product_id is None
    assert _open_price(session, milk).base_price == Decimal(315)


def test_a_line_without_a_shelf_price_is_never_imported_or_proposed(clean_db, session):
    from app.services import purchases

    masc = _component(session, "Mascarpone", "250", "700")
    _import(session, _receipt(SOON - DAY, ("6009177", "MASCARPONE", "699", False)))
    _import(session, _receipt(SOON, ("6009177", "MASCARPONE", "0", False)))  # broken line
    assert _article(session, "6009177").last_unit_price == Decimal(699)
    _link(session, "6009177", masc, "250")
    (prop,), _ = purchases.proposals(session)
    assert prop.new_price == Decimal(699)


def test_suggestions_skip_fuzzy_look_alikes(clean_db, session):
    """The 3-letter-fragment index (10 s → <1 s per page view) skips pairs that
    share no word part; on the real history every such match was wrong."""
    from app.services import purchases

    _component(session, "Tojás", "10", "899", unit="db")
    _component(session, "Korona", "1", "955", unit="db")
    _import(
        session,
        _receipt(
            SOON,
            ("0001", "TOAST KENYÉR", "549", False),
            ("0002", "KONYHAI TÖRLŐKENDŐ", "899", False),
            ("0003", "FRISS TOJÁS 30DB", "1759", False),
        ),
    )
    found = {s.article.name for s in purchases.link_suggestions(session, purchases.WEAK_MATCH)}
    assert found == {"FRISS TOJÁS 30DB"}


def test_import_runs_off_the_event_loop():
    """It downloads + parses the árfigyelő XLSX: as `async def` it froze the app."""
    import inspect

    from app.routers import purchases as router

    assert not inspect.iscoroutinefunction(router.import_file)


def test_a_purchase_older_than_the_current_price_proposes_nothing(clean_db, session):
    from app.services import purchases

    masc = _component(session, "Mascarpone", "250", "700")  # priced 30 days ago
    _import(session, _receipt(SOON - 40 * DAY, ("6009177", "MASCARPONE", "649", False)))
    _link(session, "6009177", masc, "250")
    assert purchases.proposals(session) == ([], [])


def test_the_latest_purchase_among_linked_articles_wins(clean_db, session):
    from app.services import purchases

    eggs = _component(session, "Tojás", "10", "899", unit="db")
    _import(
        session,
        _receipt(SOON - DAY, ("0003819", "FRISS TOJÁS 18 M", "1549", False)),
        _receipt(SOON, ("6409712", "BIO TOJÁS A OSZT.M", "699", False)),
    )
    _link(session, "0003819", eggs, "18")
    _link(session, "6409712", eggs, "6")
    (prop,), _ = purchases.proposals(session)
    assert (prop.article.external_id, prop.new_price) == ("6409712", Decimal(1165))


def test_weighed_article_price_is_per_kg(clean_db, session):
    from app.services import purchases

    banana = _component(session, "Banán", "1000", "600")
    _import(session, _receipt(SOON, ("0080000", "BANÁN KG", "699", True)))
    _link(session, "0080000", banana, "1000")  # weighed: the shelf price is per 1000 g
    (prop,), _ = purchases.proposals(session)
    assert prop.new_price == Decimal(699)


def test_a_per_gram_component_keeps_its_fillers(clean_db, session):
    from app.services import purchases

    vanilla = _component(session, "Vanília aroma", "1", "0.25")  # priced per 1 g
    _import(session, _receipt(SOON, ("0008951", "VANÍLIA AROMA", "299", False)))
    _link(session, "0008951", vanilla, "38")
    (prop,), _ = purchases.proposals(session)
    assert prop.new_price == Decimal("7.87")  # 299 / 38, not rounded to 8


def test_a_jump_beyond_fifty_percent_is_proposed_but_not_ticked(clean_db, session):
    from app.services import purchases

    bueno = _component(session, "Kinder Bueno", "43", "360")
    _import(session, _receipt(SOON, ("6404343", "KINDER BUENO", "799", False)))
    _link(session, "6404343", bueno, "43")  # really a multipack: 2.2x, which 3x missed
    (prop,), _ = purchases.proposals(session)
    assert (prop.new_price, prop.suspicious, prop.ticked) == (Decimal(799), True, False)


def test_a_guessed_pack_is_never_preticked_until_confirmed(clean_db, session, client):
    from app.models import PurchaseLink
    from app.services import purchases

    choc = _component(session, "Fehércsoki", "100", "600")
    _import(session, _receipt(SOON, ("0019545", "FEHÉR CSOKOLÁDÉ", "519", False)))
    _link(session, "0019545", choc, "100", guessed=True)
    (prop,), _ = purchases.proposals(session)
    assert (prop.suspicious, prop.pack_guessed, prop.ticked) == (False, True, False)
    link_id = session.query(PurchaseLink).one().id
    client.post(f"/purchases/links/{link_id}/pack", data={"pack": "100"})  # confirmed
    session.expire_all()
    (prop,), _ = purchases.proposals(session)
    assert prop.ticked


def test_same_price_and_inactive_components_propose_nothing(clean_db, session):
    from app.services import purchases

    same = _component(session, "Mascarpone", "250", "699")
    off = _component(session, "Régi mascarpone", "250", "500", active=False)
    _import(session, _receipt(SOON, ("6009177", "MASCARPONE", "699", False)))
    _link(session, "6009177", same, "250")
    _link(session, "6009177", off, "250")
    assert purchases.proposals(session) == ([], [])


# --- apply ------------------------------------------------------------------------------


def test_apply_writes_only_the_ticked_changes_as_temporal_rows(clean_db, session):
    from app.models import ComponentPrice
    from app.services import purchases

    masc = _component(session, "Mascarpone", "250", "700")
    choc = _component(session, "Fehércsoki", "100", "600")
    vaj = _component(session, "Vaj", "250", "449")
    _import(
        session,
        _receipt(SOON, ("6009177", "MASCARPONE", "649", False)),
        _receipt(SOON, ("0019545", "FEHÉR CSOKOLÁDÉ", "519", False)),
        _receipt(SOON, ("0059587", "PILOS VAJ", "499", False)),
        feed=VAJ_FEED,
    )
    _link(session, "6009177", masc, "250")
    _link(session, "0019545", choc, "100")
    _link(session, "0059587", vaj, "250")

    changed, ids = purchases.apply(session, {masc.id}, {vaj.id})
    session.commit()
    assert (changed, ids) == (1, 1)
    assert _open_price(session, masc).base_price == Decimal(649)
    assert _open_price(session, choc).base_price == Decimal(600)  # unticked: untouched
    rows = session.query(ComponentPrice).filter_by(component_id=masc.id).all()
    assert len(rows) == 2 and sum(r.expiration_date is None for r in rows) == 1  # append-only
    session.refresh(vaj)
    assert vaj.product_id == "lidl-0059587"  # handed over to the daily sync
    row = _open_price(session, vaj)  # rebased to the feed's pack at the CURRENT unit price
    assert (row.base_amount, row.base_price) == (Decimal(250), Decimal(449))


def test_apply_recomputes_and_ignores_ids_that_are_not_proposals(clean_db, session):
    from app.services import purchases

    vaj = _component(session, "Vaj", "250", "449", product_id="aldi-1")
    assert purchases.apply(session, {vaj.id, 999999}, {vaj.id}) == (0, 0)
    session.commit()
    session.refresh(vaj)
    assert vaj.product_id == "aldi-1"


# --- routes -------------------------------------------------------------------------------


def _upload(client, payload):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return client.post(
        "/purchases/import",
        files={"files": ("lidl.json", body, "application/json")},
        follow_redirects=False,
    )


def test_upload_import_and_page_shows_suggestions(clean_db, session, client):
    _component(session, "Mascarpone", "250", "700")
    ticket = json.loads(FIXTURE.read_text(encoding="utf-8"))
    resp = _upload(client, {"source": "lidl.hu", "tickets": [ticket]})
    assert resp.status_code == 303
    page = client.get(resp.headers["location"])
    assert page.status_code == 200
    assert 'data-result="imported"' in page.text
    assert 'data-article="0112233"' in page.text  # MASCARPONE → suggested
    assert _article(session, "0059587").arfigyelo_id == "lidl-0059587"  # stubbed feed


def test_upload_of_a_wrong_file_is_refused_without_writing(clean_db, session, client):
    from app.models import PurchaseArticle

    for body in (b"not json", b'{"tables": {}}', b"\xff\xfe"):
        resp = _upload(client, body)
        assert resp.status_code == 422
        assert "cp-pi-error" in resp.text
    assert session.query(PurchaseArticle).count() == 0


def test_link_form_links_ignores_and_skips_bad_rows(clean_db, session, client):
    from app.models import PurchaseLink

    masc = _component(session, "Mascarpone", "250", "700")
    arfig = _component(session, "Vaj", "250", "449", product_id="lidl-0059587")
    _import(
        session,
        _receipt(
            SOON,
            ("6009177", "MASCARPONE", "649", False),
            ("0002066", "PIR. ARANY CSEMEGE", "759", False),
            ("0019545", "FEHÉR CSOKOLÁDÉ", "519", False),
            ("0059587", "PILOS VAJ", "499", False),
        ),
    )
    a, b, c, d = (_article(session, x).id for x in ("6009177", "0002066", "0019545", "0059587"))
    resp = client.post(
        "/purchases/links",
        data={
            "article": [str(a), str(b), str(c), str(d), "x", "999999"],
            f"component_{a}": str(masc.id),
            f"pack_{a}": "250",
            f"guess_{a}": "1",  # the prefill was kept
            f"ignore_{b}": "1",
            f"component_{c}": str(masc.id),
            f"pack_{c}": "0,0001",  # rounds to 0: refused
            f"component_{d}": str(arfig.id),  # árfigyelő-owned: not eligible
            f"pack_{d}": "250",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert "linked=1&" in location and "skipped=1" in location  # the 0,0001 pack is reported
    links = session.query(PurchaseLink).all()
    assert [(ln.article_id, ln.component_id, ln.pack_amount, ln.pack_guessed) for ln in links] == [
        (a, masc.id, Decimal("250.000"), True)
    ]
    assert _article(session, "0002066").ignored is True


def test_apply_route_and_link_maintenance(clean_db, session, client):
    from app.models import PurchaseLink

    masc = _component(session, "Mascarpone", "250", "700")
    _import(session, _receipt(SOON, ("6009177", "MASCARPONE", "649", False)))
    _link(session, "6009177", masc, "250")
    page = client.get("/purchases")
    assert 'data-proposal="price"' in page.text

    resp = client.post("/purchases/apply", data={"price": [str(masc.id)]}, follow_redirects=False)
    assert resp.status_code == 303
    assert _open_price(session, masc).base_price == Decimal(649)

    link_id = session.query(PurchaseLink).one().id
    client.post(f"/purchases/links/{link_id}/pack", data={"pack": "abc"})  # ignored
    client.post(f"/purchases/links/{link_id}/pack", data={"pack": "500"})
    session.expire_all()
    assert session.get(PurchaseLink, link_id).pack_amount == Decimal(500)
    assert client.post(f"/purchases/links/{link_id}/delete").status_code == 200  # after redirect
    session.expire_all()
    assert session.query(PurchaseLink).count() == 0
    assert client.post("/purchases/links/999999/delete").status_code == 404


def test_export_bundle_round_trips_the_purchase_tables(clean_db, session):
    from app.models import PurchaseArticle, PurchaseLink
    from app.services import portability

    masc = _component(session, "Mascarpone", "250", "700")
    _import(session, _receipt(SOON, ("6009177", "MASCARPONE", "649", False)))
    _link(session, "6009177", masc, "250")
    bundle = portability.export_bundle(session)
    assert len(bundle["tables"]["purchase_articles"]) == 1
    portability.import_bundle(session, bundle)
    session.commit()
    assert session.query(PurchaseArticle).count() == 1
    assert session.query(PurchaseLink).one().pack_amount == Decimal(250)


# --- 1.28.8 feedback: árfigyelő price on handover, new components, search ------------


def test_handover_takes_the_arfigyelo_price_not_the_receipt(clean_db, session):
    """Owner, testing 1.28.8: a component handed to the árfigyelő must carry the
    árfigyelő's price at once — not the receipt's, not the old unit price."""
    from app.services import purchases

    eggs = _component(session, "Tojás", "1", "85", unit="db")
    _import(
        session,
        _receipt(SOON, ("0003031", "FRISS TOJÁS 30DB", "2749", False)),
        feed={"lidl-0003031": (Decimal(30), "db")},
        feed_prices={"lidl-0003031": Decimal(1759)},
    )
    assert _article(session, "0003031").arfigyelo_price == Decimal(1759)
    _link(session, "0003031", eggs, "30")
    _, (idp,) = purchases.proposals(session)
    assert (idp.base_amount, idp.base_price, idp.from_feed) == (Decimal(30), Decimal(1759), True)
    purchases.apply(session, set(), {eggs.id})
    session.commit()
    row = _open_price(session, eggs)
    assert (row.base_amount, row.base_price) == (Decimal(30), Decimal(1759))


def test_untrusted_feed_price_falls_back_to_the_current_unit_price(clean_db, session):
    from app.services import purchases

    eggs = _component(session, "Tojás", "1", "85", unit="db")
    _import(
        session,
        _receipt(SOON, ("0003031", "FRISS TOJÁS 30DB", "2749", False)),
        feed={"lidl-0003031": (Decimal(30), "db")},  # published, but no trusted price
    )
    _link(session, "0003031", eggs, "30")
    _, (idp,) = purchases.proposals(session)
    assert (idp.base_price, idp.from_feed) == (Decimal(2550), False)


def test_upload_stores_the_feeds_price(clean_db, session, client):
    ticket = json.loads(FIXTURE.read_text(encoding="utf-8"))
    _upload(client, {"source": "lidl.hu", "tickets": [ticket]})
    assert _article(session, "0059587").arfigyelo_price == Decimal(509)  # stubbed feed


def test_new_component_from_a_receipt_article(clean_db, session, client):
    from app.models import Component, ComponentPrice, Group, PurchaseLink

    _import(session, _receipt(SOON, ("0132584", "KÓKUSZOLAJ 500ML", "999", False)))
    art = _article(session, "0132584")
    gid = session.query(Group).filter_by(name="Töltelék").one().id
    resp = client.post(
        "/purchases/links",
        data={
            "article": [str(art.id)],
            f"component_{art.id}": "new",
            f"newname_{art.id}": "Kókuszolaj",
            f"newgroup_{art.id}": str(gid),
            f"newunit_{art.id}": "ml",
            f"pack_{art.id}": "500",
        },
        follow_redirects=False,
    )
    assert "created=1" in resp.headers["location"]
    comp = session.query(Component).filter_by(name="Kókuszolaj").one()
    assert (comp.group_id, comp.unit, comp.type, comp.product_id) == (gid, "ml", "ingredient", None)
    price = session.query(ComponentPrice).filter_by(component_id=comp.id).one()
    assert (price.base_amount, price.base_price) == (Decimal(500), Decimal(999))
    link = session.query(PurchaseLink).one()
    assert (link.component_id, link.pack_amount, link.pack_guessed) == (comp.id, 500, False)


def test_new_component_of_a_published_article_is_born_on_the_arfigyelo(clean_db, session):
    from app.models import ComponentPrice, Group
    from app.services import purchases

    _import(
        session,
        _receipt(SOON, ("0052366", "LAKTÓZM.HABTEJSZÍN", "399", False)),
        feed={"lidl-0052366": (Decimal(200), "g")},
        feed_prices={"lidl-0052366": Decimal(379)},
    )
    gid = session.query(Group).filter_by(name="Töltelék").one().id
    comp = purchases.create_component(
        session,
        _article(session, "0052366"),
        name="Laktózmentes habtejszín",
        group_id=gid,
        unit="g",
        pack=Decimal(200),
    )
    session.commit()
    price = session.query(ComponentPrice).filter_by(component_id=comp.id).one()
    assert comp.product_id == "lidl-0052366"
    assert (price.base_amount, price.base_price) == (Decimal(200), Decimal(379))


def test_new_component_rows_missing_a_field_are_reported_not_created(clean_db, session, client):
    from app.models import Component, Group

    _import(session, _receipt(SOON, ("0132584", "KÓKUSZOLAJ 500ML", "999", False)))
    art = _article(session, "0132584")
    gid = str(session.query(Group).filter_by(name="Töltelék").one().id)
    base = {"article": [str(art.id)], f"component_{art.id}": "new", f"pack_{art.id}": "500"}
    for extra in (
        {f"newname_{art.id}": "", f"newgroup_{art.id}": gid, f"newunit_{art.id}": "ml"},
        {f"newname_{art.id}": "Kókuszolaj", f"newgroup_{art.id}": "", f"newunit_{art.id}": "ml"},
        {f"newname_{art.id}": "Kókuszolaj", f"newgroup_{art.id}": gid, f"newunit_{art.id}": "kg"},
    ):
        resp = client.post("/purchases/links", data={**base, **extra}, follow_redirects=False)
        assert "skipped=1" in resp.headers["location"]
    assert session.query(Component).count() == 0


def test_search_finds_articles_no_component_resembles(clean_db, session, client):
    from app.services import purchases

    _component(session, "Mascarpone", "250", "700")
    _import(
        session,
        _receipt(
            SOON,
            ("0132584", "KÓKUSZOLAJ 500ML", "999", False),
            ("6009177", "MASCARPONE", "699", False),
        ),
    )
    assert [s.article.name for s in purchases.search_articles(session, "kokusz")] == [
        "KÓKUSZOLAJ 500ML"  # accent-blind, and listed with no suggestion at all
    ]
    page = client.get("/purchases", params={"q": "kókusz"})
    assert 'data-article="0132584"' in page.text
    assert 'data-article="6009177"' not in page.text
    assert 'value="new"' in page.text and 'value="Kókuszolaj 500ml"' in page.text


def test_new_component_defaults_come_from_the_receipt():
    from app.models import PurchaseArticle
    from app.services import purchases

    oil = PurchaseArticle(name="KÓKUSZOLAJ 500ML", weighed=False)
    assert purchases.new_component_defaults(oil) == ("Kókuszolaj 500ml", "ml", Decimal(500))
    banana = PurchaseArticle(name="BANÁN KG", weighed=True)
    assert purchases.new_component_defaults(banana) == ("Banán kg", "g", Decimal(1000))


def test_the_selected_components_current_base_and_price_are_shown(clean_db, session, client):
    """Owner, testing 1.28.8: the alap mennyiség + alap ár of the chosen component
    must be visible while linking, and on every existing link."""
    masc = _component(session, "Mascarpone", "250", "700")
    _component(session, "Laktózmentes mascarpone", "250", "759")
    _import(
        session,
        _receipt(
            SOON,
            ("6009177", "MASCARPONE", "699", False),
            ("6009178", "MASCARPONE LAKTÓZM", "749", False),
        ),
    )
    page = client.get("/purchases").text
    # Preselected strong match: rendered server-side, no JS needed.
    assert "Jelenleg:" in page and "250 g = 700 Ft" in page
    # Every option carries its own, for the JS to show on change.
    assert 'data-current="250 g = 759 Ft"' in page
    _link(session, "6009177", masc, "250")
    links = client.get("/purchases").text.split('id="links"')[1]
    assert "250 g = 700 Ft" in links


def test_a_hidden_product_can_be_unhidden(clean_db, session, client):
    """Owner, testing 1.28.8: "elrejtés (nem alapanyag)" must be undoable."""
    _component(session, "Mascarpone", "250", "700")
    _import(session, _receipt(SOON, ("6009177", "MASCARPONE", "699", False)))
    art = _article(session, "6009177")
    resp = client.post(
        "/purchases/links",
        data={"article": [str(art.id)], f"ignore_{art.id}": "1"},
        follow_redirects=False,
    )
    assert "hidden=1" in resp.headers["location"]
    assert "1 termék elrejtve" in client.get(resp.headers["location"]).text
    page = client.get("/purchases").text
    assert 'data-article="6009177"' not in page  # gone from the suggestions
    assert 'data-hidden="6009177"' in page  # listed under Elrejtett termékek

    resp = client.post(f"/purchases/articles/{art.id}/unhide", follow_redirects=False)
    assert resp.status_code == 303
    session.expire_all()
    assert _article(session, "6009177").ignored is False
    page = client.get(resp.headers["location"]).text
    assert 'data-result="unhidden"' in page
    assert 'data-article="6009177"' in page and 'data-hidden="6009177"' not in page
    assert client.post("/purchases/articles/999999/unhide").status_code == 404


def test_a_line_without_a_price_does_not_hide_the_real_one(clean_db, session):
    """Code review: the "one id at two prices" rule counted a 0 Ft line (no
    readable price) as a second price, so the real 899 Ft was dropped too."""
    _import(
        session,
        _receipt(
            SOON,
            ("0132584", "KÓKUSZOLAJ 500ML", "0", False),
            ("0132584", "KÓKUSZOLAJ 500ML", "899", False),
        ),
    )
    assert _article(session, "0132584").last_unit_price == Decimal(899)
