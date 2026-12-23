"""Restoring a backup REPLACES the whole database, so a file that is not a complete
backup must be refused before anything is deleted — never half-applied, never a 500."""

from __future__ import annotations

import copy
import json
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app

client = TestClient(app, raise_server_exceptions=False, follow_redirects=False)

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)


def _count(table: str) -> int:
    from app.db import SessionLocal

    with SessionLocal() as s:
        return s.scalar(text(f"SELECT count(*) FROM {table}")) or 0  # noqa: S608 — literal


@pytest.fixture
def data(clean_db, seed_component) -> dict:
    """A small dataset in the DB; returns its (valid) export."""
    box = seed_component("Doboz", "Doboz", "db", "stock_item", "1", "300")
    client.post("/customers", data={"name": "Ágnes"})
    client.post("/offers", data={"customer_id": "1", "component_id": [box], "amount": ["2"]})
    return client.get("/settings/export").json()


def _upload(content: bytes | str):
    raw = content.encode() if isinstance(content, str) else content
    return client.post("/settings/import", files={"file": ("mentes.json", raw, "application/json")})


def _broken(data: dict) -> dict[str, bytes | str]:
    no_offers = copy.deepcopy(data)
    del no_offers["tables"]["offers"]
    not_a_list = copy.deepcopy(data)
    not_a_list["tables"]["customers"] = {"id": 1}
    row_not_object = copy.deepcopy(data)
    row_not_object["tables"]["customers"] = ["Ágnes"]
    bad_number = copy.deepcopy(data)
    bad_number["tables"]["component_prices"][0]["base_price"] = "sok"
    bad_date = copy.deepcopy(data)
    bad_date["tables"]["customers"][0]["entry_date"] = "tegnap"
    orphan = copy.deepcopy(data)
    orphan["tables"]["offers"][0]["customer_id"] = 999
    missing_name = copy.deepcopy(data)
    del missing_name["tables"]["customers"][0]["name"]
    return {
        "not json": "hello",
        "not utf-8": b"\xff\xfe\x00",
        "json but not an object": "[]",
        "no tables at all": '{"schema_version": 1}',
        "tables is not an object": '{"schema_version": 1, "tables": []}',
        "empty tables": '{"schema_version": 1, "tables": {}}',
        "newer version": json.dumps({**data, "schema_version": 99}),
        "one table missing": json.dumps(no_offers),
        "table is not a list": json.dumps(not_a_list),
        "row is not an object": json.dumps(row_not_object),
        "bad number": json.dumps(bad_number),
        "bad date": json.dumps(bad_date),
        "dangling reference": json.dumps(orphan),
        "missing required column": json.dumps(missing_name),
    }


def test_a_file_that_is_not_a_complete_backup_changes_nothing(data):
    for name, content in _broken(data).items():
        r = _upload(content)
        assert r.status_code == 422, name
        assert "nem változott" in r.text, name  # says that the data is intact
        assert (_count("customers"), _count("offers"), _count("offer_components")) == (1, 1, 1), (
            name
        )


def test_a_valid_backup_still_restores(data):
    client.post("/customers", data={"name": "Később felvett"})
    r = _upload(json.dumps(data))
    assert r.status_code == 303
    assert _count("customers") == 1 and _count("offers") == 1
    assert "visszatöltve" in client.get(r.headers["location"]).text.lower()
    # Ids continue after the restored ones.
    assert client.post("/customers", data={"name": "Új"}).status_code == 303


def test_backups_from_before_the_newer_tables_still_restore(data):
    """Payments (0009), purchases (0012) and settings were added later."""
    for table in ("offer_payments", "purchase_articles", "purchase_links", "app_settings"):
        del data["tables"][table]
    assert _upload(json.dumps(data)).status_code == 303
    assert _count("offers") == 1


def test_the_initial_load_converter_emits_every_required_table():
    """scripts/xlsx_to_bundle.py feeds the same importer: its bundle must pass."""
    from pathlib import Path

    from app.services import portability

    source = Path("scripts/xlsx_to_bundle.py").read_text(encoding="utf-8")
    missing = [t for t in portability.REQUIRED_TABLES if f'"{t}":' not in source]
    assert not missing


def test_restoring_asks_first(page, tmp_path):
    client.post("/customers", data={"name": "Ágnes"})
    backup = tmp_path / "mentes.json"
    backup.write_text(client.get("/settings/export").text, encoding="utf-8")
    client.post("/customers", data={"name": "Később felvett"})

    page.goto("/settings")
    page.set_input_files("input[name=file]", str(backup))
    asked: list[str] = []

    def answer(accept: bool):
        def handler(dialog):
            asked.append(dialog.message)
            dialog.accept() if accept else dialog.dismiss()

        return handler

    button = page.locator("form[action='/settings/import'] button")
    page.once("dialog", answer(accept=False))
    button.click()
    assert len(asked) == 1 and _count("customers") == 2  # declined: nothing sent

    page.once("dialog", answer(accept=True))
    button.click()
    page.wait_for_url("**/settings?imported=1*")
    assert _count("customers") == 1
