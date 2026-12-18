"""Persist operational alert state and deduplication cooldown."""
from alembic import op
import sqlalchemy as sa

revision = "0008_ops_alerts"
down_revision = "0007_worker_monitoring"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ops_alert_states",
        sa.Column("alert_key", sa.String(length=64), primary_key=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_message", sa.String(length=1000), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    op.drop_table("ops_alert_states")
