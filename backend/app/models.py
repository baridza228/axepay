import enum
import uuid
from datetime import datetime
from decimal import Decimal
from sqlalchemy import (
    String, BigInteger, DateTime, ForeignKey, Numeric, Enum, Boolean,
    UniqueConstraint, Index, func
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

class Base(DeclarativeBase):
    pass

class UserStatus(str, enum.Enum):
    ACTIVE = "active"
    RESTRICTED = "restricted"
    CLOSED = "closed"

class LedgerStatus(str, enum.Enum):
    POSTED = "posted"
    REVERSED = "reversed"

class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[UserStatus] = mapped_column(Enum(UserStatus), default=UserStatus.ACTIVE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class LedgerAccount(Base):
    __tablename__ = "ledger_accounts"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_type: Mapped[str] = mapped_column(String(32))  # user / system
    owner_id: Mapped[str] = mapped_column(String(64))
    asset: Mapped[str] = mapped_column(String(16), default="USDT")
    account_code: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("owner_type", "owner_id", "asset", "account_code"),)

class LedgerTransaction(Base):
    __tablename__ = "ledger_transactions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    reference: Mapped[str] = mapped_column(String(128), unique=True)
    transaction_type: Mapped[str] = mapped_column(String(48))
    status: Mapped[LedgerStatus] = mapped_column(Enum(LedgerStatus), default=LedgerStatus.POSTED)
    description: Mapped[str | None] = mapped_column(String(255))
    metadata_json: Mapped[dict] = mapped_column("metadata", JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    entries: Mapped[list["LedgerEntry"]] = relationship(back_populates="transaction")

class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transaction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_transactions.id"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_accounts.id"), index=True)
    direction: Mapped[str] = mapped_column(String(8))  # debit / credit
    amount: Mapped[Decimal] = mapped_column(Numeric(28, 8))
    asset: Mapped[str] = mapped_column(String(16), default="USDT")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    transaction: Mapped[LedgerTransaction] = relationship(back_populates="entries")
    __table_args__ = (Index("ix_ledger_entries_account_asset", "account_id", "asset"),)

class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    key: Mapped[str] = mapped_column(String(128), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    response_json: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class ProviderEvent(Base):
    __tablename__ = "provider_events"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32))
    event_id: Mapped[str] = mapped_column(String(128))
    event_type: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict] = mapped_column(JSONB)
    processed: Mapped[bool] = mapped_column(Boolean, default=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("provider", "event_id"),)

class DepositStatus(str, enum.Enum):
    CREATED = "created"
    PENDING = "pending"
    PAID = "paid"
    REVIEW = "review"
    EXPIRED = "expired"
    FAILED = "failed"

class Deposit(Base):
    __tablename__ = "deposits"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    status: Mapped[DepositStatus] = mapped_column(Enum(DepositStatus), default=DepositStatus.CREATED)
    asset: Mapped[str] = mapped_column(String(16), default="USDT")
    receive_amount: Mapped[Decimal] = mapped_column(Numeric(28, 8))
    quoted_fee: Mapped[Decimal] = mapped_column(Numeric(28, 8))
    pay_amount: Mapped[Decimal] = mapped_column(Numeric(28, 8))
    fee_rate: Mapped[Decimal] = mapped_column(Numeric(12, 8))
    fixed_fee: Mapped[Decimal] = mapped_column(Numeric(28, 8), default=Decimal("0"))
    provider_invoice_id: Mapped[str | None] = mapped_column(String(128))
    external_order_id: Mapped[str] = mapped_column(String(128), unique=True)
    payment_url: Mapped[str | None] = mapped_column(String(2048))
    actual_gross: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    actual_fee: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    actual_net: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    provider_payload: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_reconcile_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    __table_args__ = (
        UniqueConstraint("provider", "provider_invoice_id"),
        Index("ix_deposits_provider_status", "provider", "status"),
    )

class PaymentService(Base):
    __tablename__ = "payment_services"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(128))
    category: Mapped[str] = mapped_column(String(64), index=True)
    description: Mapped[str | None] = mapped_column(String(512))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    min_amount: Mapped[Decimal] = mapped_column(Numeric(20, 2), default=Decimal("1.00"))
    max_amount: Mapped[Decimal] = mapped_column(Numeric(20, 2), default=Decimal("1000.00"))
    provider: Mapped[str | None] = mapped_column(String(64))
    provider_config: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class PaymentOrder(Base):
    __tablename__ = "payment_orders"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    service_code: Mapped[str] = mapped_column(String(64), index=True)
    account: Mapped[str] = mapped_column(String(2048))
    amount: Mapped[Decimal] = mapped_column(Numeric(20, 2))
    currency: Mapped[str] = mapped_column(String(8), default="USDT")
    status: Mapped[str] = mapped_column(String(32), default="created", index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64), default="")
    provider_order_id: Mapped[str | None] = mapped_column(String(128))
    provider_quote_id: Mapped[str | None] = mapped_column(String(128), index=True)
    quote_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    returned_amount: Mapped[Decimal] = mapped_column(Numeric(28, 8), default=Decimal("0"))
    provider_payload: Mapped[dict | None] = mapped_column(JSONB)
    reserved_amount: Mapped[Decimal] = mapped_column(Numeric(28, 8), default=Decimal("0"))
    actual_debit: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    failure_reason: Mapped[str | None] = mapped_column(String(512))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_logs"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor: Mapped[str] = mapped_column(String(64), default="admin-token")
    action: Mapped[str] = mapped_column(String(64), index=True)
    entity_type: Mapped[str] = mapped_column(String(64), index=True)
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    worker_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), default="starting")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_cycle_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_processed_count: Mapped[int] = mapped_column(BigInteger, default=0)
    last_error_count: Mapped[int] = mapped_column(BigInteger, default=0)
    last_error: Mapped[str | None] = mapped_column(String(512))


class OpsAlertState(Base):
    __tablename__ = "ops_alert_states"
    alert_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_message: Mapped[str | None] = mapped_column(String(1000))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
