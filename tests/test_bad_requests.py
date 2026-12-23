"""Stale links and hand-edited addresses get an answer, not a 500."""

from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False, follow_redirects=False)

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)


@pytest.mark.parametrize(
    "path",
    [
        "/stats?year=99999999999",
        "/stats?year=²",
        "/stats?year=0",
        "/stats?year=2026&month=²",
        "/stats?year=2026&month=99999999999999999999",
        "/schedule?ym=9999-12",
        "/schedule?ym=0001-01",
        "/schedule?ym=²-1",
        "/offers?f=1&year=99999999999",
    ],
)
def test_an_impossible_period_falls_back(clean_db, path):
    assert client.get(path).status_code == 200


def test_a_price_for_a_missing_component_is_404(clean_db):
    r = client.post("/components/999/price", data={"base_amount": "1", "base_price": "1"})
    assert r.status_code == 404


def test_an_offer_needs_an_existing_customer_and_a_known_status(clean_db):
    client.post("/customers", data={"name": "Ágnes"})
    assert client.post("/offers", data={"customer_id": 1}).status_code == 303
    for url in ("/offers", "/offers/1"):
        assert client.post(url, data={"customer_id": 999}).status_code == 404, url
        bad = {"customer_id": 1, "status": "kész"}
        assert client.post(url, data=bad).status_code == 422, url


def test_a_price_change_survives_a_clock_that_runs_behind(clean_db, seed_component):
    """The open row is stamped by the database. With the app's clock slightly behind,
    closing it "now" would end it before it began, which the database refuses."""
    from app.db import SessionLocal
    from app.models import ComponentPrice

    cid = seed_component("Liszt", "Piskóta", "g", "ingredient", "1000", "200")
    with SessionLocal() as s:
        s.query(ComponentPrice).update(
            {"effective_date": dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)}
        )
        s.commit()
    change = {"base_amount": "500", "base_price": "150"}
    assert client.post(f"/components/{cid}/price", data=change).status_code == 303
    with SessionLocal() as s:
        old, new = s.query(ComponentPrice).order_by(ComponentPrice.effective_date)
        assert old.expiration_date == new.effective_date and new.expiration_date is None
        assert (new.base_amount, new.base_price) == (Decimal(500), Decimal(150))
