from __future__ import annotations
from decimal import Decimal
from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models import Deposit, DepositStatus, LedgerAccount, LedgerTransaction
from app.ledger import get_or_create_account, post_transaction


class DepositReviewRequired(ValueError):
    pass


async def settle_lavepay_invoice(db: AsyncSession, deposit: Deposit, invoice: dict) -> bool:
    """Credit only a paid USDT invoice whose provider net exactly matches the quote.

    Returns True when the deposit was credited. Any unverifiable or mismatched
    settlement is held in review; no customer balance is changed.
    """
    deposit = await db.scalar(select(Deposit).where(Deposit.id == deposit.id).with_for_update())
    if deposit is None:
        raise ValueError("deposit_not_found")
    if deposit.status == DepositStatus.PAID:
        return True
    if deposit.status in {DepositStatus.FAILED, DepositStatus.EXPIRED}:
        return False

    if str(invoice.get("order_id", "")) != deposit.external_order_id:
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "invoice_order_id_mismatch", "invoice": invoice}
        return False
    if deposit.provider_invoice_id and str(invoice.get("id", "")) != deposit.provider_invoice_id:
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "invoice_id_mismatch", "invoice": invoice}
        return False
    if str(invoice.get("status", "")) != "paid":
        return False

    invoice_currency = str(invoice.get("currency") or "").upper()
    if invoice_currency not in {"USD", "USDT"}:
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "unexpected_invoice_currency", "invoice": invoice}
        return False

    paid_asset = str(invoice.get("paid_asset") or "").upper()
    if paid_asset not in {"USD", "USDT"}:
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "unexpected_paid_asset", "invoice": invoice}
        return False

    try:
        actual_gross = Decimal(str(invoice.get("amount")))
        actual_fee = Decimal(str(invoice.get("fee")))
        actual_net = Decimal(str(invoice.get("net")))
    except Exception:
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "invalid_invoice_amounts", "invoice": invoice}
        return False

    if not all(v.is_finite() and v >= 0 for v in (actual_gross, actual_fee, actual_net)) or actual_net <= 0:
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "invalid_invoice_amounts", "invoice": invoice}
        return False

    # The invoice amount is what the payer was asked to send. The actual net
    # credited to the merchant is authoritative; quote mismatches are not
    # silently socialized onto the user.
    if actual_gross - actual_fee != actual_net or actual_gross != deposit.pay_amount or actual_net != deposit.receive_amount:
        deposit.status = DepositStatus.REVIEW
        deposit.actual_gross = actual_gross
        deposit.actual_fee = actual_fee
        deposit.actual_net = actual_net
        deposit.provider_invoice_id = str(invoice.get("id") or deposit.provider_invoice_id or "") or None
        deposit.provider_payload = {"reason": "settlement_differs_from_quote", "invoice": invoice}
        return False

    clearing = await get_or_create_account(
        db, owner_type="system", owner_id="lavepay", asset="USDT", account_code="merchant_clearing"
    )
    available = await get_or_create_account(
        db, owner_type="user", owner_id=str(deposit.user_id), asset="USDT", account_code="available"
    )
    available = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == available.id).with_for_update())
    reference = f"deposit:{deposit.id}"
    existing_tx = await db.scalar(select(LedgerTransaction).where(LedgerTransaction.reference == reference))
    if existing_tx is None:
        await post_transaction(
            db,
            reference=reference,
            transaction_type="deposit_credit",
            debit_account=clearing,
            credit_account=available,
            amount=actual_net,
            description="LavePay deposit",
            metadata={
                "deposit_id": str(deposit.id),
                "provider_invoice_id": invoice.get("id"),
                "paid_via": invoice.get("paid_via"),
            },
        )

    deposit.status = DepositStatus.PAID
    deposit.provider_invoice_id = str(invoice.get("id") or deposit.provider_invoice_id or "") or None
    deposit.actual_gross = actual_gross
    deposit.actual_fee = actual_fee
    deposit.actual_net = actual_net
    deposit.provider_payload = invoice
    paid_at = invoice.get("paid_at")
    if paid_at:
        try:
            deposit.paid_at = datetime.fromisoformat(str(paid_at).replace("Z", "+00:00"))
        except ValueError:
            deposit.paid_at = datetime.now(timezone.utc)
    else:
        deposit.paid_at = datetime.now(timezone.utc)
    return True


async def settle_direct_provider_deposit(db: AsyncSession, deposit: Deposit, *, invoice_id: str, paid_amount: Decimal, net_amount: Decimal, paid_asset: str, provider_payload: dict, provider: str) -> bool:
    """Credit a direct-provider deposit only after an exact, verified USDT payment.

    The row lock and stable ledger reference make webhook and worker races safe.
    """
    deposit = await db.scalar(select(Deposit).where(Deposit.id == deposit.id).with_for_update())
    if deposit is None:
        return False
    if deposit.status == DepositStatus.PAID:
        return True
    if deposit.status in {DepositStatus.FAILED, DepositStatus.EXPIRED}:
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "late_payment_after_terminal_status", "event": provider_payload}
        return False
    if (str(invoice_id) != str(deposit.provider_invoice_id or "") or paid_asset.upper() != "USDT"
            or paid_amount != deposit.pay_amount or net_amount != deposit.receive_amount):
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {
            "reason": "provider_payment_mismatch", "event": provider_payload,
            "expected_gross": str(deposit.pay_amount), "received_gross": str(paid_amount),
            "expected_net": str(deposit.receive_amount), "received_net": str(net_amount), "asset": paid_asset,
        }
        return False
    clearing = await get_or_create_account(db, owner_type="system", owner_id=provider, asset="USDT", account_code="merchant_clearing")
    available = await get_or_create_account(db, owner_type="user", owner_id=str(deposit.user_id), asset="USDT", account_code="available")
    available = await db.scalar(select(LedgerAccount).where(LedgerAccount.id == available.id).with_for_update())
    reference = f"deposit:{deposit.id}"
    existing_tx = await db.scalar(select(LedgerTransaction).where(LedgerTransaction.reference == reference))
    if existing_tx is None:
        await post_transaction(
            db, reference=reference, transaction_type="deposit_credit", debit_account=clearing,
            credit_account=available, amount=net_amount, description=f"{provider} deposit",
            metadata={"deposit_id": str(deposit.id), "provider_invoice_id": invoice_id,
                      "provider": provider, "paid_amount": str(paid_amount), "net_amount": str(net_amount)},
        )
    deposit.status = DepositStatus.PAID
    deposit.actual_gross = paid_amount
    deposit.actual_fee = paid_amount - net_amount
    deposit.actual_net = net_amount
    deposit.provider_payload = provider_payload
    deposit.paid_at = datetime.now(timezone.utc)
    return True
