"""Account recovery. Leave deprecated nullable email columns intact for rollback."""

import sqlalchemy as sa

from alembic import op

revision = "account_recovery"
down_revision = "device_sessions"


def upgrade() -> None:
    op.add_column("user", sa.Column("temporary_until", sa.DateTime()))
    op.add_column("user", sa.Column("recovery_id", sa.String(32)))
    op.add_column("user", sa.Column("recovery_at", sa.DateTime()))


def downgrade() -> None:
    for name in ("temporary_until", "recovery_id", "recovery_at"):
        op.drop_column("user", name)
