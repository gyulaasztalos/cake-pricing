"""Hungarian text in SQL: case-insensitive search and alphabetical order.

The production database has the C locale. There `lower('Ágnes')` leaves the "Á"
as it is (so a search for "ágnes" misses her) and ORDER BY goes by code point
("Ágnes" after "Zoltán"). Naming the ICU collation makes both right whatever the
database was created with, so every name search and sort goes through here.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, collate, func
from sqlalchemy.orm import InstrumentedAttribute

COLLATION = "hu-x-icu"

type TextColumn = InstrumentedAttribute[Any]  # nullable or not


def hu_order(column: TextColumn) -> ColumnElement[str]:
    """`column` for ORDER BY, in Hungarian alphabetical order."""
    return collate(column, COLLATION)


def hu_lower(column: TextColumn) -> ColumnElement[str]:
    """`column` in lower case, accented letters included."""
    return func.lower(collate(column, COLLATION))


def hu_contains(column: TextColumn, query: str) -> ColumnElement[bool]:
    """Case-insensitive "contains". `%` and `_` in the query are plain characters."""
    return hu_lower(column).contains(query.strip().lower(), autoescape=True)
