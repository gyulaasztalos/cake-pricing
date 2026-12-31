"""What a new offer starts with, and the quick-create dialog opened from its form."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


@pytest.fixture
def session(clean_db):
    from app.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


def _selected(html: str) -> list[str]:
    """The component ids picked on the offer form's lines."""
    picks = re.findall(r'<select[^>]*name="component_id".*?</select>', html, re.S)
    return [m[1] for p in picks if (m := re.search(r'<option value="(\d+)"[^>]*\sselected', p))]


def test_a_new_offer_starts_with_the_ticked_components_only(session, seed_component):
    labour = seed_component("Munkadíj", "Alap", "db", "service", "1", "10000")
    delivery = seed_component(
        "Kiszállítás", "Alap", "db", "service", "1", "3000", in_new_offers=False
    )
    html = client.get("/offers/new").text
    assert _selected(html) == [str(labour)]
    assert f'value="{delivery}"' in html  # still there to pick by hand


def test_the_component_form_ticks_and_unticks_it(session, seed_component):
    from app.models import Component

    cid = seed_component("Kiszállítás", "Alap", "db", "service", "1", "3000", in_new_offers=False)
    comp = session.get(Component, cid)
    form = {"name": comp.name, "group_id": str(comp.group_id), "type": "service", "active": "true"}

    client.post(f"/components/{cid}", data=form | {"in_new_offers": "true"})
    session.expire_all()
    assert session.get(Component, cid).in_new_offers is True
    assert _selected(client.get("/offers/new").text) == [str(cid)]

    client.post(f"/components/{cid}", data=form)
    session.expire_all()
    assert session.get(Component, cid).in_new_offers is False


def test_an_older_backup_keeps_the_base_costs_in_new_offers(session, seed_component):
    from app.models import Component
    from app.services import portability

    seed_component("Munkadíj", "Alap", "db", "service", "1", "10000")
    seed_component("Kiszállítás", "Alap", "db", "service", "1", "3000")
    seed_component("Topper", "Dekor", "db", "service", "1", "500")
    bundle = portability.export_bundle(session)
    for row in bundle["tables"]["components"]:
        del row["in_new_offers"]  # exported before 0018
    portability.import_bundle(session, bundle)
    session.commit()
    ticked = session.query(Component.name).filter(Component.in_new_offers.is_(True)).all()
    assert [name for (name,) in ticked] == ["Munkadíj"]


def test_a_current_backup_restores_the_ticks_as_they_were(session, seed_component):
    from app.models import Component
    from app.services import portability

    seed_component("Munkadíj", "Alap", "db", "service", "1", "10000", in_new_offers=False)
    seed_component("Kiszállítás", "Alap", "db", "service", "1", "3000", in_new_offers=True)
    portability.import_bundle(session, portability.export_bundle(session))
    session.commit()
    ticked = session.query(Component.name).filter(Component.in_new_offers.is_(True)).all()
    assert [name for (name,) in ticked] == ["Kiszállítás"]


def test_the_quick_dialog_offers_units_and_saves_the_arfigyelo_id(session):
    from app.models import Component, Group

    html = client.get("/components/quick-new").text
    units = re.search(r'<select name="unit">(.*?)</select>', html, re.S)
    assert units and re.findall(r'<option value="(\w+)"', units[1]) == ["g", "ml", "db"]
    assert 'name="product_id"' in html

    form = {
        "group_id": str(session.query(Group).filter_by(name="Töltelék").one().id),
        "unit": "g",
        "base_amount": "250",
        "base_price": "900",
    }
    for name, posted in (("Vaj", " lidl-0002118 "), ("Cukor", "")):
        r = client.post("/components/quick-new", data=form | {"name": name, "product_id": posted})
        assert r.status_code == 200
    vaj = session.query(Component).filter_by(name="Vaj").one()
    assert (vaj.product_id, vaj.unit, vaj.in_new_offers) == ("lidl-0002118", "g", False)
    assert session.query(Component).filter_by(name="Cukor").one().product_id is None
