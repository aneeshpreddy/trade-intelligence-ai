"""instruments.has_intraday_volume

Revision ID: 0002_intraday_volume
Revises: de2ad6f26141
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002_intraday_volume"
down_revision: str | Sequence[str] | None = "de2ad6f26141"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A plain ADD COLUMN: SQLite supports it in place, so the table (referenced by most others) is not rebuilt.
    op.add_column("instruments", sa.Column("has_intraday_volume", sa.Boolean(), nullable=False, server_default=sa.text("1")))


def downgrade() -> None:
    with op.batch_alter_table("instruments") as batch:
        batch.drop_column("has_intraday_volume")
