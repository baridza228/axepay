"""Add scheduling field for background deposit reconciliation."""
from alembic import op
import sqlalchemy as sa

revision = "0006_deposit_reconciliation"
down_revision = "0005_sbp_qr_payments"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("deposits", sa.Column("next_reconcile_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_deposits_next_reconcile_at", "deposits", ["next_reconcile_at"])


def downgrade():
    op.drop_index("ix_deposits_next_reconcile_at", table_name="deposits")
    op.drop_column("deposits", "next_reconcile_at")
