from decimal import Decimal
from uuid import UUID
import asyncio, hashlib, hmac, json, re, time
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import select, func, case
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from app.config import settings
from app.db import get_db
from app.models import User, UserStatus, LedgerAccount, LedgerTransaction, LedgerEntry, PaymentService, PaymentOrder, ProviderEvent, Deposit, DepositStatus, AdminAuditLog, WorkerHeartbeat
from app.payments.auth import current_user
from app.payments.lavepay import LavePayClient, LavePayError
from app.payments.xrocket import XRocketClient, XRocketError
from app.payments.cryptopay import CryptoPayClient, CryptoPayError
from app.payments.order_settlement import reserve_order_funds, release_order_funds, capture_order_funds, reverse_order_funds
from app.payments.signatures import verify_lavepay_signature, verify_xrocket_signature, verify_cryptopay_signature
from app.ledger import account_balance, get_or_create_account, post_transaction
from app.payments.pricing import quote_deposit
from app.payments.deposit_settlement import settle_lavepay_invoice, settle_direct_provider_deposit

router = APIRouter(tags=["wallet-and-payments"])

class ServiceOut(BaseModel):
    id: UUID
    code: str
    title: str
    category: str
    description: str | None
    enabled: bool
    class Config: from_attributes = True

class OrderIn(BaseModel):
    service_code: str = Field(min_length=2, max_length=64)
    account: str = Field(min_length=1, max_length=160)
    amount: Decimal = Field(gt=0, max_digits=20, decimal_places=2)
    max_debit: Decimal = Field(gt=0, max_digits=20, decimal_places=8)
    details: dict = Field(default_factory=dict)
    idempotency_key: str = Field(min_length=16, max_length=64)

class QRQuoteIn(BaseModel):
    qr: str = Field(min_length=12, max_length=2048)

class QRQuoteOut(BaseModel):
    order_id: UUID
    status: str
    payee: str
    amount_rub: Decimal
    debit: Decimal
    currency: str = "USDT"
    rate: Decimal | None = None
    expires_at: datetime

class OrderOut(BaseModel):
    id: UUID
    service_code: str
    account: str
    amount: Decimal
    currency: str
    status: str
    provider_order_id: str | None = None
    reserved_amount: Decimal | None = None
    actual_debit: Decimal | None = None
    failure_reason: str | None = None
    returned_amount: Decimal | None = None
    updated_at: datetime | None = None
    class Config: from_attributes = True


class DepositIn(BaseModel):
    receive_amount: Decimal = Field(gt=0, max_digits=20, decimal_places=2)
    provider: str = Field(default="lavepay", pattern="^(xrocket|cryptopay|lavepay)$")


class DepositQuoteOut(BaseModel):
    asset: str = "USDT"
    receive_amount: Decimal
    fee_amount: Decimal
    pay_amount: Decimal
    fee_rate: Decimal
    fixed_fee: Decimal


class DepositOut(BaseModel):
    id: UUID
    provider: str
    status: str
    asset: str
    receive_amount: Decimal
    quoted_fee: Decimal
    pay_amount: Decimal
    payment_url: str | None = None
    actual_net: Decimal | None = None
    actual_fee: Decimal | None = None
    failure_reason: str | None = None
    created_at: datetime | None = None
    paid_at: datetime | None = None


def deposit_output(deposit: Deposit) -> dict:
    reason = None
    if isinstance(deposit.provider_payload, dict):
        reason = deposit.provider_payload.get("reason")
    return {
        "id": deposit.id, "provider": deposit.provider, "status": deposit.status.value if hasattr(deposit.status, "value") else str(deposit.status),
        "asset": deposit.asset, "receive_amount": deposit.receive_amount,
        "quoted_fee": deposit.quoted_fee, "pay_amount": deposit.pay_amount,
        "payment_url": deposit.payment_url, "actual_net": deposit.actual_net,
        "actual_fee": deposit.actual_fee, "failure_reason": reason,
        "created_at": deposit.created_at, "paid_at": deposit.paid_at,
    }


@router.post("/deposits/quote", response_model=DepositQuoteOut)
async def quote_new_deposit(
    payload: DepositIn,
    user: User = Depends(current_user),
):
    """Return the server-calculated hosted-invoice quote for the Mini App."""
    provider = payload.provider
    fee_rate = Decimal(getattr(settings, f"payment_fee_{provider}"))
    fixed_fee = Decimal(getattr(settings, f"payment_fixed_fee_{provider}"))
    try:
        quote = quote_deposit(payload.receive_amount, fee_rate=fee_rate, fixed_fee=fixed_fee)
    except (ValueError, ArithmeticError) as exc:
        raise HTTPException(422, "Invalid deposit amount or fee configuration") from exc
    if quote.pay_amount < Decimal("0.10") or quote.pay_amount > Decimal("10000.00"):
        raise HTTPException(422, "Invoice amount must be between 0.10 and 10000 USDT")
    return {
        "asset": "USDT",
        "receive_amount": quote.receive_amount,
        "fee_amount": quote.fee_amount,
        "pay_amount": quote.pay_amount,
        "fee_rate": quote.fee_rate,
        "fixed_fee": quote.fixed_fee,
    }


