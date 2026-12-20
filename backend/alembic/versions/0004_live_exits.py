"""live mode: exit policies on signals and paper trades

Revision ID: 0004_live_exits
Revises: 0003_research_runs
Create Date: 2026-12-20

Targets become optional (trailing-stop strategies have none). Paper trades keep their timeframe, exit
policy, planned (initial) stop, bars held, a pending exit, and the vehicle (futures, shares) whose costs
apply. Signals keep their parameters, exit policy, research status and sizing per vehicle. Changing NOT NULL needs a table rebuild in
SQLite (batch mode); env.py runs migrations with foreign keys off and checks them afterwards.
"""

from collections.abc import Sequence

import sqlalchemy as sa

import tia.types
from alembic import op

revision: str = "0004_live_exits"
down_revision: str | Sequence[str] | None = "0003_research_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("paper_trades") as batch:
        batch.add_column(sa.Column("initial_stop", tia.types.Money(), nullable=True))
        batch.add_column(sa.Column("timeframe", sa.String(length=4), nullable=True))
        batch.add_column(sa.Column("exit_policy", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("bars_held", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("pending_exit", sa.String(length=12), nullable=True))
        batch.add_column(sa.Column("vehicle", sa.String(length=16), nullable=True))
        batch.alter_column("target", existing_type=sa.BIGINT(), nullable=True)
    with op.batch_alter_table("signals") as batch:
        batch.add_column(sa.Column("params", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("exit_policy", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("proven", sa.Boolean(), server_default=sa.text("0"), nullable=False))
        batch.add_column(sa.Column("vehicle", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("vehicles", sa.JSON(), nullable=True))
        batch.alter_column("target_price", existing_type=sa.BIGINT(), nullable=True)
    # Existing trades: the stop never moved, and the timeframe is the signal's
    op.execute("UPDATE paper_trades SET initial_stop = stop_loss WHERE initial_stop IS NULL")
    op.execute("UPDATE paper_trades SET timeframe = (SELECT timeframe FROM signals WHERE signals.id = paper_trades.signal_id)"
               " WHERE timeframe IS NULL")


def downgrade() -> None:
    # Rows without a target get the entry price, only so the old NOT NULL constraint holds
    op.execute("UPDATE signals SET target_price = entry_price WHERE target_price IS NULL")
    op.execute("UPDATE paper_trades SET target = entry_price WHERE target IS NULL")
    with op.batch_alter_table("signals") as batch:
        batch.alter_column("target_price", existing_type=sa.BIGINT(), nullable=False)
        batch.drop_column("vehicles")
        batch.drop_column("vehicle")
        batch.drop_column("proven")
        batch.drop_column("exit_policy")
        batch.drop_column("params")
    with op.batch_alter_table("paper_trades") as batch:
        batch.alter_column("target", existing_type=sa.BIGINT(), nullable=False)
        batch.drop_column("vehicle")
        batch.drop_column("pending_exit")
        batch.drop_column("bars_held")
        batch.drop_column("exit_policy")
        batch.drop_column("timeframe")
        batch.drop_column("initial_stop")
