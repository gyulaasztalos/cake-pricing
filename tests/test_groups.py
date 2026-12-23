"""Csoportok: the two names the app depends on, duplicates, and where a new one goes."""

from __future__ import annotations

import os
import re

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False, follow_redirects=False)

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)


def _groups() -> dict[str, int]:
    from app.db import SessionLocal
    from app.models import Group

    with SessionLocal() as s:
        return {g.name: g.id for g in s.query(Group).order_by(Group.sort_order)}


@pytest.mark.parametrize("name", ["Alap", "Extra"])
def test_a_group_the_pricing_depends_on_keeps_its_name(clean_db, name):
    """Renaming "Extra" silently switched off the add-on pricing, and "Alap" the
    base-cost row of the statistics and the recipes' "without Alap" rule."""
    gid = _groups()[name]
    r = client.post(f"/groups/{gid}", data={"name": "Utólagos"})
    assert r.status_code == 422 and "nem nevezhető át" in r.text
    assert _groups()[name] == gid
    assert client.post(f"/groups/{gid}", data={"name": f" {name} "}).status_code == 303
    assert "readonly" in client.get(f"/groups/{gid}/edit").text
    assert "data-pricing-extra" in client.get("/offers/new").text


def test_other_groups_can_be_renamed(clean_db):
    gid = _groups()["Dekor"]
    assert "readonly" not in client.get(f"/groups/{gid}/edit").text
    assert client.post(f"/groups/{gid}", data={"name": "Díszítés"}).status_code == 303
    assert _groups()["Díszítés"] == gid


def test_a_taken_or_empty_name_is_explained_on_the_form(clean_db):
    gid = _groups()["Dekor"]
    for url in ("/groups", f"/groups/{gid}"):
        r = client.post(url, data={"name": " Doboz ", "return_to": "/components"})
        assert r.status_code == 422 and "Már van ilyen nevű csoport" in r.text, url
        assert re.search(r'name="name" value="Doboz"', r.text), url  # what was typed stays
        assert 'value="/components"' in r.text, url
        assert client.post(url, data={"name": "   "}).status_code == 422, url
        evil = client.post(url, data={"name": "Doboz", "return_to": "javascript:alert(1)"})
        assert "javascript:alert" not in evil.text, url
    assert len(_groups()) == 7
    # Saving a group under its own name is not a clash.
    assert client.post(f"/groups/{gid}", data={"name": "Dekor"}).status_code == 303


def test_a_new_group_goes_to_the_end(clean_db):
    """It used to get order 0, i.e. in front of Alap on every offer."""
    client.post("/groups", data={"name": "Virág"})
    client.post("/groups", data={"name": "Ajándék"})
    assert list(_groups())[-3:] == ["Doboz", "Virág", "Ajándék"]


def test_the_group_names_live_in_one_place():
    from app import models
    from app.routers import offers
    from app.services import stats

    assert offers.BASE_GROUP_NAME is stats.BASE_GROUP_NAME is models.BASE_GROUP_NAME
    assert set(models.PROTECTED_GROUP_NAMES) == {"Alap", offers.EXTRA_GROUP_NAME}
