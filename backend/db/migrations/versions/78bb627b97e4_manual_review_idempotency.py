"""Add nullable manual review operation keys."""

from alembic import op
import sqlalchemy as sa

revision = "78bb627b97e4"
down_revision = "45bd197e0f83"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reviews", sa.Column("manual_request_key", sa.String(36), nullable=True))
    op.create_unique_constraint("uq_manual_review_request", "reviews",
                                ["requested_by", "installation_id", "repo_id", "manual_request_key"])


def downgrade():
    with op.batch_alter_table("reviews") as batch:
        batch.drop_constraint("uq_manual_review_request", type_="unique")
        batch.drop_column("manual_request_key")
