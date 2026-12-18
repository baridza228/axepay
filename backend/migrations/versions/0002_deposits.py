"""Add deposit records and provider reconciliation fields."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_deposits"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    status = postgresql.ENUM("CREATED", "PENDING", "PAID", "REVIEW", "EXPIRED", "FAILED", name="depositstatus", create_type=False)
    status.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "deposits",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("status", status, nullable=False),
        sa.Column("asset", sa.String(16), nullable=False),
        sa.Column("receive_amount", sa.Numeric(28, 8), nullable=False),
        sa.Column("quoted_fee", sa.Numeric(28, 8), nullable=False),
        sa.Column("pay_amount", sa.Numeric(28, 8), nullable=False),
        sa.Column("fee_rate", sa.Numeric(12, 8), nullable=False),
        sa.Column("fixed_fee", sa.Numeric(28, 8), nullable=False),
        sa.Column("provider_invoice_id", sa.String(128)),
        sa.Column("external_order_id", sa.String(128), nullable=False, unique=True),
        sa.Column("payment_url", sa.String(2048)),
        sa.Column("actual_gross", sa.Numeric(28, 8)),
        sa.Column("actual_fee", sa.Numeric(28, 8)),
        sa.Column("actual_net", sa.Numeric(28, 8)),
        sa.Column("provider_payload", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("provider", "provider_invoice_id", name="uq_deposits_provider_invoice"),
    )
    op.create_index("ix_deposits_user_id", "deposits", ["user_id"])
    op.create_index("ix_deposits_provider_status", "deposits", ["provider", "status"])


def downgrade():
    op.drop_index("ix_deposits_provider_status", table_name="deposits")
    op.drop_index("ix_deposits_user_id", table_name="deposits")
    op.drop_table("deposits")
    sa.Enum(name="depositstatus").drop(op.get_bind(), checkfirst=True)
