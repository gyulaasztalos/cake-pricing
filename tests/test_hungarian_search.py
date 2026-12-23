"""Search and ordering with accented names.

Production's database has the C locale, where lower() leaves "Á" alone and ORDER BY
goes by code point: searching "ágnes" missed "Ágnes", and she was listed after
"Zoltán". Run these against a C-locale Postgres (CI and the documented dev
container both are), or they prove nothing.
"""

from __future__ import annotations

import json
import os
import re

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, follow_redirects=False)

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)

# In Hungarian order (cs is a letter of its own, after c; ö after o).
NAMES = ["Ádám", "Ágnes", "Béla", "Cukor", "Csilla", "Orsi", "Ödön", "Zoltán"]


def _in_order(html: str, names: list[str]) -> list[str]:
    found = {n: m.start() for n in names if (m := re.search(re.escape(n), html))}
    return sorted(found, key=lambda n: found[n])


@pytest.fixture
def people(clean_db):
    from app.db import SessionLocal
    from app.models import Customer, Offer, Recipe

    with SessionLocal() as s:
        for name in reversed(NAMES):
            s.add(Customer(name=name, contact=f"{name}@pelda.hu"))
            s.add(Recipe(name=name))
        s.flush()
        first = s.query(Customer).filter_by(name="Ágnes").one()
        s.add(Offer(customer_id=first.id, theme="Őszi erdő", flavor="Étcsoki", sponge="Vaníliás"))
        s.commit()


@pytest.mark.parametrize("path", ["/customers", "/recipes", "/offers/new"])
def test_names_are_listed_in_hungarian_order(people, path):
    assert _in_order(client.get(path).text, NAMES) == NAMES


@pytest.mark.parametrize("path", ["/customers", "/recipes"])
@pytest.mark.parametrize("q", ["ágnes", "ÁGNES", " Ágn "])
def test_search_ignores_the_case_of_accented_letters(people, path, q):
    html = client.get(path, params={"q": q}, headers={"HX-Request": "true"}).text
    assert "Ágnes" in html and "Ádám" not in html


@pytest.mark.parametrize("q", ["ágnes", "őszi", "ŐSZI", "étcsoki", "VANÍLIÁS"])
def test_offers_are_found_by_accented_text(people, q):
    assert "Őszi erdő" in client.get("/offers", params={"f": "1", "q": q}).text


@pytest.mark.parametrize("q", ["%", "_"])
def test_like_wildcards_are_plain_characters(people, q):
    """A "%" used to match every row."""
    html = client.get("/customers", params={"q": q}, headers={"HX-Request": "true"}).text
    assert "Ágnes" not in html


def test_components_and_stock_are_ordered_and_found(clean_db, seed_component):
    for name in reversed(NAMES):
        seed_component(name, "Doboz", "db", "stock_item", "1", "300")
    for path in ("/components", "/inventory", "/inventory/receive"):
        assert _in_order(client.get(path).text, NAMES) == NAMES, path
    for path in ("/components", "/inventory"):
        html = client.get(path, params={"q": "ödön"}, headers={"HX-Request": "true"}).text
        assert "Ödön" in html and "Orsi" not in html, path


def test_a_recipe_editor_and_the_groups_are_ordered(people, seed_component):
    for name in ("Zselé", "Áfonya", "Eper"):
        seed_component(name, "Töltelék", "g", "ingredient", "1000", "300")
    order = ["Áfonya", "Eper", "Zselé"]
    assert _in_order(client.get("/recipes/1/edit").text, order) == order
    # The offer form offers the components of a group from this JSON block.
    block = re.search(r'id="comps-data"[^>]*>(.*?)</script>', client.get("/offers/new").text, re.S)
    assert block
    listed = [c["name"] for comps in json.loads(block.group(1)).values() for c in comps]
    assert listed == order

    for name in ("Zselé", "Áfonya", "Eper"):
        client.post("/groups", data={"name": f"{name}csoport"})
    assert _in_order(client.get("/groups").text, order) == order


def test_purchase_components_and_links_are_ordered(clean_db, seed_component):
    import datetime as dt

    from app.db import SessionLocal
    from app.models import PurchaseArticle, PurchaseLink

    order = ["Áfonya", "Cukor", "Csoki", "Eper", "Zselé"]
    with SessionLocal() as s:
        for i, name in enumerate(reversed(order)):
            cid = seed_component(name, "Töltelék", "g", "ingredient", "1000", "300")
            article = PurchaseArticle(
                source="lidl",
                external_id=str(i),
                name=f"cikk {i}",
                last_unit_price=500,
                last_purchase_at=dt.datetime.now(dt.UTC) + dt.timedelta(days=1),
            )
            s.add(article)
            s.flush()
            s.add(PurchaseLink(article_id=article.id, component_id=cid, pack_amount=1000))
        s.commit()
        from app.services import purchases

        prices, _ = purchases.proposals(s)
        assert [p.component.name for p in prices] == order
        assert [c.name for c in purchases.eligible_components(s)] == order
    assert _in_order(client.get("/purchases").text, order) == order


def test_intake_reuses_a_customer_with_an_accented_address(clean_db, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "intake_token", "t")
    ids = set()
    for email in ("Ágnes@pelda.hu", "ágnes@pelda.hu"):
        r = client.post(
            "/api/intake/offers",
            headers={"Authorization": "Bearer t"},
            json={
                "name": "Ágnes",
                "email": email,
                "due_date": "2027-02-01",
                "description": "Torta",
                "request_date": "2026-12-20T10:00:00Z",
            },
        )
        assert r.status_code == 201, r.text
        ids.add(r.json()["customer_id"])
    assert len(ids) == 1
