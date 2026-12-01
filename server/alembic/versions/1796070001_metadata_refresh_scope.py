"""Persist the scope of manually requested metadata refreshes."""

import sqlalchemy as sa

from alembic import op

revision = "metadata_refresh_scope"
down_revision = "playback_file_revision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("metadata_job", sa.Column("recursive", sa.Boolean(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("metadata_job") as batch:
        batch.drop_column("recursive")
