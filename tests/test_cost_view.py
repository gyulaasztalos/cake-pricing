"""v_offer_line_cost picks the price through an index (migration 0017). It must pick
the SAME price as the definition it replaced and as pricing.py, in every case."""

from __future__ import annotations

import datetime as dt
import importlib.util
import os
import re
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)


def _migration(name: str):
    path = ROOT / "migrations" / "versions" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _day(n: int) -> dt.datetime:
    return dt.datetime(2026, 1, 1, tzinfo=dt.UTC) + dt.timedelta(days=n)


@pytest.fixture
def session(clean_db):
    """Offers on, between, before and after every price window; one without a date."""
    from app.db import SessionLocal
    from app.models import Component, ComponentPrice, Customer, Group, Offer, OfferComponent

    windows = {
        "több ár": [(0, 10, 100), (10, 20, 200), (20, None, 300)],
        "lyukas": [(5, 8, 400), (15, None, 500)],  # days 8–15 have no price
        "lejárt": [(0, 3, 600)],
        "ártalan": [],
    }
    with SessionLocal() as s:
        group = s.query(Group).filter_by(name="Töltelék").one()
        customer = Customer(name="Ágnes")
        s.add(customer)
        components = []
        for name, prices in windows.items():
            c = Component(name=name, group_id=group.id, unit="g", type="ingredient")
            s.add(c)
            s.flush()
            components.append(c)
            for start, end, price in prices:
                s.add(
                    ComponentPrice(
                        component_id=c.id,
                        base_amount=Decimal(3),
                        base_price=Decimal(price),
                        effective_date=_day(start),
                        expiration_date=None if end is None else _day(end),
                    )
                )
        s.flush()
        for day in [None, *range(-1, 26)]:
            offer = Offer(customer_id=customer.id, status="done")
            s.add(offer)
            s.flush()
            when = None if day is None else _day(day)
            s.execute(
                text("UPDATE offers SET entry_date = :d WHERE id = :i"), {"d": when, "i": offer.id}
            )
            for c in components:
                s.add(OfferComponent(offer_id=offer.id, component_id=c.id, amount=Decimal("2.5")))
        s.commit()
        yield s
        s.rollback()


COLUMNS = "offer_component_id, component_id, amount, base_amount, base_price, used_fallback_price"


def _rows(session, view: str = "v_offer_line_cost") -> list[tuple]:
    query = f"SELECT {COLUMNS}, line_price FROM {view} ORDER BY offer_component_id"  # noqa: S608
    return [tuple(r) for r in session.execute(text(query))]


def test_the_view_gives_what_the_replaced_definition_gave(session):
    old = _migration("0002_intake").LINE_COST_VIEW_GUARDED.replace(
        "CREATE VIEW v_offer_line_cost", "CREATE TEMP VIEW old_line_cost"
    )
    session.execute(text(old.replace("::", "\\:\\:")))
    rows = _rows(session)
    # Every line except the priceless component's, and none of the undated draft.
    assert len(rows) == 27 * 3
    assert rows == _rows(session, "old_line_cost")


def test_going_back_restores_that_definition(session):
    def definition() -> str:
        return session.scalar(text("SELECT pg_get_viewdef('v_offer_line_cost'::regclass)"))

    now = definition()
    module = _migration("0017_faster_cost_view")
    session.execute(text(module.LINE_COST_VIEW_BEFORE.replace("::", "\\:\\:")))
    before = definition()
    assert before != now
    old = _migration("0002_intake").LINE_COST_VIEW_GUARDED.replace("CREATE", "CREATE OR REPLACE")
    session.execute(text(old.replace("::", "\\:\\:")))
    assert definition() == before


def test_the_view_agrees_with_the_python_mirror(session):
    from app.services.pricing import price_line

    entry = dict(
        session.execute(
            text(
                "SELECT oc.id, o.entry_date FROM offer_components oc "
                "JOIN offers o ON o.id = oc.offer_id WHERE o.entry_date IS NOT NULL"
            )
        )
        .tuples()
        .all()
    )
    checked = 0
    for line, component, amount, _, _, fallback, price in _rows(session):
        mirror = price_line(session, component, amount, entry[line])
        assert (mirror.line_price, mirror.used_fallback_price) == (price, fallback)
        checked += 1
    assert checked == 27 * 3


def test_schema_sql_documents_the_live_view(session):
    """schema.sql is the annotated DDL: running its view must change nothing."""

    def live() -> str:
        return session.scalar(text("SELECT pg_get_viewdef('v_offer_line_cost'::regclass)"))

    before = live()
    schema = (ROOT / "schema.sql").read_text(encoding="utf-8")
    match = re.search(r"CREATE VIEW v_offer_line_cost AS.*?;\n", schema, re.S)
    assert match
    ddl = re.sub(r"--[^\n]*", "", match.group(0)).replace("CREATE VIEW", "CREATE OR REPLACE VIEW")
    session.execute(text(ddl.replace("::", "\\:\\:")))
    assert live() == before
