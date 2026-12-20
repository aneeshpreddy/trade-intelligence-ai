"""research_runs table

Revision ID: 0003_research_runs
Revises: 0002_intraday_volume
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa

import tia.types
from alembic import op

revision: str = "0003_research_runs"
down_revision: str | Sequence[str] | None = "0002_intraday_volume"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "research_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("strategy_id", sa.String(length=40), nullable=False),
        sa.Column("strategy_version", sa.Integer(), nullable=False),
        sa.Column("timeframe", sa.String(length=4), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("created_at", tia.types.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["strategy_id"], ["strategies.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_research_strategy_created", "research_runs", ["strategy_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_research_strategy_created", table_name="research_runs")
    op.drop_table("research_runs")
