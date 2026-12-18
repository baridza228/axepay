"""Add quote metadata for two-step SBP QR payments."""
from alembic import op
import sqlalchemy as sa

revision = "0005_sbp_qr_payments"
down_revision = "0004_admin_control_plane"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("payment_orders", sa.Column("provider_quote_id", sa.String(length=128), nullable=True))
    op.add_column("payment_orders", sa.Column("quote_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("payment_orders", sa.Column("returned_amount", sa.Numeric(28, 8), nullable=False, server_default="0"))
    op.alter_column("payment_orders", "account", type_=sa.String(length=2048), existing_type=sa.String(length=160), existing_nullable=False)
    op.create_index("ix_payment_orders_provider_quote_id", "payment_orders", ["provider_quote_id"])


def downgrade():
    op.drop_index("ix_payment_orders_provider_quote_id", table_name="payment_orders")
    op.alter_column("payment_orders", "account", type_=sa.String(length=160), existing_type=sa.String(length=2048), existing_nullable=False)
    op.drop_column("payment_orders", "returned_amount")
    op.drop_column("payment_orders", "quote_expires_at")
    op.drop_column("payment_orders", "provider_quote_id")
