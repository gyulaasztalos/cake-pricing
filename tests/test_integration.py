"""Integration tests against a real Postgres (temporal pricing, stock, portability).

Skipped automatically when DATABASE_URL is not set (plain CI without Postgres).
Locally / in the DB-enabled pipeline:
    podman run -d --name cakepg -e POSTGRES_PASSWORD=devpass -e POSTGRES_USER=cake \\
        -e POSTGRES_DB=cake-pricing -p 55432:5432 \\\\
        -e POSTGRES_INITDB_ARGS="--locale=C --encoding=UTF8" postgres:19
    DATABASE_URL=postgresql+psycopg://cake:devpass@localhost:55432/cake-pricing \\
        uv run alembic upgrade head
    DATABASE_URL=... uv run pytest -q
"""

from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)


@pytest.fixture
def session():
    from app.db import SessionLocal

    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def _clean(session):
    # Children-first wipe (respects FKs), keep it simple for a test DB.
    for tbl in [
        "stock_movements",
        "offer_components",
        "recipe_items",
        "offers",
        "recipes",
        "component_prices",
        "components",
        "customers",
    ]:
        session.execute(text(f"DELETE FROM {tbl}"))  # noqa: S608 — literal names, test-only
    session.execute(text("DELETE FROM groups"))
    session.commit()


def test_temporal_pricing_old_offer_not_corrupted(session):
    from app.models import Component, ComponentPrice, Group
    from app.services.pricing import price_line

    _clean(session)
    g = Group(name="G", sort_order=1)
    session.add(g)
    session.flush()
    c = Component(name="Liszt", group_id=g.id, unit="g", type="ingredient")
    session.add(c)
    session.flush()
    # old window then current window (half-open)
    session.add(
        ComponentPrice(
            component_id=c.id,
            base_amount=Decimal("1000"),
            base_price=Decimal("165"),
            effective_date=dt.datetime(2025, 6, 1, tzinfo=dt.UTC),
            expiration_date=dt.datetime(2026, 1, 2, tzinfo=dt.UTC),
        )
    )
    session.add(
        ComponentPrice(
            component_id=c.id,
            base_amount=Decimal("1000"),
            base_price=Decimal("187"),
            effective_date=dt.datetime(2026, 1, 2, tzinfo=dt.UTC),
        )
    )
    session.flush()

    old = price_line(session, c.id, Decimal("1000"), dt.datetime(2025, 8, 1, tzinfo=dt.UTC))
    new = price_line(session, c.id, Decimal("1000"), dt.datetime(2026, 7, 1, tzinfo=dt.UTC))
    assert old.line_price == Decimal("165")
    assert new.line_price == Decimal("187")
    session.rollback()


def test_overlapping_price_window_rejected(session):
    from sqlalchemy.exc import IntegrityError

    from app.models import Component, ComponentPrice, Group

    _clean(session)
    g = Group(name="G", sort_order=1)
    session.add(g)
    session.flush()
    c = Component(name="X", group_id=g.id)
    session.add(c)
    session.flush()
    session.add(
        ComponentPrice(
            component_id=c.id,
            base_amount=Decimal("1"),
            base_price=Decimal("10"),
            effective_date=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        )
    )
    session.flush()
    session.add(
        ComponentPrice(
            component_id=c.id,
            base_amount=Decimal("1"),
            base_price=Decimal("20"),
            effective_date=dt.datetime(2026, 3, 1, tzinfo=dt.UTC),
        )
    )
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_earliest_price_fallback(session):
    from app.models import Component, ComponentPrice, Group
    from app.services.pricing import price_line

    _clean(session)
    g = Group(name="G", sort_order=1)
    session.add(g)
    session.flush()
    c = Component(name="Y", group_id=g.id)
    session.add(c)
    session.flush()
    session.add(
        ComponentPrice(
            component_id=c.id,
            base_amount=Decimal("100"),
            base_price=Decimal("500"),
            effective_date=dt.datetime(2026, 7, 1, tzinfo=dt.UTC),
        )
    )
    session.flush()
    # as_of BEFORE the only window -> fallback to earliest price
    p = price_line(session, c.id, Decimal("100"), dt.datetime(2026, 1, 1, tzinfo=dt.UTC))
    assert p.line_price == Decimal("500")
    assert p.used_fallback_price is True
    session.rollback()


def test_portability_round_trip(session):
    from app.models import Component, Customer, Group
    from app.services import portability

    _clean(session)
    g = Group(name="Alap", sort_order=10)
    session.add(g)
    session.flush()
    session.add(Component(name="Vaj", group_id=g.id, unit="g"))
    session.add(Customer(name="Teszt Elek"))
    session.commit()

    bundle = portability.export_bundle(session)
    assert bundle["schema_version"] == 1
    counts = portability.import_bundle(session, bundle, replace=True)
    session.commit()
    assert counts["components"] == 1
    assert session.scalar(text("select count(*) from customers")) == 1
    # UTF-8 preserved
    assert session.scalar(text("select name from customers")) == "Teszt Elek"
    session.rollback()


