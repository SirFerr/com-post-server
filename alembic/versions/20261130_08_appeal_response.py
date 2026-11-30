"""Store the moderator's reply separately from the original appeal."""

import sqlalchemy as sa
from alembic import op

revision = "20261130_08"
down_revision = "20261130_07"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("reviews")}
    if "appeal_response" not in existing:
        op.add_column("reviews", sa.Column("appeal_response", sa.String(1000), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("reviews") as batch:
        batch.drop_column("appeal_response")
