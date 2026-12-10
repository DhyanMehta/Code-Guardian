"""Persist hosted dispatch generations, leases and validated evidence."""

from alembic import op
import sqlalchemy as sa

revision = "e2a63d91ca44"
down_revision = "c3f8e422a913"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reviews", sa.Column("dispatch_generation", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("reviews", sa.Column("execution_lease_until", sa.DateTime(timezone=True)))
    op.add_column("reviews", sa.Column("hosted_evidence", sa.Text()))
    for column in (
        sa.Column("generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("publish_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("publish_claim", sa.Uuid()),
        sa.Column("publish_lease_until", sa.DateTime(timezone=True)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("message_id", sa.String(255)),
        sa.Column("publish_failure", sa.String(32)),
        sa.Column("sandbox_name", sa.String(128)),
        sa.Column("sandbox_cleanup_after", sa.DateTime(timezone=True)),
    ):
        op.add_column("review_outbox", column)
    op.drop_index("ix_review_outbox_review_id", table_name="review_outbox")
    op.create_index("ix_review_outbox_review_id", "review_outbox", ["review_id"])
    op.create_unique_constraint("uq_review_outbox_generation", "review_outbox", ["review_id", "generation"])
    op.create_index("ix_review_outbox_due", "review_outbox", ["available_at"])


def downgrade():
    # The old schema cannot represent hosted execution or publication state.
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM review_outbox WHERE generation > 1 OR published_at IS NOT NULL
                     OR publish_attempts > 0 OR sandbox_name IS NOT NULL)
             OR EXISTS (SELECT 1 FROM reviews WHERE execution_lease_until IS NOT NULL
                         OR hosted_evidence IS NOT NULL)
          THEN RAISE EXCEPTION 'Drain and export hosted execution state before downgrading'; END IF;
        END $$
    """)
    op.drop_index("ix_review_outbox_due", table_name="review_outbox")
    op.drop_constraint("uq_review_outbox_generation", "review_outbox", type_="unique")
    op.drop_index("ix_review_outbox_review_id", table_name="review_outbox")
    op.create_index("ix_review_outbox_review_id", "review_outbox", ["review_id"], unique=True)
    for name in (
        "sandbox_cleanup_after", "sandbox_name", "publish_failure", "message_id", "published_at", "publish_lease_until",
        "publish_claim", "publish_attempts", "available_at", "generation",
    ):
        op.drop_column("review_outbox", name)
    for name in ("hosted_evidence", "execution_lease_until", "dispatch_generation"):
        op.drop_column("reviews", name)