@router.post("/deposits", response_model=DepositOut)
async def create_deposit(
    payload: DepositIn,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=16, max_length=64),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    provider = payload.provider
    token_config = {"lavepay": settings.lavepay_api_key, "xrocket": settings.xrocket_api_token, "cryptopay": settings.cryptopay_api_token}
    if not token_config[provider]:
        raise HTTPException(503, f"{provider} is not configured")
    if provider == "xrocket" and (not settings.xrocket_webhook_url or not settings.xrocket_webhook_url.startswith("https://")):
        raise HTTPException(503, "XROCKET_WEBHOOK_URL must be a public HTTPS URL")
    fee_rate = Decimal(getattr(settings, f"payment_fee_{provider}"))
    fixed_fee = Decimal(getattr(settings, f"payment_fixed_fee_{provider}"))
    try:
        quote = quote_deposit(payload.receive_amount, fee_rate=fee_rate, fixed_fee=fixed_fee)
    except (ValueError, ArithmeticError) as exc:
        raise HTTPException(422, "Invalid deposit amount or fee configuration") from exc
    if quote.pay_amount < Decimal("0.10") or quote.pay_amount > Decimal("10000.00"):
        raise HTTPException(422, "Invoice amount must be between 0.10 and 10000 USDT")

    stable = hashlib.sha256(f"{provider}:{user.id}:{idempotency_key}".encode()).hexdigest()[:56]
    external_order_id = f"pd-{provider[:3]}-" + stable
    deposit = await db.scalar(select(Deposit).where(Deposit.external_order_id == external_order_id).with_for_update())
    if deposit is not None:
        if deposit.receive_amount != payload.receive_amount or deposit.pay_amount != quote.pay_amount:
            raise HTTPException(409, "Idempotency key reused with a different amount")
        if deposit.payment_url or deposit.status in {DepositStatus.PAID, DepositStatus.EXPIRED, DepositStatus.FAILED}:
            return deposit_output(deposit)
    else:
        deposit = Deposit(
            user_id=user.id, provider=provider, status=DepositStatus.CREATED, asset="USDT",
            receive_amount=quote.receive_amount, quoted_fee=quote.fee_amount, pay_amount=quote.pay_amount,
            fee_rate=quote.fee_rate, fixed_fee=quote.fixed_fee, external_order_id=external_order_id,
        )
        db.add(deposit)
        await db.commit()
        await db.refresh(deposit)

    # Keep a row lock while calling the provider. Concurrent retries with the same
    # idempotency key wait here and then return the already-created invoice.
    deposit = await db.scalar(select(Deposit).where(Deposit.id == deposit.id).with_for_update())
    try:
        if provider == "lavepay":
            client = LavePayClient(settings.lavepay_api_key, base_url=settings.lavepay_base_url)
            invoice = await client.create_invoice(
                amount=deposit.pay_amount, order_id=deposit.external_order_id,
                description=f"PayDay balance top-up {str(deposit.id)[:8]}",
                payload=json.dumps({"deposit_id": str(deposit.id), "user_id": str(user.id)}, separators=(",", ":")), ttl=3600,
            )
            invoice_id = str(invoice.get("id") or "")
            invoice_amount = Decimal(str(invoice.get("amount", "0")))
            payment_url = invoice.get("pay_url")
            valid = str(invoice.get("order_id", "")) == deposit.external_order_id and invoice_amount == deposit.pay_amount and bool(invoice_id and payment_url)
        elif provider == "xrocket":
            client = XRocketClient(settings.xrocket_api_token, base_url=settings.xrocket_base_url)
            callback_url = settings.xrocket_webhook_url
            invoice = await client.create_usdt_invoice(
                amount=deposit.pay_amount, client_invoice_id=deposit.external_order_id,
                description=f"PayDay balance top-up {str(deposit.id)[:8]}", callback_url=callback_url,
                payload={"deposit_id": str(deposit.id), "user_id": str(user.id)},
            )
            invoice_id = str(invoice.get("id") or "")
            invoice_amount = Decimal(str(invoice.get("priceAmount", "0")))
            payment_url = invoice.get("_payment_url")
            valid = str(invoice.get("clientInvoiceId", "")) == deposit.external_order_id and invoice_amount == deposit.pay_amount and str(invoice.get("priceCurrency", "USDT")).upper() == "USDT" and bool(invoice_id and payment_url)
        else:
            client = CryptoPayClient(settings.cryptopay_api_token, base_url=settings.cryptopay_base_url)
            invoice = await client.create_usdt_invoice(
                amount=deposit.pay_amount, description=f"PayDay balance top-up {str(deposit.id)[:8]}",
                payload=json.dumps({"deposit_id": str(deposit.id), "user_id": str(user.id), "external_order_id": deposit.external_order_id}, separators=(",", ":")),
            )
            invoice_id = str(invoice.get("invoice_id") or "")
            invoice_amount = Decimal(str(invoice.get("amount", "0")))
            payment_url = invoice.get("bot_invoice_url") or invoice.get("pay_url")
            valid = invoice_amount == deposit.pay_amount and str(invoice.get("asset", "USDT")).upper() == "USDT" and bool(invoice_id and payment_url)
    except HTTPException:
        raise
    except (LavePayError, XRocketError, CryptoPayError) as exc:
        deposit = await db.scalar(select(Deposit).where(Deposit.id == deposit.id).with_for_update())
        definite_rejection = getattr(exc, "status_code", None) is not None and getattr(exc, "status_code") < 500
        deposit.status = DepositStatus.FAILED if definite_rejection else DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "invoice_creation_failed" if definite_rejection else "invoice_creation_outcome_unknown", "provider_error": str(exc)[:300]}
        await db.commit()
        return deposit_output(deposit)
    except Exception as exc:
        deposit = await db.scalar(select(Deposit).where(Deposit.id == deposit.id).with_for_update())
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "invoice_creation_outcome_unknown", "provider_error": str(exc)[:200]}
        await db.commit()
        return deposit_output(deposit)

    deposit = await db.scalar(select(Deposit).where(Deposit.id == deposit.id).with_for_update())
    if not valid:
        deposit.status = DepositStatus.REVIEW
        deposit.provider_payload = {"reason": "invoice_creation_response_mismatch", "invoice": invoice}
    else:
        deposit.provider_invoice_id = invoice_id
        deposit.payment_url = payment_url
        deposit.provider_payload = invoice
        status = str(invoice.get("status", "active")).lower()
        if provider == "lavepay" and status == "paid":
            await settle_lavepay_invoice(db, deposit, invoice)
        elif status in {"active", "pending", "unpaid"} and deposit.payment_url:
            deposit.status = DepositStatus.PENDING
        elif status in {"expired"}:
            deposit.status = DepositStatus.EXPIRED
        elif status in {"cancelled", "canceled", "failed"}:
            deposit.status = DepositStatus.FAILED
        else:
            deposit.status = DepositStatus.REVIEW
    await db.commit()
    await db.refresh(deposit)
    return deposit_output(deposit)


