"""Component "Megjelenítési név": the name printed on the Címke / Gyártmánylap.

Optional. NULL means "print the component's own name". Either way the documents
print it lower-cased (app/services/documents.py), so this column stores the
chef's text verbatim.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-06
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_display_name"
down_revision = "0010_labels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("components", sa.Column("display_name", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("components", "display_name")
