"""Create persistent deposit-worker heartbeat table."""
from alembic import op
import sqlalchemy as sa

revision = "0007_worker_monitoring"
down_revision = "0006_deposit_reconciliation"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=64), primary_key=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="starting"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_cycle_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_processed_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("last_error_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(length=512), nullable=True),
    )

def downgrade():
    op.drop_table("worker_heartbeats")
