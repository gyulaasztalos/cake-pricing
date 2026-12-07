"""Vásárlások: remember the árfigyelő's own price of a published article.

Handing a component over to the árfigyelő sync now prices it at the feed's price
right away (the same median the daily sync would write), instead of carrying the
current unit price over until the next sync.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-08
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_purchase_feed_price"
down_revision = "0012_purchase_import"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "purchase_articles", sa.Column("arfigyelo_price", sa.Numeric(12, 2), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("purchase_articles", "arfigyelo_price")
