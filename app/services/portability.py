"""Export / import the whole dataset as a versioned JSON bundle (§5.2).

This is the ONE DB-writing import path. The xlsx converter (scripts/xlsx_to_bundle.py)
emits the same bundle format, so the initial data load reuses this importer (§6).

Bundle shape:
    {
      "schema_version": 1,
      "exported_at": "<iso8601 or null>",
      "tables": {
        "groups": [ {...}, ... ],
        "components": [...], "component_prices": [...],
        "customers": [...], "offers": [...], "offer_payments": [...],
        "offer_components": [...],
        "recipes": [...], "recipe_items": [...], "stock_movements": [...],
        "app_settings": [ {id: 1, default_profit_pct, label_template, …} ]
      }
    }
Rows carry their own ids; import can either preserve ids (restore) or remap
(merge). MVP does a full REPLACE restore preserving ids — simplest and matches
"my own backup/restore". UTF-8 throughout.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, null, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import (
    AppSettings,
    Component,
    ComponentPrice,
    Customer,
    Group,
    Offer,
    OfferComponent,
    OfferPayment,
    PurchaseArticle,
    PurchaseLink,
    Recipe,
    RecipeItem,
    StockMovement,
)
from app.services import stock

SCHEMA_VERSION = 1


class BundleError(ValueError):
    """The file is not a complete backup this app can restore."""


# Export/import order respects FK dependencies (parents first).
_ORDER = [
    ("groups", Group),
    ("components", Component),
    ("component_prices", ComponentPrice),
    ("customers", Customer),
    ("offers", Offer),
    ("offer_payments", OfferPayment),
    ("offer_components", OfferComponent),
    ("recipes", Recipe),
    ("recipe_items", RecipeItem),
    ("stock_movements", StockMovement),
    # Vásárlások (0012): articles first, links reference articles + components.
    ("purchase_articles", PurchaseArticle),
    ("purchase_links", PurchaseLink),
]

# Every bundle ever exported carries these (the first release's tables), so one
# without them is truncated or not a backup at all. A REPLACE import deletes
# everything first: treating a missing table as "empty" would silently wipe it.
# Tables added later (payments, purchases, settings) stay optional, for old backups.
REQUIRED_TABLES = (
    "groups",
    "components",
    "component_prices",
    "customers",
    "offers",
    "offer_components",
    "recipes",
    "recipe_items",
    "stock_movements",
)


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    return value


def _row_to_dict(obj: Any) -> dict[str, Any]:
    return {c.name: _to_jsonable(getattr(obj, c.name)) for c in obj.__table__.columns}


def export_bundle(session: Session, exported_at: str | None = None) -> dict[str, Any]:
    tables: dict[str, list[dict]] = {}
    for name, model in _ORDER:
        rows = session.scalars(select(model).order_by(model.__table__.c.id))
        tables[name] = [_row_to_dict(r) for r in rows]
    # The chef-edited settings (default profit %, Címke/Gyártmánylap templates,
    # sticker size) are data worth backing up too — a restore on a fresh install
    # must not silently fall back to the defaults. Not in _ORDER: it is a seeded
    # singleton, never wiped, and has no identity sequence.
    settings_row = session.get(AppSettings, 1)
    tables["app_settings"] = [_row_to_dict(settings_row)] if settings_row else []
    return {"schema_version": SCHEMA_VERSION, "exported_at": exported_at, "tables": tables}


def export_json(session: Session, exported_at: str | None = None) -> str:
    return json.dumps(export_bundle(session, exported_at), ensure_ascii=False, indent=2)


def _coerce(model: Any, row: dict[str, Any]) -> dict[str, Any]:
    """Coerce JSON scalars back to python types per column (Decimal, datetime)."""
    out: dict[str, Any] = {}
    for col in model.__table__.columns:
        if col.name not in row:
            continue
        val = row[col.name]
        if val is None:
            # Explicit SQL NULL, not python None: a plain None is omitted from
            # the INSERT and a server_default (e.g. offers.entry_date now())
            # would fire, silently re-pricing an exported unpriced draft (§8a).
            out[col.name] = null()
            continue
        pytype = col.type.python_type
        if pytype is Decimal:
            out[col.name] = Decimal(str(val))
        elif pytype in (dt.datetime, dt.date):
            out[col.name] = dt.datetime.fromisoformat(val)
        else:
            out[col.name] = val
    return out


def _checked_tables(bundle: Any) -> dict[str, list[dict[str, Any]]]:
    """The bundle's tables, or BundleError unless it is a complete backup."""
    if not isinstance(bundle, dict):
        raise BundleError("not a backup file")
    version = bundle.get("schema_version")
    if version != SCHEMA_VERSION:
        raise BundleError(f"Unsupported schema_version: {version!r} (expected {SCHEMA_VERSION})")
    tables = bundle.get("tables")
    if not isinstance(tables, dict):
        raise BundleError("the backup has no tables")
    if missing := [name for name in REQUIRED_TABLES if name not in tables]:
        raise BundleError(f"tables missing from the backup: {', '.join(missing)}")
    for name, rows in tables.items():
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise BundleError(f"unreadable table in the backup: {name}")
    return tables


