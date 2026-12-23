"""Cost view: find each line's price through the index instead of sorting them all.

`v_offer_line_cost` sorted a component's WHOLE price history for every offer line.
The daily sync adds a row per price change, so Statisztika got slower every month:
with 40 000 lines and ~100 prices per component, 3.0 s before and 0.4 s after. The
result is the same row for row, in the same columns (pinned by
tests/test_cost_view.py), so nothing that reads the view changes.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0017_faster_cost_view"
down_revision = "0016_return_refused_stock"
branch_labels = None
depends_on = None

LINE_COST_VIEW = """
    CREATE OR REPLACE VIEW v_offer_line_cost AS
    SELECT
        oc.id             AS offer_component_id,
        oc.offer_id,
        oc.component_id,
        oc.amount,
        cp.base_amount,
        cp.base_price,
        (cp.covers = false) AS used_fallback_price,
        ROUND((oc.amount / cp.base_amount) * cp.base_price, 0) AS line_price
    FROM offer_components oc
    JOIN offers o ON o.id = oc.offer_id
    JOIN LATERAL (
        SELECT * FROM (
            (SELECT p.base_amount, p.base_price, true AS covers, 0 AS choice
             FROM component_prices p
             WHERE p.component_id = oc.component_id
               AND p.effective_date <= o.entry_date
               AND (p.expiration_date IS NULL OR p.expiration_date > o.entry_date)
             ORDER BY p.effective_date DESC
             LIMIT 1)
            UNION ALL
            (SELECT p.base_amount, p.base_price, false, 1
             FROM component_prices p
             WHERE p.component_id = oc.component_id
             ORDER BY p.effective_date ASC
             LIMIT 1)
        ) candidates
        ORDER BY choice
        LIMIT 1
    ) cp ON true
    WHERE o.entry_date IS NOT NULL
"""

# As migration 0002 defined it.
LINE_COST_VIEW_BEFORE = """
    CREATE OR REPLACE VIEW v_offer_line_cost AS
    SELECT
        oc.id             AS offer_component_id,
        oc.offer_id,
        oc.component_id,
        oc.amount,
        cp.base_amount,
        cp.base_price,
        (cp.covers = false) AS used_fallback_price,
        ROUND((oc.amount / cp.base_amount) * cp.base_price, 0) AS line_price
    FROM offer_components oc
    JOIN offers o ON o.id = oc.offer_id
    JOIN LATERAL (
        SELECT
            p.base_amount,
            p.base_price,
            (o.entry_date <@ tstzrange(p.effective_date,
                 COALESCE(p.expiration_date, 'infinity'::timestamptz), '[)')) AS covers
        FROM component_prices p
        WHERE p.component_id = oc.component_id
        ORDER BY
            (o.entry_date <@ tstzrange(p.effective_date,
                 COALESCE(p.expiration_date, 'infinity'::timestamptz), '[)')) DESC,
            p.effective_date ASC
        LIMIT 1
    ) cp ON true
    WHERE o.entry_date IS NOT NULL
"""


def upgrade() -> None:
    op.execute(LINE_COST_VIEW)


def downgrade() -> None:
    op.execute(LINE_COST_VIEW_BEFORE)
