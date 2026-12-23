"""Készlet: rejected and cancelled offers give their boxes back.

Saving an offer takes its stock items off the shelf. A rejected or cancelled offer
never used them, but its movements used to stay, so the count drifted down with
every refused quote. The app now keeps no 'order' movement for such an offer; this
removes the ones that are already there.

A box the chef already put back by hand with a correction is now counted twice —
nothing in the data can tell that correction from any other.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0016_return_refused_stock"
down_revision = "0015_purchase_feed_matches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM stock_movements m USING offers o "
        "WHERE o.id = m.offer_id AND m.reason = 'order' "
        "AND o.status IN ('rejected', 'cancelled')"
    )


def downgrade() -> None:
    # What saving the offer wrote before: one movement per stock-item line.
    op.execute(
        "INSERT INTO stock_movements (component_id, qty_delta, reason, offer_id) "
        "SELECT oc.component_id, -oc.amount, 'order', o.id "
        "FROM offers o JOIN offer_components oc ON oc.offer_id = o.id "
        "JOIN components c ON c.id = oc.component_id "
        "WHERE o.status IN ('rejected', 'cancelled') AND c.type = 'stock_item' "
        "ORDER BY oc.id"
    )
