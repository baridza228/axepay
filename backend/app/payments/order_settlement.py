from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models import LedgerAccount, PaymentOrder
from app.ledger import get_or_create_account, account_balance, post_transaction

async def reserve_order_funds(db: AsyncSession, *, user_id, order: PaymentOrder, amount: Decimal):
    available = await get_or_create_account(db, owner_type="user", owner_id=str(user_id), asset="USDT", account_code="available")
    reserved = await get_or_create_account(db, owner_type="user", owner_id=str(user_id), asset="USDT", account_code="reserved")
    available = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == available.id).with_for_update())
    reserved = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == reserved.id).with_for_update())
    balance = await account_balance(db, available.id)
    if balance < amount:
        raise ValueError("insufficient_balance")
    await post_transaction(db, reference=f"order:{order.id}:reserve", transaction_type="payment_reserve", debit_account=available, credit_account=reserved, amount=amount, description="Резервирование оплаты услуги", metadata={"order_id": str(order.id)})

async def release_order_funds(db: AsyncSession, order: PaymentOrder):
    if order.status in {"failed", "completed", "cancelled"}:
        return
    available = await get_or_create_account(db, owner_type="user", owner_id=str(order.user_id), asset="USDT", account_code="available")
    available = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == available.id).with_for_update())
    reserved = await db.scalar(select(LedgerAccount).where(LedgerAccount.owner_type == "user", LedgerAccount.owner_id == str(order.user_id), LedgerAccount.asset == "USDT", LedgerAccount.account_code == "reserved"))
    if reserved is not None:
        reserved = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == reserved.id).with_for_update())
    if reserved is None:
        order.status = "review"
        return
    amount = Decimal(order.reserved_amount or 0)
    if amount <= 0:
        order.status = "failed"
        return
    reserved_balance = await account_balance(db, reserved.id)
    if reserved_balance < amount:
        order.status = "review"
        order.failure_reason = "Reserved balance is lower than the order reserve; manual reconciliation required"
        return
    await post_transaction(db, reference=f"order:{order.id}:release", transaction_type="payment_release", debit_account=reserved, credit_account=available, amount=amount, description="Возврат резерва за услугу", metadata={"order_id": str(order.id)})
    order.status = "failed"

async def capture_order_funds(db: AsyncSession, order: PaymentOrder):
    if order.status == "completed":
        return
    # A late success notification must never spend funds after a failure event
    # has already released the reservation. Conflicting provider terminal
    # events are held for reconciliation instead of creating a negative reserve.
    if order.status in {"failed", "cancelled"}:
        order.status = "review"
        order.failure_reason = "Conflicting provider terminal events: success arrived after funds were released"
        return
    available = await get_or_create_account(db, owner_type="user", owner_id=str(order.user_id), asset="USDT", account_code="available")
    available = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == available.id).with_for_update())
    reserved = await db.scalar(select(LedgerAccount).where(LedgerAccount.owner_type == "user", LedgerAccount.owner_id == str(order.user_id), LedgerAccount.asset == "USDT", LedgerAccount.account_code == "reserved"))
    clearing = await get_or_create_account(db, owner_type="system", owner_id="lavepay", asset="USDT", account_code="service_clearing")
    if reserved is not None:
        reserved = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == reserved.id).with_for_update())
    if reserved is None:
        order.status = "review"
        return
    reserved_amount = Decimal(order.reserved_amount or 0)
    amount = Decimal(order.actual_debit if order.actual_debit is not None else reserved_amount)
    if amount <= 0 or amount > reserved_amount:
        order.status = "review"
        order.failure_reason = "Provider debit is outside reserved amount"
        return
    reserved_balance = await account_balance(db, reserved.id)
    if reserved_balance < amount:
        order.status = "review"
        order.failure_reason = "Provider reported success but the order reserve is no longer available; manual reconciliation required"
        return
    await post_transaction(db, reference=f"order:{order.id}:capture", transaction_type="payment_capture", debit_account=reserved, credit_account=clearing, amount=amount, description="Оплата услуги", metadata={"order_id": str(order.id), "provider_debit": str(amount)})
    remainder = reserved_amount - amount
    if remainder > 0:
        await post_transaction(db, reference=f"order:{order.id}:release-remainder", transaction_type="payment_release", debit_account=reserved, credit_account=available, amount=remainder, description="Возврат неиспользованного резерва", metadata={"order_id": str(order.id)})
    order.status = "completed"


async def reverse_order_funds(db: AsyncSession, order: PaymentOrder, returned_total: Decimal, *, event_id: str):
    """Credit only the newly returned provider amount; provider `returned` is cumulative."""
    if order.status != "completed":
        order.status = "review"
        order.failure_reason = "Provider reversal arrived before a completed capture"
        return
    previous = Decimal(order.returned_amount or 0)
    total = Decimal(returned_total)
    captured = Decimal(order.actual_debit or 0)
    if total < previous or total > captured:
        order.status = "review"
        order.failure_reason = "Provider returned amount is outside captured amount"
        return
    delta = total - previous
    if delta <= 0:
        return
    available = await get_or_create_account(db, owner_type="user", owner_id=str(order.user_id), asset="USDT", account_code="available")
    clearing = await get_or_create_account(db, owner_type="system", owner_id="lavepay", asset="USDT", account_code="service_clearing")
    available = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == available.id).with_for_update())
    clearing = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == clearing.id).with_for_update())
    safe_event = format(total, ".8f").replace(".", "-")
    await post_transaction(
        db, reference=f"order:{order.id}:reversal:{safe_event}", transaction_type="payment_reversal",
        debit_account=clearing, credit_account=available, amount=delta,
        description="Возврат оплаты по СБП QR",
        metadata={"order_id": str(order.id), "provider_returned_total": str(total), "provider_event_id": str(event_id)[:128]},
    )
    order.returned_amount = total
