from decimal import Decimal
from uuid import UUID
from sqlalchemy import select, func, case
from sqlalchemy.dialects.postgresql import insert as pg_insert
import uuid
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException
from app.models import LedgerAccount, LedgerEntry, LedgerTransaction

async def get_or_create_account(
    db: AsyncSession, *, owner_type: str, owner_id: str, asset: str, account_code: str
) -> LedgerAccount:
    # Atomic under concurrent first use: a read-then-insert can race on the
    # unique owner/asset/code constraint when two deposits arrive together.
    await db.execute(
        pg_insert(LedgerAccount).values(
            id=uuid.uuid4(), owner_type=owner_type, owner_id=owner_id,
            asset=asset, account_code=account_code,
        ).on_conflict_do_nothing(
            index_elements=["owner_type", "owner_id", "asset", "account_code"]
        )
    )
    account = await db.scalar(select(LedgerAccount).where(
        LedgerAccount.owner_type == owner_type,
        LedgerAccount.owner_id == owner_id,
        LedgerAccount.asset == asset,
        LedgerAccount.account_code == account_code,
    ))
    if account is None:
        raise RuntimeError("ledger_account_creation_failed")
    return account

async def account_balance(db: AsyncSession, account_id: UUID, asset: str = "USDT") -> Decimal:
    debit_total = await db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
        LedgerEntry.account_id == account_id, LedgerEntry.asset == asset, LedgerEntry.direction == "debit"
    ))
    credit_total = await db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
        LedgerEntry.account_id == account_id, LedgerEntry.asset == asset, LedgerEntry.direction == "credit"
    ))
    # Customer wallet accounts are liabilities: credits increase the user's balance.
    # System asset accounts may use the opposite normal side; this helper is for user-facing balances.
    return Decimal(credit_total or 0) - Decimal(debit_total or 0)

async def post_transaction(
    db: AsyncSession, *, reference: str, transaction_type: str,
    debit_account: LedgerAccount, credit_account: LedgerAccount,
    amount: Decimal, description: str | None = None, metadata: dict | None = None
) -> LedgerTransaction:
    if amount <= 0:
        raise ValueError("amount must be positive")
    if debit_account.asset != credit_account.asset:
        raise ValueError("asset mismatch")
    if debit_account.id == credit_account.id:
        raise ValueError("accounts must differ")

    tx = LedgerTransaction(
        reference=reference, transaction_type=transaction_type,
        description=description, metadata_json=metadata or {}
    )
    db.add(tx)
    await db.flush()
    db.add_all([
        LedgerEntry(transaction_id=tx.id, account_id=debit_account.id,
                    direction="debit", amount=amount, asset=debit_account.asset),
        LedgerEntry(transaction_id=tx.id, account_id=credit_account.id,
                    direction="credit", amount=amount, asset=credit_account.asset),
    ])
    await db.flush()
    return tx
