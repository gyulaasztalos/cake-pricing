"""Vásárlások: árfigyelő products whose NAME could be a receipt article.

SPAR and Auchan receipts print no barcode, so their articles are never found in
the árfigyelő by id. The import now searches the shop's own feed rows by name
and keeps the candidates here; the chef picks one (or none) on the review page
to hand the linked component over to the daily sync.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_purchase_feed_matches"
down_revision = "0014_purchase_paid_price"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "purchase_articles",
        sa.Column("arfigyelo_matches", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("purchase_articles", "arfigyelo_matches")