def test_portability_preserves_null_entry_date(session):
    """A restore must keep an external draft's entry_date NULL — else the
    server_default (now()) fires and silently re-prices the offer (§8a)."""
    from sqlalchemy import null

    from app.models import Customer, Offer
    from app.services import portability

    _clean(session)
    cust = Customer(name="Külső Ügyfél")
    session.add(cust)
    session.flush()
    session.add(
        Offer(
            customer_id=cust.id,
            source="external",
            status="draft",
            request_date=dt.datetime(2026, 7, 1, tzinfo=dt.UTC),
            entry_date=null(),  # unpriced draft — explicit NULL (as the intake route does)
        )
    )
    session.commit()

    bundle = portability.export_bundle(session)
    assert bundle["tables"]["offers"][0]["entry_date"] is None
    portability.import_bundle(session, bundle, replace=True)
    session.commit()

    entry = session.scalar(text("select entry_date from offers"))
    assert entry is None  # still unpriced after the round-trip
    session.rollback()


def test_edit_form_preserves_line_of_deactivated_component(session):
    """Ship-blocker regression: an offer line whose component was later
    deactivated must stay selectable on the edit form, or saving would silently
    drop it (§3.7 — disabling never breaks past offers)."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models import Component, ComponentPrice, Customer, Group, Offer, OfferComponent

    _clean(session)
    g = Group(name="Doboz", sort_order=60)
    session.add(g)
    session.flush()
    c = Component(name="29x29 Doboz", group_id=g.id, unit="db", type="stock_item", active=True)
    session.add(c)
    session.flush()
    session.add(
        ComponentPrice(component_id=c.id, base_amount=Decimal("1"), base_price=Decimal("300"))
    )
    cust = Customer(name="Teszt")
    session.add(cust)
    session.flush()
    offer = Offer(customer_id=cust.id, status="draft")
    session.add(offer)
    session.flush()
    session.add(OfferComponent(offer_id=offer.id, component_id=c.id, amount=Decimal("2")))
    c.active = False  # deactivate AFTER it's used on the offer
    session.commit()

    r = TestClient(app).get(f"/offers/{offer.id}/edit")
    assert r.status_code == 200
    # The deactivated component is rendered as a selected option, so the line
    # is not lost on the next save.
    assert f'value="{c.id}"' in r.text
    assert "29x29 Doboz" in r.text
    assert "inaktív" in r.text  # flagged as inactive


def _offer_with_split(session):
    from app.models import Customer, Offer, OfferPayment

    c = Customer(name="Fizető")
    session.add(c)
    session.flush()
    o = Offer(customer_id=c.id, status="done", final_price=Decimal("20000"), paid=Decimal("20000"))
    o.payments = [
        OfferPayment(method="transfer", amount=Decimal("5000")),
        OfferPayment(method="cash", amount=Decimal("15000")),
    ]
    session.add(o)
    session.commit()
    return o.id


def test_portability_round_trip_keeps_the_payment_split(session):
    """A backup must carry the per-method lines, not just the Fizetve total."""
    from app.services import portability

    _clean(session)
    _offer_with_split(session)
    bundle = portability.export_bundle(session)
    assert len(bundle["tables"]["offer_payments"]) == 2

    portability.import_bundle(session, bundle, replace=True)
    session.commit()
    rows = session.execute(text("select method, amount from offer_payments order by id")).all()
    assert [(r.method, r.amount) for r in rows] == [
        ("transfer", Decimal("5000")),
        ("cash", Decimal("15000")),
    ]


def test_an_older_backup_without_payment_lines_is_backfilled(session):
    """A bundle exported before payment lines existed has a Fizetve total and no
    `offer_payments` table. Restored as-is, `paid` would have no lines behind it,
    and the next save would recompute it to NULL and knock the status back. It
    must be backfilled exactly as migration 0009 did: one Készpénz line."""
    from app.services import portability

    _clean(session)
    _offer_with_split(session)
    bundle = portability.export_bundle(session)
    del bundle["tables"]["offer_payments"]  # what a pre-0009 backup looks like

    counts = portability.import_bundle(session, bundle, replace=True)
    session.commit()
    assert counts["offer_payments"] == 1
    rows = session.execute(text("select method, amount from offer_payments")).all()
    assert [(r.method, r.amount) for r in rows] == [("cash", Decimal("20000"))]
    # the invariant the rest of the app relies on
    assert session.scalar(
        text(
            "select bool_and(o.paid is not distinct from "
            "(select sum(amount) from offer_payments p where p.offer_id = o.id)) from offers o"
        )
    )


def test_an_older_backup_marks_its_spar_prices_as_paid(session):
    """Before 0014 every SPAR article came from the paid-price layout: a backup
    from then has no `paid_price`, and must restore SPAR (not Lidl) as paid."""
    import datetime as dt

    from app.models import PurchaseArticle
    from app.services import portability

    _clean(session)
    session.execute(text("delete from purchase_articles"))
    when = dt.datetime(2026, 7, 2, tzinfo=dt.UTC)
    for source in ("spar", "lidl"):
        session.add(
            PurchaseArticle(
                source=source,
                external_id="X",
                name="X",
                last_unit_price=Decimal(100),
                last_purchase_at=when,
            )
        )
    session.commit()
    bundle = portability.export_bundle(session)
    for row in bundle["tables"]["purchase_articles"]:
        del row["paid_price"]  # what a pre-0014 backup looks like

    portability.import_bundle(session, bundle, replace=True)
    session.commit()
    rows = session.execute(text("select source, paid_price from purchase_articles")).all()
    assert {r.source: r.paid_price for r in rows} == {"spar": True, "lidl": False}
