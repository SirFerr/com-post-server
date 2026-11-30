"""Store ML-specific corrections to moderated photos."""

import sqlalchemy as sa
from alembic import op


revision = "20261130_06"
down_revision = "20260919_05"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("ml_review_annotations"):
        return
    op.create_table(
        "ml_review_annotations",
        sa.Column("review_id", sa.String(36), sa.ForeignKey("reviews.id"), primary_key=True),
        sa.Column("annotations", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("ml_review_annotations")
