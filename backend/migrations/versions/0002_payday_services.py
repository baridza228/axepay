"""Add PayDay-style service catalog and payment orders."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_payday_services"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("payment_services",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("title", sa.String(128), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("description", sa.String(512)),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("min_amount", sa.Numeric(20,2), nullable=False, server_default="1.00"),
        sa.Column("max_amount", sa.Numeric(20,2), nullable=False, server_default="1000.00"),
        sa.Column("provider", sa.String(64)),
        sa.Column("provider_config", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_payment_services_code", "payment_services", ["code"])
    op.create_index("ix_payment_services_category", "payment_services", ["category"])
    op.create_table("payment_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("service_code", sa.String(64), nullable=False),
        sa.Column("account", sa.String(160), nullable=False),
        sa.Column("amount", sa.Numeric(20,2), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False, server_default="USDT"),
        sa.Column("status", sa.String(32), nullable=False, server_default="created"),
        sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
        sa.Column("provider_order_id", sa.String(128)),
        sa.Column("provider_payload", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_payment_orders_user_id", "payment_orders", ["user_id"])
    op.create_index("ix_payment_orders_service_code", "payment_orders", ["service_code"])
    op.create_index("ix_payment_orders_status", "payment_orders", ["status"])

def downgrade():
    op.drop_table("payment_orders")
    op.drop_table("payment_services")
