"""Components: which ones every new offer starts with.

Every active 'service' component used to be added to a new offer, delivery
included. Now each component says so itself (`in_new_offers`), so the chef can
change it on the component form.

Existing base costs (services in the Alap group) keep being added, except
Kiszállítás: not every order is delivered.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-31
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_in_new_offers"
down_revision = "0017_faster_cost_view"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "components",
        sa.Column("in_new_offers", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.execute(
        "UPDATE components c SET in_new_offers = true FROM groups g "
        "WHERE g.id = c.group_id AND g.name = 'Alap' "
        "AND c.type = 'service' AND c.name <> 'Kiszállítás'"
    )


def downgrade() -> None:
    op.drop_column("components", "in_new_offers")
