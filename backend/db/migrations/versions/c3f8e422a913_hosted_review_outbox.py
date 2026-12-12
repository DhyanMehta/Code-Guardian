"""Separate review executor ownership and persist hosted dispatch events."""

from alembic import op
import sqlalchemy as sa

revision = "c3f8e422a913"
down_revision = "b94e6d27a041"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reviews", sa.Column("executor", sa.String(16), server_default="local", nullable=False))
    op.add_column("reviews", sa.Column("repo_id", sa.BigInteger(), nullable=True))
    op.add_column("reviews", sa.Column("request_key", sa.String(128), nullable=True))
    op.create_unique_constraint("uq_hosted_review_request", "reviews", ["installation_id", "repo_id", "request_key"])
    op.create_table(
        "review_outbox",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_review_outbox_review_id", "review_outbox", ["review_id"], unique=True)


def downgrade():
    op.drop_table("review_outbox")
    op.drop_constraint("uq_hosted_review_request", "reviews", type_="unique")
    op.drop_column("reviews", "request_key")
    op.drop_column("reviews", "repo_id")
    op.drop_column("reviews", "executor")
