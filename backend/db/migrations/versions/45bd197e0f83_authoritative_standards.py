"""Store immutable Pinecone source revisions."""

from alembic import op
import sqlalchemy as sa

revision = "45bd197e0f83"
down_revision = "f41bc8e72d60"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("installations", sa.Column("pinecone_standards_version", sa.String(64)))
    op.create_table(
        "standards_revisions",
        sa.Column("version", sa.String(64), primary_key=True),
        sa.Column("installation_id", sa.Integer(), sa.ForeignKey("installations.id"), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.String(100), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("indexed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_standards_revisions_installation_id", "standards_revisions", ["installation_id"])


def downgrade():
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM standards_revisions)
          THEN RAISE EXCEPTION 'Export and retire standards revisions before downgrading'; END IF;
        END $$
    """)
    op.drop_table("standards_revisions")
    op.drop_column("installations", "pinecone_standards_version")
