"""Készlet: which offers take their boxes off the shelf.

An open or delivered offer does. A rejected or cancelled one never used them, so
they go back (owner's decision, 2026-12-23) — on the status change, for the offers
that were already rejected (migration 0016), and when an older backup is restored.
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, follow_redirects=False)

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)

OPEN_OR_DELIVERED = ("draft", "sent", "accepted", "deposit", "done")
NEVER_DELIVERED = ("rejected", "cancelled")


@pytest.fixture
def box(clean_db, seed_component) -> int:
    cid = seed_component("Doboz", "Doboz", "db", "stock_item", "1", "300")
    client.post("/inventory/receive", data={"component_id": cid, "qty": "10"})
    client.post("/customers", data={"name": "Ágnes"})
    return cid


def _on_hand(cid: int) -> Decimal:
    from app.db import SessionLocal
    from app.services import stock

    with SessionLocal() as s:
        return stock.on_hand(s, cid)


def _save(box: int, status: str, *, offer: int | None = None, amount: str = "2", **extra) -> None:
    data = {"customer_id": 1, "status": status, "component_id": [box], "amount": [amount], **extra}
    url = f"/offers/{offer}" if offer else "/offers"
    assert client.post(url, data=data).status_code == 303


@pytest.mark.parametrize("status", OPEN_OR_DELIVERED)
def test_an_open_or_delivered_offer_uses_its_boxes(box, status):
    _save(box, status)
    assert _on_hand(box) == 8


@pytest.mark.parametrize("status", NEVER_DELIVERED)
def test_a_refused_offer_gives_its_boxes_back_and_takes_them_again(box, status):
    _save(box, "sent")
    assert _on_hand(box) == 8
    _save(box, status, offer=1)
    assert _on_hand(box) == 10
    _save(box, status, offer=1, amount="3")  # editing it changes nothing
    assert _on_hand(box) == 10
    _save(box, "accepted", offer=1, amount="3")  # the customer changed their mind
    assert _on_hand(box) == 7


def test_keeping_the_deposit_of_a_cancelled_order_still_returns_the_boxes(box):
    _save(box, "sent")
    _save(box, "cancelled", offer=1, payment_method=["cash"], payment_amount=["5000"])
    assert _on_hand(box) == 10


def _as_before_the_fix(box: int) -> None:
    """One sent, one rejected, one cancelled offer, all with their boxes taken."""
    from sqlalchemy import text

    from app.db import SessionLocal

    for _ in range(3):
        _save(box, "sent")
    with SessionLocal() as s:
        s.execute(text("UPDATE offers SET status = 'rejected' WHERE id = 2"))
        s.execute(text("UPDATE offers SET status = 'cancelled' WHERE id = 3"))
        s.commit()
    assert _on_hand(box) == 4


def test_the_migration_returns_the_boxes_of_offers_already_refused(box):
    from alembic import command
    from alembic.config import Config

    from app.db import engine

    # Without alembic.ini: loading it reconfigures logging for the whole test run.
    config = Config()
    root = Path(__file__).resolve().parent.parent
    config.set_main_option("script_location", str(root / "migrations"))
    engine.dispose()
    try:
        command.downgrade(config, "0015_purchase_feed_matches")
        _as_before_the_fix(box)
        command.upgrade(config, "head")
        assert _on_hand(box) == 8  # only the sent one still holds its two
        command.downgrade(config, "0015_purchase_feed_matches")
        assert _on_hand(box) == 4  # and back, for a rollback of the app
    finally:
        command.upgrade(config, "head")


def test_restoring_an_older_backup_returns_them_too(box):
    _as_before_the_fix(box)
    backup = client.get("/settings/export").content
    r = client.post("/settings/import", files={"file": ("b.json", backup, "application/json")})
    assert r.status_code == 303
    assert _on_hand(box) == 8