def import_bundle(
    session: Session, bundle: dict[str, Any], *, replace: bool = True
) -> dict[str, int]:
    """Load a bundle. REPLACE mode wipes existing data first and preserves ids.

    Raises BundleError on anything but a complete, consistent backup: its shape is
    checked before the first DELETE, and a row the database refuses surfaces the
    same way. Does NOT commit — on an error the caller rolls back, so the existing
    data is untouched.
    """
    tables = _checked_tables(bundle)
    try:
        return _load(session, tables, replace=replace)
    except (SQLAlchemyError, ArithmeticError, TypeError, ValueError) as exc:
        raise BundleError(f"unusable data in the backup: {type(exc).__name__}") from exc


def _load(
    session: Session, tables: dict[str, list[dict[str, Any]]], *, replace: bool
) -> dict[str, int]:
    if replace:
        # Delete children-first (reverse dependency order).
        for _name, model in reversed(_ORDER):
            session.execute(delete(model))
        session.flush()

    counts: dict[str, int] = {}
    for name, model in _ORDER:
        rows = tables.get(name, [])
        for row in rows:
            session.add(model(**_coerce(model, row)))
        counts[name] = len(rows)
        session.flush()

    # A bundle exported before payment lines existed (migration 0009) carries a
    # Fizetve total on each offer but no `offer_payments` table. Restoring it as-is
    # would leave `paid` with no lines behind it — and the next save of such an
    # offer would recompute it to NULL and knock its status back. Backfill exactly
    # as the migration did: one Készpénz line per paid offer.
    if "offer_payments" not in tables:
        session.execute(
            text(
                "INSERT INTO offer_payments (offer_id, method, amount) "
                "SELECT id, 'cash', paid FROM offers WHERE paid > 0 ORDER BY id"
            )
        )
        session.execute(text("UPDATE offers SET paid = NULL WHERE paid <= 0"))
        counts["offer_payments"] = int(
            session.scalar(select(func.count()).select_from(OfferPayment)) or 0
        )
        session.flush()

    # A bundle exported before 0014 has no `paid_price`: its SPAR articles all came
    # from the older layout, which prints only the price paid. Backfill as 0014 did.
    articles = tables.get("purchase_articles") or []
    if articles and "paid_price" not in articles[0]:
        session.execute(
            text("UPDATE purchase_articles SET paid_price = true WHERE source = 'spar'")
        )
        session.flush()

    # A bundle exported before 0018 does not say which components a new offer starts
    # with; without them Munkadíj would be missing from it. Backfill as 0018 did.
    components = tables.get("components") or []
    if components and "in_new_offers" not in components[0]:
        session.execute(
            text(
                "UPDATE components c SET in_new_offers = true FROM groups g "
                "WHERE g.id = c.group_id AND g.name = 'Alap' "
                "AND c.type = 'service' AND c.name <> 'Kiszállítás'"
            )
        )
        session.flush()

    # A bundle exported before 0016 still has boxes taken by refused offers.
    stock.return_undelivered(session)

    # Settings: restored only when the bundle carries them, so an older backup
    # (before they were exported) leaves the current settings alone.
    settings_rows = tables.get("app_settings") or []
    if settings_rows:
        _restore_settings(session, settings_rows[0])
        counts["app_settings"] = 1
        session.flush()

    # Realign IDENTITY sequences to MAX(id) so future inserts don't collide.
    # Table name is bound as a PARAMETER to pg_get_serial_sequence (no SQL string
    # interpolation), and MAX(id) is computed via the ORM.
    if replace:
        setval = text("SELECT setval(pg_get_serial_sequence(:tbl, 'id'), :maxid)")
        for _name, model in _ORDER:
            max_id = session.scalar(select(func.coalesce(func.max(model.__table__.c.id), 1)))
            session.execute(setval, {"tbl": model.__tablename__, "maxid": max_id})
    return counts


def _restore_settings(session: Session, row: dict[str, Any]) -> None:
    """Overwrite the singleton's columns present in `row` (id/update_date excepted)."""
    current = session.get(AppSettings, 1)
    if current is None:
        current = AppSettings(id=1)
        session.add(current)
    for col in AppSettings.__table__.columns:
        if col.name in ("id", "update_date") or col.name not in row:
            continue
        value = row[col.name]
        if value is not None and col.type.python_type is Decimal:
            value = Decimal(str(value))
        setattr(current, col.name, value)


def import_json(session: Session, data: bytes | str, *, replace: bool = True) -> dict[str, int]:
    try:
        bundle = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError alike
        raise BundleError("not a JSON file") from exc
    return import_bundle(session, bundle, replace=replace)
