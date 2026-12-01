"""Címke / Gyártmánylap: allergen data on components + the two document templates.

* ``components.allergen`` — the ingredient itself is an allergen (búzaliszt, tojás):
  printed bold + underlined on the label and the production sheet.
* ``components.sub_ingredients`` — the ingredient's OWN ingredient list as printed
  on the manufacturer's label (mascarpone → "tejszín, víz, …"), with allergens
  marked by the chef in the lightweight markup (``==tej==``). Printed in
  parentheses after the ingredient.
* ``app_settings.label_template`` / ``production_sheet_template`` — the chef's
  Jinja (sandboxed) templates. NULL means "use the built-in default" (defined in
  app/services/documents.py), so improving the default reaches every install that
  never customised it, and the migration never has to freeze a copy of the text.
* ``app_settings.label_width_mm`` / ``label_height_mm`` — the sticker size, so a
  different label roll needs no release.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_labels"
down_revision = "0009_offer_payments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "components",
        sa.Column("allergen", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("components", sa.Column("sub_ingredients", sa.Text(), nullable=True))

    op.add_column("app_settings", sa.Column("label_template", sa.Text(), nullable=True))
    op.add_column("app_settings", sa.Column("production_sheet_template", sa.Text(), nullable=True))
    op.add_column(
        "app_settings",
        sa.Column("label_width_mm", sa.Integer(), nullable=False, server_default=sa.text("100")),
    )
    op.add_column(
        "app_settings",
        sa.Column("label_height_mm", sa.Integer(), nullable=False, server_default=sa.text("70")),
    )
    op.create_check_constraint(
        "app_settings_label_size_check",
        "app_settings",
        "label_width_mm BETWEEN 20 AND 300 AND label_height_mm BETWEEN 20 AND 300",
    )


def downgrade() -> None:
    op.drop_constraint("app_settings_label_size_check", "app_settings", type_="check")
    op.drop_column("app_settings", "label_height_mm")
    op.drop_column("app_settings", "label_width_mm")
    op.drop_column("app_settings", "production_sheet_template")
    op.drop_column("app_settings", "label_template")
    op.drop_column("components", "sub_ingredients")
    op.drop_column("components", "allergen")
