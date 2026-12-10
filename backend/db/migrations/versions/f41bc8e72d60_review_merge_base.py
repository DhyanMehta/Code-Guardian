"""Record the exact merge base used for analysis."""

from alembic import op
import sqlalchemy as sa

revision = "f41bc8e72d60"
down_revision = "e2a63d91ca44"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reviews", sa.Column("merge_base_sha", sa.String(40), nullable=True))


def downgrade():
    op.drop_column("reviews", "merge_base_sha")
