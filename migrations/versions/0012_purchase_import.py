"""Purchase import (Vásárlások): shop articles seen on receipts + their component links.

Prices of components the árfigyelő does not cover are refreshed from receipt
exports the chef uploads (pilot: lidl.hu "Nyugtáim"). No receipt is stored — only
one row per article (latest shelf price + date) and the chef-confirmed link to a
component with its pack size.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_purchase_import"
down_revision = "0011_display_name"
branch_labels = None
depends_on = None


def _stamps() -> list[sa.Column]:
    return [
        sa.Column(
            "entry_date", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "update_date", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "purchase_articles",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("weighed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("last_unit_price", sa.Numeric(12, 2), nullable=False),
        sa.Column("last_purchase_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("arfigyelo_id", sa.Text(), nullable=True),
        sa.Column("arfigyelo_pack", sa.Numeric(12, 3), nullable=True),
        sa.Column("arfigyelo_unit", sa.Text(), nullable=True),
        sa.Column("ignored", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        *_stamps(),
    )
    op.create_index(
        "uq_purchase_articles_source_ext",
        "purchase_articles",
        ["source", "external_id"],
        unique=True,
    )
    op.create_table(
        "purchase_links",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column(
            "article_id",
            sa.BigInteger(),
            sa.ForeignKey("purchase_articles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "component_id",
            sa.BigInteger(),
            sa.ForeignKey("components.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("pack_amount", sa.Numeric(12, 3), nullable=False),
        sa.Column("pack_guessed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        *_stamps(),
        sa.CheckConstraint("pack_amount > 0", name="purchase_links_pack_positive"),
    )
    op.create_index(
        "uq_purchase_links_article_component",
        "purchase_links",
        ["article_id", "component_id"],
        unique=True,
    )
    op.create_index("idx_purchase_links_component", "purchase_links", ["component_id"])


def downgrade() -> None:
    op.drop_table("purchase_links")
    op.drop_table("purchase_articles")
