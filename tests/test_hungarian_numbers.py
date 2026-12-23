"""Numbers as a Hungarian types them: "45 000", "45.000", "1.234,50", "2,5".

The server (`decimal_hu` / `money_hu`) and the live offer form (`parseHu` in
offer-form.js) must read the SAME number, or the price the chef watches is not the
price that gets saved: "45 000" used to be 45 in the browser, so adding a 500 Ft
candle rewrote a 45 000 Ft offer to 31 Ft. The JS half runs the shipped source.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers._helpers import decimal_hu, money_hu

client = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
needs_db = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)

_JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "offer-form.js"

# raw text -> (as a quantity, as money); None = not a number
CASES: dict[str, tuple[str | None, str | None]] = {
    "45000": ("45000", "45000"),
    "45 000": ("45000", "45000"),
    "45\u00a0000": ("45000", "45000"),  # the separator the app itself prints
    "45\u202f000": ("45000", "45000"),
    " 1 234 567,5 ": ("1234567.5", "1234567.5"),
    "2,5": ("2.5", "2.5"),
    "2.5": ("2.5", "2.5"),
    "2,": ("2", "2"),
    ",5": ("0.5", "0.5"),
    "-1,5": ("-1.5", "-1.5"),
    "+3": ("3", "3"),
    "0": ("0", "0"),
    "12.50": ("12.5", "12.5"),
    # A dot before exactly three digits: money has at most two decimals, so it can
    # only be a thousands separator. A quantity has three (1.125 round-trips).
    "45.000": ("45", "45000"),
    "1.125": ("1.125", "1125"),
    "0.500": ("0.5", "0.5"),
    "1.234,50": ("1234.5", "1234.5"),
    "1.234.567": ("1234567", "1234567"),
    "-45.000": ("-45", "-45000"),
    # Not numbers.
    "": (None, None),
    "   ": (None, None),
    "abc": (None, None),
    "12 Ft": (None, None),
    "2,,3": (None, None),
    "1.2.3": (None, None),
    "12.34,5": (None, None),
    "1,234.50": (None, None),
    ",": (None, None),
    "-": (None, None),
    "NaN": (None, None),
    "Infinity": (None, None),
    "1e5": (None, None),
    "1_000": (None, None),
    # Beyond any column (NUMERIC(12, 3)): refused instead of a database error.
    "999999999": (None, None),
    "999999998": ("999999998", "999999998"),
}


def _expected(index: int) -> list[Decimal | None]:
    return [None if v[index] is None else Decimal(v[index] or 0) for v in CASES.values()]


@pytest.mark.parametrize(("index", "parse"), [(0, decimal_hu), (1, money_hu)])
def test_the_server_reads_hungarian_numbers(index, parse):
    got = {raw: parse(raw) for raw in CASES}
    assert got == dict(zip(CASES, _expected(index), strict=True))


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node")
def test_the_offer_form_reads_the_same_numbers():
    source = _JS.read_text(encoding="utf-8")
    start, end = source.index("const NBSP ="), source.index("(function livePerPortion()")
    harness = (
        source[start:end]
        + f"const raws = {json.dumps(list(CASES))};\n"
        + "const f = (v) => Number.isFinite(v) ? v : null;\n"
        + "console.log(JSON.stringify(raws.map(r => [f(parseHu(r, false)), f(parseHu(r, true))])));"
    )
    done = subprocess.run(  # noqa: S603  # nosec B603 — fixed argv, no shell
        ["node", "-"],  # noqa: S607  # nosec B607
        input=harness,
        capture_output=True,
        text=True,
        check=True,
    )
    for index in (0, 1):
        js = [None if p[index] is None else Decimal(str(p[index])) for p in json.loads(done.stdout)]
        assert dict(zip(CASES, js, strict=True)) == dict(zip(CASES, _expected(index), strict=True))


def test_the_offer_form_has_a_single_number_parser():
    """parseFloat("45 000") is 45. Every field goes through parseHu instead."""
    code = re.sub(r"//[^\n]*", "", _JS.read_text(encoding="utf-8"))
    assert "parseFloat(" not in code


# --- through the forms --------------------------------------------------------


def _customer() -> str:
    client.post("/customers", data={"name": "Ágnes"})
    return "1"


def _offer():
    from app.db import SessionLocal
    from app.models import Offer

    with SessionLocal() as s:
        offer = s.query(Offer).one()
        return offer.final_price, offer.paid, [ln.amount for ln in offer.components]


@needs_db
@pytest.mark.parametrize("typed", ["45000", "45 000", "45.000", "45 000,00"])
def test_an_offer_is_saved_at_the_price_that_was_typed(clean_db, seed_component, typed):
    flour = seed_component("Liszt", "Piskóta", "g", "ingredient", "1000", "200")
    data = {
        "customer_id": _customer(),
        "final_price": typed,
        "component_id": [flour],
        "amount": ["1 000"],
        "payment_method": ["cash"],
        "payment_amount": [typed],
    }
    assert client.post("/offers", data=data).status_code == 303
    assert _offer() == (Decimal(45000), Decimal(45000), [Decimal(1000)])


@needs_db
@pytest.mark.parametrize("raw", ["NaN", "Infinity", "1e30", "99999999999"])
def test_impossible_numbers_never_reach_the_database(clean_db, seed_component, raw):
    box = seed_component("Doboz", "Doboz", "db", "stock_item", "1", "300")
    lines = {"component_id": [box], "amount": [raw]}
    assert client.post("/offers/recalc", data=lines).status_code == 200
    data = {"customer_id": _customer(), "final_price": raw, **lines}
    assert client.post("/offers", data=data).status_code == 303
    assert _offer() == (None, None, [])
    price = {"base_amount": "1", "base_price": raw}
    assert client.post(f"/components/{box}/price", data=price).status_code == 422
    assert client.post("/settings/profit", data={"default_profit_pct": raw}).status_code == 303
    received = {"component_id": box, "reason": "delivery", "qty": raw}
    assert client.post("/inventory/receive", data=received).status_code == 422
    assert client.get("/inventory").status_code == 200
    assert client.get("/offers/new").status_code == 200


@needs_db
def test_a_component_price_accepts_dotted_thousands(clean_db, seed_component):
    from app.db import SessionLocal
    from app.models import ComponentPrice

    cid = seed_component("Vanília", "Töltelék", "g", "ingredient", "1", "1")
    client.post(f"/components/{cid}/price", data={"base_amount": "1.000", "base_price": "12.500"})
    with SessionLocal() as s:
        row = s.query(ComponentPrice).filter_by(expiration_date=None).one()
        # 1.000 as an AMOUNT is how a stored 1.000 reads: one, never a thousand.
        assert (row.base_amount, row.base_price) == (Decimal(1), Decimal(12500))


def _on_hand(cid: int) -> Decimal:
    from app.db import SessionLocal
    from app.services import stock

    with SessionLocal() as s:
        return stock.on_hand(s, cid)


@needs_db
def test_receiving_stock_accepts_a_decimal_comma_and_reports_garbage(clean_db, seed_component):
    cid = seed_component("Alátét", "Doboz", "db", "stock_item", "1", "300")

    def receive(qty: str, reason: str = "delivery", component: int = cid) -> int:
        data = {"component_id": component, "reason": reason, "qty": qty}
        return client.post("/inventory/receive", data=data).status_code

    assert receive("1 002,5") == 303
    assert receive("-2,5", "correction") == 303
    assert _on_hand(cid) == Decimal(1000)
    assert receive("sok") == 422  # used to redirect as if it had been booked
    assert receive("0") == 422
    assert receive("1", component=999) == 404
    assert _on_hand(cid) == Decimal(1000)


# --- in the browser -----------------------------------------------------------


def _extra(page):
    return page.locator(".cp-group", has=page.locator('text="Extra"')).first


@pytest.mark.parametrize("typed", ["45 000", "45.000"])
def test_an_add_on_raises_a_price_typed_with_separators(page, seed_component, typed):
    """The reported damage: 45 000 + a 500 Ft candle became 31 Ft."""
    from playwright.sync_api import expect

    seed_component("Munkadíj", "Alap", "db", "service", "1", "30000")
    seed_component("Gyertya", "Extra", "db", "ingredient", "1", "500")
    page.goto("/offers/new")
    expect(page.locator("#calc-total")).to_have_text("30\u00a0000\u00a0Ft")
    page.locator("#portions").fill("10")
    page.locator("#final-price").fill(typed)
    expect(page.locator("#profit-pct")).to_have_value("50")
    expect(page.locator("#per-portion")).to_contain_text("4\u00a0500\u00a0Ft")

    _extra(page).locator("button.cp-add-line").click()
    _extra(page).locator("select[name=component_id]").select_option(label="Gyertya")
    expect(page.locator("#calc-total")).to_have_text("30\u00a0500\u00a0Ft", timeout=8000)
    expect(page.locator("#final-price")).to_have_value("45750")
    expect(page.locator("#profit-pct")).to_have_value("50")


def test_the_stepper_understands_thousands(page, seed_component):
    from playwright.sync_api import expect

    seed_component("Gyertya", "Extra", "db", "ingredient", "1", "500")
    page.goto("/offers/new")
    _extra(page).locator("button.cp-add-line").click()
    amount = _extra(page).locator("input[name=amount]")
    amount.fill("1 000")
    _extra(page).locator(".cp-stepper button").first.click()
    expect(amount).to_have_value("1001")


def test_a_unit_cannot_break_out_of_the_new_line_markup(page, seed_component):
    seed_component(
        "Gyertya", "Extra", '"><img src=x onerror=window.hacked=1>', "ingredient", "1", "5"
    )
    page.goto("/offers/new")
    _extra(page).locator("button.cp-add-line").click()
    assert _extra(page).locator("select[name=component_id] img, .cp-line img").count() == 0
    assert (
        _extra(page).locator("option[data-unit]").last.get_attribute("data-unit") or ""
    ).startswith('">')
