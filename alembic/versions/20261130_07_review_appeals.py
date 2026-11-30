"""Persist one appeal and the applied points for each review."""

import sqlalchemy as sa
from alembic import op

revision = "20261130_07"
down_revision = "20261130_06"
branch_labels = None
depends_on = None


def columns():
    return (
        sa.Column("appeal_status", sa.String(16), nullable=True),
        sa.Column("appeal_reason", sa.String(1000), nullable=True),
        sa.Column("appeal_submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("appeal_resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_points", sa.Integer(), nullable=True),
    )


def upgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("reviews")}
    for column in columns():
        if column.name not in existing:
            op.add_column("reviews", column)


def downgrade() -> None:
    with op.batch_alter_table("reviews") as batch:
        for column in columns():
            batch.drop_column(column.name)
