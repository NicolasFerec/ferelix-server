"""Track the physical file revision of each playback session."""

import sqlalchemy as sa

from alembic import op

revision = "playback_file_revision"
down_revision = "metadata_catalogue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("playback_session", sa.Column("file_state_revision", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("playback_session") as batch:
        batch.drop_column("file_state_revision")
