"""schema.sql describes the database the migrations build — all of it, exactly.

It had fallen behind by two tables, two columns and a WHERE in the cost view, and a
rewrite of that view based on it would have started pricing undated drafts."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)

DESCRIBE = {
    "columns": """
        SELECT table_name, column_name, data_type, numeric_precision, numeric_scale,
               is_nullable, column_default, is_identity
        FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name <> 'alembic_version'""",
    "constraints": """
        SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE connamespace = current_schema()::regnamespace AND contype <> 'n'
          AND conrelid::regclass::text <> 'alembic_version'""",
    "indexes": """
        SELECT tablename, indexname, replace(indexdef, current_schema() || '.', '')
        FROM pg_indexes
        WHERE schemaname = current_schema() AND tablename <> 'alembic_version'""",
    "views": """
        SELECT viewname, definition FROM pg_views WHERE schemaname = current_schema()
          AND starts_with(viewname, 'v_')""",
}


def test_schema_sql_matches_the_migrated_database():
    from app.db import engine

    ddl = (Path(__file__).resolve().parent.parent / "schema.sql").read_text(encoding="utf-8")

    def describe(connection, kind: str) -> set[tuple]:
        return {tuple(row) for row in connection.exec_driver_sql(DESCRIBE[kind])}

    with engine.connect() as connection:
        migrated = {kind: describe(connection, kind) for kind in DESCRIBE}
        # A schema of its own, rolled back at the end; public stays on the path for
        # the btree_gist operators.
        connection.exec_driver_sql("CREATE SCHEMA from_file")
        connection.exec_driver_sql("SET LOCAL search_path TO from_file, public")
        # Straight to the driver: many statements at once, and "%" in the comments.
        connection.connection.driver_connection.execute(ddl)
        documented = {kind: describe(connection, kind) for kind in DESCRIBE}
        connection.rollback()

    for kind in DESCRIBE:
        assert len(migrated[kind]) >= 3, kind
        assert documented[kind] - migrated[kind] == set(), f"only in schema.sql: {kind}"
        assert migrated[kind] - documented[kind] == set(), f"missing from schema.sql: {kind}"
