"""Merge deposit and PayDay service branches; add order reservation fields."""
from alembic import op
import sqlalchemy as sa

revision = "0003_order_reservations"
down_revision = ("0002_deposits", "0002_payday_services")
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("payment_orders", sa.Column("request_hash", sa.String(64), nullable=False, server_default=""))
    op.add_column("payment_orders", sa.Column("reserved_amount", sa.Numeric(28, 8), nullable=False, server_default="0"))
    op.add_column("payment_orders", sa.Column("actual_debit", sa.Numeric(28, 8), nullable=True))
    op.add_column("payment_orders", sa.Column("failure_reason", sa.String(512), nullable=True))
    op.add_column("payment_orders", sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))

def downgrade():
    op.drop_column("payment_orders", "completed_at")
    op.drop_column("payment_orders", "request_hash")
    op.drop_column("payment_orders", "failure_reason")
    op.drop_column("payment_orders", "actual_debit")
    op.drop_column("payment_orders", "reserved_amount")