@router.get("/deposits", response_model=list[DepositOut])
async def list_deposits(
    limit: int = Query(50, ge=1, le=100),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    deposits = (await db.scalars(
        select(Deposit).where(Deposit.user_id == user.id)
        .order_by(Deposit.created_at.desc()).limit(limit)
    )).all()
    return [deposit_output(item) for item in deposits]


@router.get("/deposits/{deposit_id}", response_model=DepositOut)
async def get_deposit(
    deposit_id: UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    deposit = await db.scalar(select(Deposit).where(Deposit.id == deposit_id, Deposit.user_id == user.id))
    if deposit is None:
        raise HTTPException(404, "Deposit not found")
    if deposit.provider == "lavepay" and deposit.status in {DepositStatus.CREATED, DepositStatus.PENDING, DepositStatus.REVIEW} and settings.lavepay_api_key:
        client = LavePayClient(settings.lavepay_api_key, base_url=settings.lavepay_base_url)
        try:
            if deposit.provider_invoice_id:
                invoice = await client.get_invoice(deposit.provider_invoice_id)
            else:
                invoice = await client.create_invoice(
                    amount=deposit.pay_amount, order_id=deposit.external_order_id,
                    description=f"PayDay balance top-up {str(deposit.id)[:8]}",
                    payload=json.dumps({"deposit_id": str(deposit.id), "user_id": str(user.id)}, separators=(",", ":")), ttl=3600,
                )
                try:
                    recovered_amount = Decimal(str(invoice.get("amount", "0")))
                except Exception as exc:
                    raise LavePayError("Invoice recovery response mismatch") from exc
                if str(invoice.get("order_id", "")) != deposit.external_order_id or recovered_amount != deposit.pay_amount or not invoice.get("id"):
                    raise LavePayError("Invoice recovery response mismatch")
                deposit.provider_invoice_id = str(invoice.get("id") or "") or None
                deposit.payment_url = invoice.get("pay_url")
            if invoice.get("status") == "paid":
                await settle_lavepay_invoice(db, deposit, invoice)
            elif invoice.get("status") == "expired":
                deposit.status = DepositStatus.EXPIRED
                deposit.provider_payload = invoice
            elif invoice.get("status") == "cancelled":
                deposit.status = DepositStatus.FAILED
                deposit.provider_payload = invoice
            elif invoice.get("status") == "active":
                deposit.status = DepositStatus.PENDING
                deposit.provider_payload = invoice
            await db.commit()
            await db.refresh(deposit)
        except LavePayError:
            await db.rollback()
        except Exception:
            await db.rollback()
    if deposit.provider == "xrocket" and deposit.status in {DepositStatus.CREATED, DepositStatus.PENDING, DepositStatus.REVIEW} and settings.xrocket_api_token:
        try:
            client = XRocketClient(settings.xrocket_api_token, base_url=settings.xrocket_base_url)
            invoice = await client.get_invoice(invoice_id=deposit.provider_invoice_id, client_invoice_id=deposit.external_order_id)
            status = str(invoice.get("status", "")).lower()
            if status == "paid":
                payments = await client.get_invoice_payments(str(invoice.get("id") or deposit.provider_invoice_id)) if hasattr(client, "get_invoice_payments") else []
                payment = payments[0] if payments else {}
                if payment.get("status") == "paid" and payment.get("finalizedAt"):
                    await settle_direct_provider_deposit(db, deposit, invoice_id=str(invoice.get("id") or ""), paid_amount=Decimal(str(payment.get("payAmount", "0"))), net_amount=Decimal(str(payment.get("receiveAmount", "0"))), paid_asset=str(payment.get("receiveCurrency") or payment.get("payCurrency", "")), provider_payload={"invoice": invoice, "payment": payment}, provider="xrocket")
                else:
                    deposit.status = DepositStatus.REVIEW
                    deposit.provider_payload = {"reason": "xrocket_paid_invoice_without_confirmed_payment", "invoice": invoice}
            elif status == "expired": deposit.status = DepositStatus.EXPIRED
            elif status == "cancelled": deposit.status = DepositStatus.FAILED
            elif status == "active": deposit.status = DepositStatus.PENDING
            await db.commit(); await db.refresh(deposit)
        except Exception:
            await db.rollback()
    elif deposit.provider == "cryptopay" and deposit.status in {DepositStatus.CREATED, DepositStatus.PENDING, DepositStatus.REVIEW} and settings.cryptopay_api_token and deposit.provider_invoice_id:
        try:
            client = CryptoPayClient(settings.cryptopay_api_token, base_url=settings.cryptopay_base_url)
            invoice = await client.get_invoice(deposit.provider_invoice_id)
            status = str(invoice.get("status", "")).lower()
            if status == "paid":
                fee_amount = Decimal(str(invoice.get("fee_amount", "0")))
                if fee_amount > 0 and str(invoice.get("fee_asset", "")).upper() != "USDT":
                    deposit.status = DepositStatus.REVIEW
                    deposit.provider_payload = {"reason": "cryptopay_fee_asset_mismatch", "invoice": invoice}
                else:
                    net = Decimal(str(invoice.get("amount", "0"))) - fee_amount
                    await settle_direct_provider_deposit(db, deposit, invoice_id=str(invoice.get("invoice_id")), paid_amount=Decimal(str(invoice.get("amount", "0"))), net_amount=net, paid_asset=str(invoice.get("asset", "")), provider_payload=invoice, provider="cryptopay")
            elif status == "expired": deposit.status = DepositStatus.EXPIRED
            elif status == "active": deposit.status = DepositStatus.PENDING
            await db.commit(); await db.refresh(deposit)
        except Exception:
            await db.rollback()
    return deposit_output(deposit)


@router.get("/services", response_model=list[ServiceOut])
async def list_services(category: str | None = None, db: AsyncSession = Depends(get_db)):
    stmt = select(PaymentService).where(PaymentService.enabled.is_(True)).order_by(PaymentService.category, PaymentService.title)
    if category:
        stmt = stmt.where(PaymentService.category == category)
    return list((await db.scalars(stmt)).all())

@router.get("/wallet/balance")
async def wallet_balance(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    accounts = (await db.scalars(select(LedgerAccount).where(LedgerAccount.owner_type == "user", LedgerAccount.owner_id == str(user.id), LedgerAccount.asset == "USDT", LedgerAccount.account_code.in_(["available", "reserved"])))).all()
    by_code = {a.account_code: await account_balance(db, a.id) for a in accounts}
    return {"asset": "USDT", "available": by_code.get("available", Decimal("0")), "reserved": by_code.get("reserved", Decimal("0"))}

@router.post("/payments/qr/quote", response_model=QRQuoteOut)
async def create_sbp_qr_quote(
    payload: QRQuoteIn,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=16, max_length=64),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    """Check a merchant QR; no customer funds are reserved or spent yet."""
    if not settings.lavepay_api_key:
        raise HTTPException(503, "LavePay is not configured")
    if not re.search(r"https?://qr\.nspk\.ru/[^\s]+", payload.qr, flags=re.IGNORECASE):
        raise HTTPException(422, "Paste a valid SBP QR link from qr.nspk.ru")
    canonical = json.dumps({"kind": "sbp_qr", "qr": payload.qr.strip()}, sort_keys=True, separators=(",", ":"))
    request_hash = hashlib.sha256(canonical.encode()).hexdigest()
    stable_key = "qr-" + hashlib.sha256(f"{user.id}:{idempotency_key}".encode()).hexdigest()[:60]
    existing = await db.scalar(select(PaymentOrder).where(PaymentOrder.idempotency_key == stable_key))
    if existing:
        if existing.user_id != user.id or existing.request_hash != request_hash:
            raise HTTPException(409, "Idempotency key reused with a different QR")
        data = existing.provider_payload or {}
        if existing.status != "quoted" or not existing.quote_expires_at or existing.quote_expires_at <= datetime.now(timezone.utc):
            raise HTTPException(409, "This QR quote has expired or has already been used; scan it again")
        return {"order_id": existing.id, "status": existing.status,
                "payee": data.get("payee", "Получатель"), "amount_rub": existing.amount,
                "debit": existing.reserved_amount, "currency": "USDT", "rate": data.get("rate"),
                "expires_at": existing.quote_expires_at}

    client = LavePayClient(settings.lavepay_api_key, base_url=settings.lavepay_base_url)
    try:
        quote = await client.check_qr(payload.qr.strip())
    except LavePayError as exc:
        code = exc.status_code if exc.status_code in {400, 401, 403, 404, 409, 422} else 502
        raise HTTPException(code, f"Не удалось проверить QR: {str(exc)[:200]}") from exc
    try:
        quote_id = str(quote["quote_id"])
        payee = str(quote["payee"])
        amount_rub = Decimal(str(quote["amount_rub"]))
        debit = Decimal(str(quote["debit"]))
        expires_raw = str(quote["expires_at"])
        expires_at = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
        if expires_at.tzinfo is None:
            raise ValueError("quote expiry must include timezone")
        rate = Decimal(str(quote["rate"])) if quote.get("rate") is not None else None
        if not quote_id.startswith("qrq_") or not payee or amount_rub < Decimal("1") or amount_rub > Decimal("400000") or debit <= 0 or expires_at <= datetime.now(timezone.utc):
            raise ValueError("invalid quote fields")
    except (KeyError, ValueError, ArithmeticError) as exc:
        raise HTTPException(502, "LavePay returned an invalid QR quote") from exc

    order = PaymentOrder(
        user_id=user.id, service_code="sbp_qr", account=payload.qr.strip(), amount=amount_rub,
        currency="RUB", status="quoted", idempotency_key=stable_key, request_hash=request_hash,
        provider_quote_id=quote_id, quote_expires_at=expires_at, reserved_amount=debit,
        provider_payload={"payee": payee, "amount_rub": str(amount_rub), "debit": str(debit), "rate": str(rate) if rate is not None else None, "quote": quote},
    )
    db.add(order)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        existing = await db.scalar(select(PaymentOrder).where(PaymentOrder.idempotency_key == stable_key))
        if existing and existing.request_hash == request_hash and existing.status == "quoted":
            data = existing.provider_payload or {}
            return {"order_id": existing.id, "status": existing.status, "payee": data.get("payee", "Получатель"),
                    "amount_rub": existing.amount, "debit": existing.reserved_amount, "currency": "USDT",
                    "rate": data.get("rate"), "expires_at": existing.quote_expires_at}
        raise HTTPException(409, "Could not save QR quote; scan it again")
    await db.refresh(order)
    return {"order_id": order.id, "status": order.status, "payee": payee,
            "amount_rub": amount_rub, "debit": debit, "currency": "USDT", "rate": rate,
            "expires_at": expires_at}


@router.post("/payments/qr/{order_id}/confirm", response_model=OrderOut)
async def confirm_sbp_qr_payment(order_id: UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Explicit second step: reserve the exact quoted USDT debit, then pay QR."""
    order = await db.scalar(select(PaymentOrder).where(PaymentOrder.id == order_id, PaymentOrder.user_id == user.id).with_for_update())
    if order is None or order.service_code != "sbp_qr":
        raise HTTPException(404, "QR payment quote not found")
    if order.status != "quoted":
        return order
    if not order.quote_expires_at or order.quote_expires_at <= datetime.now(timezone.utc):
        order.status = "failed"
        order.failure_reason = "QR quote expired; scan again"
        await db.commit()
        raise HTTPException(409, "Цена QR истекла. Отсканируйте код заново.")
    try:
        await reserve_order_funds(db, user_id=user.id, order=order, amount=Decimal(order.reserved_amount))
    except ValueError as exc:
        await db.rollback()
        if str(exc) == "insufficient_balance":
            raise HTTPException(409, "Недостаточно USDT на балансе") from exc
        raise
    order.status = "submitting"
    await db.commit()
    client = LavePayClient(settings.lavepay_api_key, base_url=settings.lavepay_base_url)
    try:
        result = await client.pay_qr(order.provider_quote_id, idempotency_key=order.idempotency_key)
    except LavePayError as exc:
        order = await db.scalar(select(PaymentOrder).where(PaymentOrder.id == order_id).with_for_update())
        if exc.status_code is not None and exc.status_code < 500:
            await release_order_funds(db, order)
            order.failure_reason = str(exc)[:512]
        else:
            order.status = "review"
            order.failure_reason = "QR payment outcome is ambiguous; reservation retained for status check"
        order.provider_payload = {**(order.provider_payload or {}), "provider_error": str(exc)[:300], "provider_error_payload": exc.payload}
        await db.commit()
        await db.refresh(order)
        return order
    except Exception:
        order = await db.scalar(select(PaymentOrder).where(PaymentOrder.id == order_id).with_for_update())
        order.status = "review"
        order.failure_reason = "QR payment outcome unknown; reservation retained"
        await db.commit()
        await db.refresh(order)
        return order

    order = await db.scalar(select(PaymentOrder).where(PaymentOrder.id == order_id).with_for_update())
    if order.status in {"completed", "failed"}:
        await db.refresh(order)
        return order
    order.provider_order_id = str(result.get("id", "")) or order.provider_order_id
    order.provider_payload = {**(order.provider_payload or {}), "payment": result}
    status = result.get("status")
    if status == "completed":
        order.actual_debit = Decimal(str(result.get("debit", order.reserved_amount)))
        await capture_order_funds(db, order)
        order.completed_at = datetime.now(timezone.utc)
    elif status == "failed":
        await release_order_funds(db, order)
        order.failure_reason = str(result.get("error") or "Банк отклонил оплату")[:512]
    elif status in {"pending", "processing"}:
        order.status = "processing"
    else:
        order.status = "review"
        order.failure_reason = "Unknown QR payment status"
    await db.commit()
    await db.refresh(order)
    return order


@router.post("/payments/orders", response_model=OrderOut)
async def create_payment_order(payload: OrderIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    canonical = json.dumps({"service_code": payload.service_code, "account": payload.account, "amount": str(payload.amount), "max_debit": str(payload.max_debit), "details": payload.details}, sort_keys=True, separators=(",", ":"))
    request_hash = hashlib.sha256(canonical.encode()).hexdigest()
    existing = await db.scalar(select(PaymentOrder).where(PaymentOrder.idempotency_key == payload.idempotency_key))
    if existing:
        if existing.user_id != user.id or existing.request_hash != request_hash:
            raise HTTPException(409, "Idempotency key reused with different request")
        return existing
    service = await db.scalar(select(PaymentService).where(PaymentService.code == payload.service_code, PaymentService.enabled.is_(True)))
    if service is None:
        raise HTTPException(404, "Service not found")
    if payload.amount < service.min_amount or payload.amount > service.max_amount:
        raise HTTPException(422, "Amount is outside service limits")
    if service.provider != "lavepay" or not settings.lavepay_api_key:
        raise HTTPException(503, "Service provider is not configured")
    kind = (service.provider_config or {}).get("kind")
    if kind not in {"steam", "mobile", "telegram"}:
        raise HTTPException(503, "Unsupported LavePay service configuration")
    if kind in {"mobile", "telegram"} and payload.amount != payload.amount.to_integral_value():
        raise HTTPException(422, "Mobile RUB amount and Telegram quantity must be integers")
    order = PaymentOrder(user_id=user.id, service_code=service.code, account=payload.account, amount=payload.amount, currency="USDT", status="created", idempotency_key=payload.idempotency_key, reserved_amount=payload.max_debit, request_hash=request_hash)
    db.add(order)
    await db.flush()
    try:
        await reserve_order_funds(db, user_id=user.id, order=order, amount=payload.max_debit)
    except ValueError as exc:
        await db.rollback()
        if str(exc) == "insufficient_balance":
            raise HTTPException(409, "Insufficient balance") from exc
        raise
    order.status = "submitting"
    await db.commit()
    await db.refresh(order)

    supplied = payload.details or {}
    if kind == "steam":
        details = {"account": payload.account, "amount": format(payload.amount, ".2f"), "steam_currency": str(supplied.get("steam_currency", "USD"))}
    elif kind == "mobile":
        if payload.amount != payload.amount.to_integral_value():
            raise HTTPException(422, "Mobile top-up amount must be whole RUB")
        details = {"phone": payload.account, "amount_rub": int(payload.amount), "operator": str(supplied.get("operator", "other"))}
    else:
        details = {"recipient": payload.account, "quantity": int(payload.amount), "service": str((service.provider_config or {}).get("telegram_service", "stars"))}
        if payload.amount != payload.amount.to_integral_value():
            raise HTTPException(422, "Telegram quantity must be an integer")
    client = LavePayClient(settings.lavepay_api_key, base_url=settings.lavepay_base_url)
    try:
        result = await client.create_service_order(kind, details, idempotency_key=payload.idempotency_key, max_debit=format(payload.max_debit, ".8f").rstrip("0").rstrip("."))
    except LavePayError as exc:
        # 4xx/5xx provider errors mean no merchant debit per LavePay contract.
        order = await db.scalar(select(PaymentOrder).where(PaymentOrder.id == order.id).with_for_update())
        if exc.status_code is not None:
            await release_order_funds(db, order)
            order.failure_reason = str(exc)[:512]
        else:
            order.status = "review"  # network outcome is ambiguous: keep reserve and reconcile with the same idempotency key
            order.failure_reason = "Provider result is ambiguous; reservation retained"
        order.provider_payload = exc.payload
        await db.commit()
        if order.status == "failed":
            raise HTTPException(422, str(exc)) from exc
        return order
    except Exception as exc:
        order = await db.scalar(select(PaymentOrder).where(PaymentOrder.id == order.id).with_for_update())
        order.status = "review"
        order.failure_reason = "Provider request outcome unknown; reservation retained"
        await db.commit()
        return order

    order = await db.scalar(select(PaymentOrder).where(PaymentOrder.id == order.id).with_for_update())
    if order.status in {"completed", "failed"}:
        await db.refresh(order)
        return order
    order.provider_order_id = str(result.get("id", "")) or None
    order.provider_payload = result
    order.actual_debit = Decimal(str(result.get("debit", payload.max_debit)))
    status = result.get("status")
    if status == "completed":
        await capture_order_funds(db, order)
        order.completed_at = datetime.now(timezone.utc)
    elif status == "failed":
        await release_order_funds(db, order)
        order.failure_reason = str(result.get("error") or "Provider rejected order")[:512]
    elif status in {"pending", "processing"}:
        order.status = "processing"
    else:
        order.status = "review"
        order.failure_reason = "Unknown provider order status"
    await db.commit()
    await db.refresh(order)
    return order

@router.get("/payments/orders/{order_id}", response_model=OrderOut)
async def get_payment_order(order_id: UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    order = await db.scalar(select(PaymentOrder).where(PaymentOrder.id == order_id, PaymentOrder.user_id == user.id))
    if order is None:
        raise HTTPException(404, "Order not found")
    if order.status in {"submitting", "processing", "review"} and settings.lavepay_api_key:
        client = LavePayClient(settings.lavepay_api_key, base_url=settings.lavepay_base_url)
        try:
            if order.service_code == "sbp_qr":
                lookup_id = order.provider_order_id or order.idempotency_key
                result = await client.get_qr_payment(lookup_id)
                order.provider_payload = {**(order.provider_payload or {}), "payment": result}
                order.provider_order_id = str(result.get("id", order.provider_order_id or "")) or order.provider_order_id
                status = result.get("status")
                if status == "completed":
                    order.actual_debit = Decimal(str(result.get("debit", order.reserved_amount)))
                    await capture_order_funds(db, order)
                    order.completed_at = order.completed_at or datetime.now(timezone.utc)
                    if result.get("returned") is not None:
                        await reverse_order_funds(db, order, Decimal(str(result["returned"])), event_id=f"poll-{order.provider_order_id}")
                elif status == "failed":
                    await release_order_funds(db, order)
                    order.failure_reason = str(result.get("error") or "Банк отклонил оплату")[:512]
                elif status in {"pending", "processing"}:
                    order.status = "processing"
            else:
                service = await db.scalar(select(PaymentService).where(PaymentService.code == order.service_code))
                kind = (service.provider_config or {}).get("kind") if service else None
                if kind in {"steam", "mobile", "telegram"}:
                    lookup_id = order.provider_order_id or order.idempotency_key
                    result = await client.get_service_order(kind, lookup_id)
                    order.provider_payload = result
                    order.provider_order_id = str(result.get("id", order.provider_order_id or "")) or order.provider_order_id
                    status = result.get("status")
                    if status == "completed":
                        order.actual_debit = Decimal(str(result.get("debit", order.reserved_amount)))
                        await capture_order_funds(db, order)
                        order.completed_at = datetime.now(timezone.utc)
                    elif status == "failed":
                        await release_order_funds(db, order)
                        order.failure_reason = str(result.get("error") or "Provider failed")[:512]
                    elif status in {"pending", "processing"}:
                        order.status = "processing"
            await db.commit()
            await db.refresh(order)
        except LavePayError:
            # Do not release funds on a failed status lookup; outcome remains unknown.
            pass
    return order

@router.get("/payments/orders", response_model=list[OrderOut])
async def list_payment_orders(limit: int = Query(50, ge=1, le=100), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return list((await db.scalars(select(PaymentOrder).where(PaymentOrder.user_id == user.id).order_by(PaymentOrder.updated_at.desc()).limit(limit))).all())

@router.get("/wallet/transactions")
async def wallet_transactions(limit: int = Query(50, ge=1, le=100), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    account = await db.scalar(select(LedgerAccount).where(LedgerAccount.owner_type == "user", LedgerAccount.owner_id == str(user.id), LedgerAccount.asset == "USDT", LedgerAccount.account_code == "available"))
    if account is None:
        return []
    stmt = select(LedgerTransaction, LedgerEntry).join(LedgerEntry, LedgerEntry.transaction_id == LedgerTransaction.id).where(LedgerEntry.account_id == account.id).order_by(LedgerTransaction.created_at.desc()).limit(limit)
    rows = (await db.execute(stmt)).all()
    return [{"reference": tx.reference, "type": tx.transaction_type, "direction": entry.direction, "amount": entry.amount, "asset": entry.asset, "description": tx.description, "created_at": tx.created_at} for tx, entry in rows]

@router.post("/webhooks/xrocket")
async def xrocket_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    raw = await request.body()
    if not verify_xrocket_signature(raw, signature=request.headers.get("signature", ""), version=request.headers.get("signature-version", ""), timestamp_ms=request.headers.get("signature-timestamp", ""), secret=settings.xrocket_webhook_secret):
        raise HTTPException(401, "Invalid xRocket webhook signature")
    try:
        event = json.loads(raw)
        data = event.get("data") or {}
        invoice = data.get("invoice") or {}
    except Exception as exc:
        raise HTTPException(400, "Invalid xRocket webhook payload") from exc
    event_id = str(event.get("id") or "")
    if not event_id or event.get("type") != "invoice":
        raise HTTPException(400, "Invalid xRocket event")
    inserted = await db.execute(pg_insert(ProviderEvent).values(provider="xrocket", event_id=event_id, event_type=str(data.get("event") or "invoice"), payload=event, processed=False).on_conflict_do_nothing(index_elements=["provider", "event_id"]).returning(ProviderEvent.id))
    event_row_id = inserted.scalar_one_or_none()
    if event_row_id is None:
        return {"ok": True, "duplicate": True}
    client_id = invoice.get("clientInvoiceId")
    deposit = await db.scalar(select(Deposit).where(Deposit.provider == "xrocket", Deposit.external_order_id == client_id).with_for_update()) if client_id else None
    if deposit:
        if data.get("event") == "payment_status_changed":
            payment = data.get("payment") or {}
            if payment.get("status") == "paid" and payment.get("finalizedAt"):
                await settle_direct_provider_deposit(db, deposit, invoice_id=str(invoice.get("id") or ""), paid_amount=Decimal(str(payment.get("payAmount", "0"))), net_amount=Decimal(str(payment.get("receiveAmount", "0"))), paid_asset=str(payment.get("receiveCurrency") or payment.get("payCurrency", "")), provider_payload=event, provider="xrocket")
        elif data.get("event") == "invoice_status_changed":
            status = invoice.get("status")
            if status == "cancelled" and deposit.status != DepositStatus.PAID:
                deposit.status = DepositStatus.FAILED
            elif status == "expired" and deposit.status != DepositStatus.PAID:
                deposit.status = DepositStatus.EXPIRED
    ev = await db.scalar(select(ProviderEvent).where(ProviderEvent.id == event_row_id).with_for_update())
    if ev: ev.processed = True
    await db.commit()
    return {"ok": True}


@router.post("/webhooks/cryptopay")
async def cryptopay_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    raw = await request.body()
    if not verify_cryptopay_signature(raw, signature=request.headers.get("crypto-pay-api-signature", ""), api_token=settings.cryptopay_api_token):
        raise HTTPException(401, "Invalid Crypto Pay webhook signature")
    try:
        event = json.loads(raw)
        invoice = event.get("payload") or {}
    except Exception as exc:
        raise HTTPException(400, "Invalid Crypto Pay webhook payload") from exc
    if event.get("update_type") != "invoice_paid" or not invoice.get("invoice_id"):
        return {"ok": True, "ignored": True}
    event_id = f"{invoice.get('invoice_id')}:{event.get('update_type')}:{invoice.get('paid_at', '')}"
    inserted = await db.execute(pg_insert(ProviderEvent).values(provider="cryptopay", event_id=event_id, event_type="invoice_paid", payload=event, processed=False).on_conflict_do_nothing(index_elements=["provider", "event_id"]).returning(ProviderEvent.id))
    event_row_id = inserted.scalar_one_or_none()
    if event_row_id is None:
        return {"ok": True, "duplicate": True}
    payload_text = invoice.get("payload") or ""
    try:
        payload_data = json.loads(payload_text) if isinstance(payload_text, str) else payload_text
    except ValueError:
        payload_data = {}
    external_id = payload_data.get("external_order_id") if isinstance(payload_data, dict) else None
    deposit = await db.scalar(select(Deposit).where(Deposit.provider == "cryptopay", Deposit.external_order_id == external_id).with_for_update()) if external_id else None
    if deposit and invoice.get("status") == "paid":
        fee_amount = Decimal(str(invoice.get("fee_amount", "0")))
        if fee_amount > 0 and str(invoice.get("fee_asset", "")).upper() != "USDT":
            deposit.status = DepositStatus.REVIEW
            deposit.provider_payload = {"reason": "cryptopay_fee_asset_mismatch", "event": event}
        else:
            await settle_direct_provider_deposit(db, deposit, invoice_id=str(invoice.get("invoice_id")), paid_amount=Decimal(str(invoice.get("amount", "0"))), net_amount=Decimal(str(invoice.get("amount", "0"))) - fee_amount, paid_asset=str(invoice.get("asset") or ""), provider_payload=event, provider="cryptopay")
    ev = await db.scalar(select(ProviderEvent).where(ProviderEvent.id == event_row_id).with_for_update())
    if ev: ev.processed = True
    await db.commit()
    return {"ok": True}


@router.post("/webhooks/lavepay")
async def lavepay_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    raw = await request.body()
    ts = request.headers.get("x-lavepay-timestamp", "")
    sig = request.headers.get("x-lavepay-signature", "")
    if not ts.isdigit() or abs(time.time() - int(ts)) > 300:
        raise HTTPException(400, "Stale webhook")
    if not verify_lavepay_signature(raw, signature=sig, timestamp=ts, secret=settings.lavepay_webhook_secret):
        raise HTTPException(401, "Invalid webhook signature")
    try:
        event = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(400, "Invalid JSON") from exc
    if not isinstance(event, dict) or not isinstance(event.get("data", {}), dict):
        raise HTTPException(400, "Invalid webhook payload")
    event_id = str(event.get("id", ""))
    event_type = str(event.get("type", ""))
    data = event.get("data") or {}
    if not event_id:
        raise HTTPException(400, "Missing event id")
    inserted = await db.execute(
        pg_insert(ProviderEvent).values(
            provider="lavepay", event_id=event_id, event_type=event_type, payload=event, processed=False
        ).on_conflict_do_nothing(index_elements=["provider", "event_id"]).returning(ProviderEvent.id)
    )
    event_row_id = inserted.scalar_one_or_none()
    if event_row_id is None:
        return {"ok": True, "duplicate": True}

    invoice_order_id = data.get("order_id")
    deposit = await db.scalar(select(Deposit).where(Deposit.provider == "lavepay", Deposit.external_order_id == invoice_order_id).with_for_update()) if invoice_order_id else None
    if deposit:
        if event_type == "invoice.paid":
            await settle_lavepay_invoice(db, deposit, data)
        elif event_type == "invoice.expired" and deposit.status not in {DepositStatus.PAID, DepositStatus.FAILED}:
            deposit.status = DepositStatus.EXPIRED
            deposit.provider_payload = data
        elif event_type == "invoice.cancelled" and deposit.status not in {DepositStatus.PAID, DepositStatus.EXPIRED}:
            deposit.status = DepositStatus.FAILED
            deposit.provider_payload = data
        elif event_type == "invoice.refunded" and deposit.status == DepositStatus.PAID:
            # A provider-side refund cannot safely debit a user's spendable balance
            # automatically; flag it for operator reconciliation.
            deposit.status = DepositStatus.REVIEW
            deposit.provider_payload = {"reason": "provider_invoice_refunded_after_credit", "invoice": data}

    order_key = data.get("idempotency_key")
    order = await db.scalar(select(PaymentOrder).where(PaymentOrder.idempotency_key == order_key).with_for_update()) if order_key else None
    if order and order.service_code == "sbp_qr" and event_type in {"qr_payment.completed", "qr_payment.failed", "qr_payment.reversed"}:
        order.provider_order_id = str(data.get("id", order.provider_order_id or "")) or order.provider_order_id
        order.provider_payload = {**(order.provider_payload or {}), "payment": data}
        if event_type == "qr_payment.completed" or data.get("status") == "completed":
            if order.status not in {"completed", "failed"}:
                order.actual_debit = Decimal(str(data.get("debit", order.actual_debit or order.reserved_amount)))
                await capture_order_funds(db, order)
                order.completed_at = order.completed_at or datetime.now(timezone.utc)
            if data.get("returned") is not None and order.status == "completed":
                await reverse_order_funds(db, order, Decimal(str(data["returned"])), event_id=event_id)
        elif event_type == "qr_payment.failed" or data.get("status") == "failed":
            await release_order_funds(db, order)
            order.failure_reason = str(data.get("error") or "Банк отклонил оплату")[:512]
        elif event_type == "qr_payment.reversed" and data.get("returned") is not None:
            await reverse_order_funds(db, order, Decimal(str(data["returned"])), event_id=event_id)
    elif order and event_type in {"steam_order.completed", "mobile_order.completed", "telegram_order.completed", "steam_order.failed", "mobile_order.failed", "telegram_order.failed"}:
        status = data.get("status")
        if event_type.endswith(".completed") or status == "completed":
            order.actual_debit = Decimal(str(data.get("debit", order.actual_debit or order.reserved_amount)))
            await capture_order_funds(db, order)
            order.completed_at = datetime.now(timezone.utc)
        elif event_type.endswith(".failed") or status == "failed":
            await release_order_funds(db, order)
            order.failure_reason = str(data.get("error") or "Provider failed")[:512]
        order.provider_order_id = str(data.get("id", order.provider_order_id or "")) or order.provider_order_id
        order.provider_payload = data
    ev = await db.scalar(select(ProviderEvent).where(ProviderEvent.id == event_row_id).with_for_update())
    if ev:
        ev.processed = True
    await db.commit()
    return {"ok": True}


def require_admin_token(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> None:
    configured = settings.admin_api_token
    if not configured:
        raise HTTPException(503, "Admin API is not configured")
    if len(configured) < 32:
        raise HTTPException(503, "ADMIN_API_TOKEN must contain at least 32 characters")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, configured):
        raise HTTPException(401, "Invalid admin token")


@router.get("/admin/operations/attention")
async def admin_operations_attention(
    older_than_minutes: int = Query(5, ge=1, le=10080),
    limit: int = Query(50, ge=1, le=200),
    _: None = Depends(require_admin_token),
    db: AsyncSession = Depends(get_db),
):
    """Read-only queue of unresolved or stale payment operations for admins."""
    cutoff = datetime.now(timezone.utc).timestamp() - older_than_minutes * 60
    cutoff_dt = datetime.fromtimestamp(cutoff, tz=timezone.utc)

    orders = (await db.scalars(
        select(PaymentOrder).where(
            PaymentOrder.status.in_(["submitting", "processing", "review"]),
            PaymentOrder.updated_at <= cutoff_dt,
        ).order_by(PaymentOrder.updated_at.asc()).limit(limit)
    )).all()
    deposits = (await db.scalars(
        select(Deposit).where(
            Deposit.status.in_([DepositStatus.CREATED, DepositStatus.PENDING, DepositStatus.REVIEW]),
            Deposit.created_at <= cutoff_dt,
        ).order_by(Deposit.created_at.asc()).limit(limit)
    )).all()
    events = (await db.scalars(
        select(ProviderEvent).where(
            ProviderEvent.processed.is_(False), ProviderEvent.received_at <= cutoff_dt,
        ).order_by(ProviderEvent.received_at.asc()).limit(limit)
    )).all()

    return {
        "cutoff": cutoff_dt,
        "older_than_minutes": older_than_minutes,
        "orders": [{
            "id": str(row.id), "user_id": str(row.user_id), "service_code": row.service_code,
            "status": row.status, "reserved_amount": row.reserved_amount,
            "actual_debit": row.actual_debit, "failure_reason": row.failure_reason,
            "updated_at": row.updated_at,
        } for row in orders],
        "deposits": [{
            "id": str(row.id), "user_id": str(row.user_id), "provider": row.provider,
            "status": row.status.value, "receive_amount": row.receive_amount,
            "pay_amount": row.pay_amount, "created_at": row.created_at,
        } for row in deposits],
        "unprocessed_webhooks": [{
            "id": str(row.id), "provider": row.provider, "event_id": row.event_id,
            "event_type": row.event_type, "received_at": row.received_at,
        } for row in events],
        "counts": {"orders": len(orders), "deposits": len(deposits), "unprocessed_webhooks": len(events)},
    }


@router.get("/admin/reconciliation/lavepay")
async def lavepay_reconciliation(
    history_limit: int = Query(20, ge=1, le=200),
    history_before: int | None = Query(None, ge=1),
    _: None = Depends(require_admin_token),
    db: AsyncSession = Depends(get_db),
):
    """Read-only snapshot. Never changes customer balances or provider funds."""
    if not settings.lavepay_api_key:
        raise HTTPException(503, "LavePay API key is not configured")

    client = LavePayClient(settings.lavepay_api_key, base_url=settings.lavepay_base_url)
    try:
        merchant, history = await asyncio.gather(
            client.get_me(), client.get_history(limit=history_limit, before=history_before)
        )
    except LavePayError as exc:
        raise HTTPException(502, f"LavePay reconciliation request failed: {str(exc)[:200]}") from exc

    # Customer balances are liabilities: credits minus debits in available + reserved.
    local_rows = (await db.execute(
        select(
            LedgerAccount.account_code,
            func.coalesce(func.sum(case((LedgerEntry.direction == "credit", LedgerEntry.amount), else_=-LedgerEntry.amount)), 0),
        )
        .join(LedgerEntry, LedgerEntry.account_id == LedgerAccount.id)
        .where(
            LedgerAccount.owner_type == "user",
            LedgerAccount.asset == "USDT",
            LedgerAccount.account_code.in_(["available", "reserved"]),
            LedgerEntry.asset == "USDT",
        )
        .group_by(LedgerAccount.account_code)
    )).all()
    local = {code: Decimal(str(amount or 0)) for code, amount in local_rows}
    available = local.get("available", Decimal("0"))
    reserved = local.get("reserved", Decimal("0"))
    liabilities = available + reserved

    balances = merchant.get("balances") or {}
    provider_usdt_raw = balances.get("USD", merchant.get("balance"))
    provider_usdt = Decimal(str(provider_usdt_raw)) if provider_usdt_raw is not None else None
    difference = provider_usdt - liabilities if provider_usdt is not None else None

    paid_deposits = await db.scalar(select(func.count()).select_from(Deposit).where(Deposit.status == DepositStatus.PAID)) or 0
    deposit_credit_transactions = await db.scalar(select(func.count()).select_from(LedgerTransaction).where(LedgerTransaction.transaction_type == "deposit_credit", LedgerTransaction.reference.like("deposit:%"))) or 0
    ledger_complete = paid_deposits == deposit_credit_transactions
    deposit_flow_implemented = True
    return {
        "provider": "lavepay",
        "merchant": {
            "id": merchant.get("id"),
            "name": merchant.get("name"),
            "status": merchant.get("status"),
            "payouts_enabled": merchant.get("payouts_enabled"),
            "balances": balances,
        },
        "local_ledger": {
            "asset": "USDT",
            "customer_available": str(available),
            "customer_reserved": str(reserved),
            "customer_liabilities_total": str(liabilities),
            "paid_deposits": paid_deposits,
            "deposit_credit_transactions": deposit_credit_transactions,
            "deposit_ledger_counts_match": ledger_complete,
        },
        "comparison": {
            "provider_usdt_balance": str(provider_usdt) if provider_usdt is not None else None,
            "difference_provider_minus_liabilities": str(difference) if difference is not None else None,
            "status": "provisional" if not deposit_flow_implemented or not ledger_complete or provider_usdt is None else ("balanced" if difference == 0 else "attention"),
            "automatic_adjustments": False,
            "deposit_flow_implemented": deposit_flow_implemented,
            "note": "Read-only comparison. Invoice deposits are credited only after a signed paid event or a successful status poll and exact settlement validation. External merchant balance changes can still cause a discrepancy.",
        },
        "provider_history": {
            "items": history.get("items", []),
            "next_cursor": history.get("next_cursor"),
        },
    }


# ---- Admin control plane -------------------------------------------------
class AdminServiceCreate(BaseModel):
    code: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    title: str = Field(min_length=2, max_length=128)
    category: str = Field(min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = False
    min_amount: Decimal = Field(gt=0, max_digits=20, decimal_places=2)
    max_amount: Decimal = Field(gt=0, max_digits=20, decimal_places=2)
    provider: str | None = Field(default="lavepay", max_length=64)
    provider_config: dict = Field(default_factory=dict)

class AdminServiceUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=128)
    category: str | None = Field(default=None, min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    min_amount: Decimal | None = Field(default=None, gt=0, max_digits=20, decimal_places=2)
    max_amount: Decimal | None = Field(default=None, gt=0, max_digits=20, decimal_places=2)
    provider: str | None = Field(default=None, max_length=64)
    provider_config: dict | None = None

class AdminUserStatusIn(BaseModel):
    status: str = Field(pattern=r"^(active|restricted|closed)$")


def _admin_service_out(item: PaymentService) -> dict:
    return {
        "id": str(item.id), "code": item.code, "title": item.title,
        "category": item.category, "description": item.description,
        "enabled": item.enabled, "min_amount": str(item.min_amount),
        "max_amount": str(item.max_amount), "provider": item.provider,
        "provider_config": {k: v for k, v in (item.provider_config or {}).items() if k in {"kind", "telegram_service", "steam_currency"}},
        "created_at": item.created_at.isoformat() if item.created_at else None,
    }

async def _audit(db: AsyncSession, *, action: str, entity_type: str, entity_id: str, details: dict | None = None) -> None:
    db.add(AdminAuditLog(actor="admin-token", action=action, entity_type=entity_type,
                         entity_id=str(entity_id), details=details or {}))

@router.get("/admin/overview")
async def admin_overview(_: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    users_total = await db.scalar(select(func.count()).select_from(User)) or 0
    users_active = await db.scalar(select(func.count()).select_from(User).where(User.status == UserStatus.ACTIVE)) or 0
    deposits_total = await db.scalar(select(func.count()).select_from(Deposit)) or 0
    deposits_review = await db.scalar(select(func.count()).select_from(Deposit).where(Deposit.status == DepositStatus.REVIEW)) or 0
    deposits_pending = await db.scalar(select(func.count()).select_from(Deposit).where(Deposit.status.in_([DepositStatus.CREATED, DepositStatus.PENDING]))) or 0
    orders_total = await db.scalar(select(func.count()).select_from(PaymentOrder)) or 0
    orders_review = await db.scalar(select(func.count()).select_from(PaymentOrder).where(PaymentOrder.status == "review")) or 0
    services_enabled = await db.scalar(select(func.count()).select_from(PaymentService).where(PaymentService.enabled.is_(True))) or 0
    return {"users_total": users_total, "users_active": users_active,
            "deposits_total": deposits_total, "deposits_review": deposits_review,
            "deposits_pending": deposits_pending, "orders_total": orders_total,
            "orders_review": orders_review, "services_enabled": services_enabled}

@router.get("/admin/monitoring")
async def admin_monitoring(
    limit: int = Query(50, ge=1, le=200),
    _: None = Depends(require_admin_token),
    db: AsyncSession = Depends(get_db),
):
    """Read-only operational monitor for worker, deposits and webhook backlog."""
    now = datetime.now(timezone.utc)
    worker = await db.get(WorkerHeartbeat, "deposit-reconciler")
    heartbeat_at = worker.last_heartbeat_at if worker else None
    heartbeat_age = (now - heartbeat_at).total_seconds() if heartbeat_at else None
    alive = heartbeat_age is not None and heartbeat_age <= max(90, settings.deposit_reconcile_interval_seconds * 3)

    status_rows = (await db.execute(
        select(Deposit.provider, Deposit.status, func.count())
        .group_by(Deposit.provider, Deposit.status)
        .order_by(Deposit.provider, Deposit.status)
    )).all()
    provider_status: dict[str, dict[str, int]] = {}
    for provider, status, count in status_rows:
        status_value = status.value if hasattr(status, "value") else str(status)
        provider_status.setdefault(provider, {})[status_value] = int(count)

    stale_cutoff = now - timedelta(minutes=10)
    stale_deposits = (await db.scalars(
        select(Deposit).where(
            Deposit.status.in_([DepositStatus.CREATED, DepositStatus.PENDING]),
            Deposit.created_at <= stale_cutoff,
        ).order_by(Deposit.created_at.asc()).limit(limit)
    )).all()
    review_deposits = (await db.scalars(
        select(Deposit).where(Deposit.status == DepositStatus.REVIEW)
        .order_by(Deposit.created_at.desc()).limit(limit)
    )).all()
    unprocessed = (await db.scalars(
        select(ProviderEvent).where(ProviderEvent.processed.is_(False))
        .order_by(ProviderEvent.received_at.asc()).limit(limit)
    )).all()
    stale_orders_count = await db.scalar(select(func.count()).select_from(PaymentOrder).where(
        PaymentOrder.status.in_(["submitting", "processing", "review"]),
        PaymentOrder.updated_at <= stale_cutoff,
    )) or 0

    def deposit_item(row):
        payload = row.provider_payload if isinstance(row.provider_payload, dict) else {}
        return {
            "id": str(row.id), "provider": row.provider, "status": row.status.value,
            "receive_amount": str(row.receive_amount), "pay_amount": str(row.pay_amount),
            "reason": payload.get("reason") or payload.get("reconciliation"),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "next_reconcile_at": row.next_reconcile_at.isoformat() if row.next_reconcile_at else None,
        }

    return {
        "generated_at": now.isoformat(),
        "worker": {
            "name": "deposit-reconciler",
            "status": ("offline" if not alive else ("degraded" if worker.status == "degraded" else "online")),
            "last_heartbeat_at": heartbeat_at.isoformat() if heartbeat_at else None,
            "last_success_at": worker.last_success_at.isoformat() if worker and worker.last_success_at else None,
            "last_error": worker.last_error if worker else None,
            "last_processed_count": worker.last_processed_count if worker else 0,
            "last_error_count": worker.last_error_count if worker else 0,
            "age_seconds": round(heartbeat_age, 1) if heartbeat_age is not None else None,
        },
        "providers": provider_status,
        "telegram_alerts": {
            "configured": bool(settings.telegram_bot_token and settings.admin_telegram_chat_ids.strip()),
            "chat_count": len([x for x in settings.admin_telegram_chat_ids.split(",") if x.strip()]),
            "monitor_interval_seconds": settings.ops_monitor_interval_seconds,
            "repeat_seconds": settings.ops_alert_repeat_seconds,
        },
        "stale_deposits": [deposit_item(row) for row in stale_deposits],
        "review_deposits": [deposit_item(row) for row in review_deposits],
        "unprocessed_webhooks": [{
            "id": str(row.id), "provider": row.provider, "event_type": row.event_type,
            "received_at": row.received_at.isoformat() if row.received_at else None,
        } for row in unprocessed],
        "counts": {"stale_deposits": len(stale_deposits), "review_deposits": len(review_deposits),
                   "unprocessed_webhooks": len(unprocessed), "stale_orders": int(stale_orders_count)},
    }

@router.get("/admin/users")
async def admin_users(q: str | None = Query(None, max_length=128), status: str | None = Query(None),
                      limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                      _: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    stmt = select(User).order_by(User.created_at.desc()).limit(limit).offset(offset)
    if status:
        if status not in {x.value for x in UserStatus}:
            raise HTTPException(422, "Invalid user status")
        stmt = stmt.where(User.status == UserStatus(status))
    if q:
        term = q.strip()
        if term:
            conditions = [User.username.ilike(f"%{term}%"), User.first_name.ilike(f"%{term}%")]
            if term.isdigit():
                conditions.append(User.telegram_id == int(term))
            from sqlalchemy import or_
            stmt = stmt.where(or_(*conditions))
    rows = (await db.scalars(stmt)).all()
    user_ids = [str(u.id) for u in rows]
    balances = {}
    if user_ids:
        balance_rows = (await db.execute(
            select(LedgerAccount.owner_id, LedgerAccount.account_code,
                   func.coalesce(func.sum(case((LedgerEntry.direction == "credit", LedgerEntry.amount), else_=-LedgerEntry.amount)), 0))
            .join(LedgerEntry, LedgerEntry.account_id == LedgerAccount.id)
            .where(LedgerAccount.owner_type == "user", LedgerAccount.owner_id.in_(user_ids),
                   LedgerAccount.asset == "USDT", LedgerAccount.account_code.in_(["available", "reserved"]),
                   LedgerEntry.asset == "USDT")
            .group_by(LedgerAccount.owner_id, LedgerAccount.account_code)
        )).all()
        for owner_id, code, amount in balance_rows:
            balances.setdefault(owner_id, {})[code] = str(Decimal(str(amount or 0)))
    return [{"id": str(u.id), "telegram_id": u.telegram_id, "username": u.username,
             "first_name": u.first_name, "status": u.status.value,
             "available": balances.get(str(u.id), {}).get("available", "0"),
             "reserved": balances.get(str(u.id), {}).get("reserved", "0"),
             "created_at": u.created_at.isoformat() if u.created_at else None}
            for u in rows]

@router.patch("/admin/users/{user_id}/status")
async def admin_update_user_status(user_id: UUID, payload: AdminUserStatusIn,
                                   _: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    user = await db.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise HTTPException(404, "User not found")
    old = user.status.value
    new = UserStatus(payload.status)
    if old != new.value:
        user.status = new
        await _audit(db, action="user_status_changed", entity_type="user", entity_id=user.id,
                     details={"from": old, "to": new.value, "telegram_id": user.telegram_id})
        await db.commit()
    return {"id": str(user.id), "status": user.status.value}

@router.get("/admin/deposits")
async def admin_deposits(status: str | None = Query(None), limit: int = Query(50, ge=1, le=100),
                         offset: int = Query(0, ge=0), _: None = Depends(require_admin_token),
                         db: AsyncSession = Depends(get_db)):
    stmt = select(Deposit, User).join(User, User.id == Deposit.user_id).order_by(Deposit.created_at.desc()).limit(limit).offset(offset)
    if status:
        try: parsed = DepositStatus(status)
        except ValueError as exc: raise HTTPException(422, "Invalid deposit status") from exc
        stmt = stmt.where(Deposit.status == parsed)
    rows = (await db.execute(stmt)).all()
    return [{"id": str(d.id), "telegram_id": u.telegram_id, "username": u.username,
             "status": d.status.value, "provider": d.provider, "asset": d.asset,
             "receive_amount": str(d.receive_amount), "pay_amount": str(d.pay_amount),
             "actual_net": str(d.actual_net) if d.actual_net is not None else None,
             "payment_url": d.payment_url, "external_order_id": d.external_order_id,
             "provider_invoice_id": d.provider_invoice_id,
             "reason": (d.provider_payload or {}).get("reason") if isinstance(d.provider_payload, dict) else None,
             "created_at": d.created_at.isoformat() if d.created_at else None,
             "paid_at": d.paid_at.isoformat() if d.paid_at else None} for d, u in rows]

@router.get("/admin/orders")
async def admin_orders(status: str | None = Query(None, max_length=32), limit: int = Query(50, ge=1, le=100),
                       offset: int = Query(0, ge=0), _: None = Depends(require_admin_token),
                       db: AsyncSession = Depends(get_db)):
    stmt = select(PaymentOrder, User).join(User, User.id == PaymentOrder.user_id).order_by(PaymentOrder.updated_at.desc()).limit(limit).offset(offset)
    if status: stmt = stmt.where(PaymentOrder.status == status)
    rows = (await db.execute(stmt)).all()
    return [{"id": str(o.id), "telegram_id": u.telegram_id, "username": u.username,
             "service_code": o.service_code, "account": o.account, "amount": str(o.amount),
             "currency": o.currency, "status": o.status, "reserved_amount": str(o.reserved_amount),
             "actual_debit": str(o.actual_debit) if o.actual_debit is not None else None,
             "failure_reason": o.failure_reason, "provider_order_id": o.provider_order_id,
             "updated_at": o.updated_at.isoformat() if o.updated_at else None} for o, u in rows]

@router.get("/admin/services")
async def admin_services(_: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    rows = (await db.scalars(select(PaymentService).order_by(PaymentService.category, PaymentService.title))).all()
    return [_admin_service_out(x) for x in rows]

def _validate_service_provider_config(config: dict) -> dict:
    # These are non-secret routing parameters only. Provider credentials belong in server env.
    allowed = {"kind", "telegram_service", "steam_currency"}
    unknown = set(config) - allowed
    if unknown:
        raise HTTPException(422, f"Unsupported provider_config keys: {', '.join(sorted(unknown))}")
    if any(not isinstance(v, (str, int, bool)) for v in config.values()):
        raise HTTPException(422, "provider_config values must be scalar")
    if config.get("kind") not in {None, "steam", "mobile", "telegram"}:
        raise HTTPException(422, "Unsupported LavePay service kind")
    if config.get("telegram_service") not in {None, "stars", "premium"}:
        raise HTTPException(422, "Unsupported Telegram service")
    if config.get("steam_currency") not in {None, "USD", "RUB", "EUR", "KZT", "UAH", "TRY", "GBP"}:
        raise HTTPException(422, "Unsupported Steam currency")
    return config

@router.post("/admin/services", status_code=201)
async def admin_create_service(payload: AdminServiceCreate, _: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    if payload.min_amount > payload.max_amount:
        raise HTTPException(422, "min_amount cannot exceed max_amount")
    if payload.provider not in {None, "lavepay"}:
        raise HTTPException(422, "Unsupported provider")
    _validate_service_provider_config(payload.provider_config)
    if await db.scalar(select(PaymentService.id).where(PaymentService.code == payload.code)):
        raise HTTPException(409, "Service code already exists")
    service = PaymentService(**payload.model_dump())
    db.add(service)
    await db.flush()
    await _audit(db, action="service_created", entity_type="service", entity_id=service.id,
                 details={"code": service.code, "enabled": service.enabled, "provider_config": "[configured]" if service.provider_config else "[empty]"})
    await db.commit()
    await db.refresh(service)
    return _admin_service_out(service)

@router.patch("/admin/services/{service_id}")
async def admin_update_service(service_id: UUID, payload: AdminServiceUpdate,
                               _: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    service = await db.scalar(select(PaymentService).where(PaymentService.id == service_id).with_for_update())
    if service is None: raise HTTPException(404, "Service not found")
    changes = payload.model_dump(exclude_unset=True)
    if "provider" in changes and changes["provider"] not in {None, "lavepay"}:
        raise HTTPException(422, "Unsupported provider")
    next_min = changes.get("min_amount", service.min_amount)
    next_max = changes.get("max_amount", service.max_amount)
    if next_min > next_max: raise HTTPException(422, "min_amount cannot exceed max_amount")
    if "provider_config" in changes:
        if changes["provider_config"] is None:
            raise HTTPException(422, "provider_config cannot be null")
        _validate_service_provider_config(changes["provider_config"])
    # Never write arbitrary provider config values to the audit log.
    before = {k: (str(getattr(service, k)) if k in {"min_amount", "max_amount"} else ("[configured]" if k == "provider_config" else getattr(service, k))) for k in changes}
    for key, value in changes.items(): setattr(service, key, value)
    after = {k: (str(v) if isinstance(v, Decimal) else ("[configured]" if k == "provider_config" else v)) for k, v in changes.items()}
    await _audit(db, action="service_updated", entity_type="service", entity_id=service.id,
                 details={"before": before, "after": after})
    await db.commit()
    await db.refresh(service)
    return _admin_service_out(service)

@router.get("/admin/audit")
async def admin_audit(limit: int = Query(50, ge=1, le=100), _: None = Depends(require_admin_token), db: AsyncSession = Depends(get_db)):
    rows = (await db.scalars(select(AdminAuditLog).order_by(AdminAuditLog.created_at.desc()).limit(limit))).all()
    return [{"id": str(x.id), "actor": x.actor, "action": x.action, "entity_type": x.entity_type,
             "entity_id": x.entity_id, "details": x.details or {},
             "created_at": x.created_at.isoformat() if x.created_at else None} for x in rows]
