"""Vásárlások: mark per article whether its price is the price PAID.

The older SPAR receipt layout prints only what was paid (a sale price
included); the szupermarket layout and Lidl print the shelf price. The
"fizetett ár" badge used to be per shop; it now follows the receipt the
article's latest price came from.

Every SPAR article imported so far came from the older layout (the parser
refused the other one), so they are backfilled as paid prices.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_purchase_paid_price"
down_revision = "0013_purchase_feed_price"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "purchase_articles",
        sa.Column("paid_price", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.execute("UPDATE purchase_articles SET paid_price = true WHERE source = 'spar'")


def downgrade() -> None:
    op.drop_column("purchase_articles", "paid_price")
