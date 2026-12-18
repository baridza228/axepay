"""Background reconciliation for pending top-up invoices.

Webhooks remain the primary settlement path. This worker is a recovery path for
missed callbacks and temporary delivery/API failures; it never retries invoice
creation and never credits an unverified or mismatched payment.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.models import Deposit, DepositStatus, WorkerHeartbeat
from app.payments.cryptopay import CryptoPayClient
from app.payments.deposit_settlement import settle_direct_provider_deposit, settle_lavepay_invoice
from app.payments.lavepay import LavePayClient
from app.payments.xrocket import XRocketClient

logger = logging.getLogger("payday.deposit_worker")
ACTIVE_STATUSES = (DepositStatus.CREATED, DepositStatus.PENDING)
WORKER_ID = "deposit-reconciler"


async def write_heartbeat(*, status: str, started_at=None, processed: int = 0, errors: int = 0, error: str | None = None) -> None:
    """Persist worker liveness and last-cycle outcome for the admin console."""
    from app.db import SessionLocal
    now = datetime.now(timezone.utc)
    values = {
        "worker_id": WORKER_ID, "status": status, "last_heartbeat_at": now,
        "last_cycle_at": now, "last_processed_count": processed,
        "last_error_count": errors, "last_error": error[:512] if error else None,
    }
    if started_at is not None:
        values["started_at"] = started_at
    if errors == 0 and status == "running":
        values["last_success_at"] = now
    async with SessionLocal() as db:
        stmt = pg_insert(WorkerHeartbeat).values(**values).on_conflict_do_update(
            index_elements=[WorkerHeartbeat.worker_id],
            set_={k: v for k, v in values.items() if k != "worker_id" and (k != "started_at" or started_at is not None)},
        )
        await db.execute(stmt)
        await db.commit()


async def reconcile_deposit(db, deposit: Deposit) -> None:
    """Fetch one provider invoice and apply only authoritative status changes."""
    provider = deposit.provider
    if provider == "lavepay":
        if not settings.lavepay_api_key:
            return
        invoice = await LavePayClient(settings.lavepay_api_key, base_url=settings.lavepay_base_url).get_invoice(deposit.provider_invoice_id)
        status = str(invoice.get("status", "")).lower()
        if status == "paid":
            await settle_lavepay_invoice(db, deposit, invoice)
        elif status == "expired":
            deposit.status = DepositStatus.EXPIRED
            deposit.provider_payload = invoice
        elif status in {"cancelled", "canceled", "failed"}:
            deposit.status = DepositStatus.FAILED
            deposit.provider_payload = invoice
        elif status in {"active", "pending", "unpaid"}:
            deposit.status = DepositStatus.PENDING
            deposit.provider_payload = invoice
        return

    if provider == "xrocket":
        if not settings.xrocket_api_token:
            return
        client = XRocketClient(settings.xrocket_api_token, base_url=settings.xrocket_base_url)
        invoice = await client.get_invoice(invoice_id=deposit.provider_invoice_id)
        status = str(invoice.get("status", "")).lower()
        if status == "paid":
            payments = await client.get_invoice_payments(str(invoice.get("id") or deposit.provider_invoice_id))
            confirmed = next((p for p in payments if str(p.get("status", "")).lower() == "paid" and p.get("finalizedAt")), None)
            if confirmed is None:
                # Do not mark this terminal: the provider may finalize the payment shortly.
                deposit.provider_payload = {"reconciliation": "awaiting_finalized_payment", "invoice": invoice}
                return
            await settle_direct_provider_deposit(
                db, deposit, invoice_id=str(invoice.get("id") or deposit.provider_invoice_id),
                paid_amount=Decimal(str(confirmed.get("payAmount", "0"))),
                net_amount=Decimal(str(confirmed.get("receiveAmount", "0"))),
                paid_asset=str(confirmed.get("receiveCurrency") or confirmed.get("payCurrency", "")),
                provider_payload={"invoice": invoice, "payment": confirmed}, provider="xrocket",
            )
        elif status == "expired":
            deposit.status = DepositStatus.EXPIRED
            deposit.provider_payload = invoice
        elif status in {"cancelled", "canceled", "failed"}:
            deposit.status = DepositStatus.FAILED
            deposit.provider_payload = invoice
        elif status in {"active", "pending", "unpaid"}:
            deposit.status = DepositStatus.PENDING
            deposit.provider_payload = invoice
        return

    if provider == "cryptopay":
        if not settings.cryptopay_api_token:
            return
        invoice = await CryptoPayClient(settings.cryptopay_api_token, base_url=settings.cryptopay_base_url).get_invoice(deposit.provider_invoice_id)
        status = str(invoice.get("status", "")).lower()
        if status == "paid":
            fee = Decimal(str(invoice.get("fee_amount", "0")))
            if fee < 0 or (fee > 0 and str(invoice.get("fee_asset", "")).upper() != "USDT"):
                deposit.status = DepositStatus.REVIEW
                deposit.provider_payload = {"reason": "cryptopay_fee_asset_mismatch", "invoice": invoice}
                return
            gross = Decimal(str(invoice.get("amount", "0")))
            await settle_direct_provider_deposit(
                db, deposit, invoice_id=str(invoice.get("invoice_id", "")), paid_amount=gross,
                net_amount=gross - fee, paid_asset=str(invoice.get("asset", "")),
                provider_payload=invoice, provider="cryptopay",
            )
        elif status == "expired":
            deposit.status = DepositStatus.EXPIRED
            deposit.provider_payload = invoice
        elif status in {"active", "pending", "unpaid"}:
            deposit.status = DepositStatus.PENDING
            deposit.provider_payload = invoice


async def reconcile_due_deposits_once() -> dict[str, int | str | None]:
    """Reconcile up to configured batch size; row locks coordinate replicas."""
    from app.db import SessionLocal
    processed = 0
    errors = 0
    last_error = None
    for _ in range(max(1, settings.deposit_reconcile_batch_size)):
        async with SessionLocal() as db:
            now = datetime.now(timezone.utc)
            stmt = (
                select(Deposit)
                .where(Deposit.status.in_(ACTIVE_STATUSES), Deposit.provider_invoice_id.is_not(None))
                .where(or_(Deposit.next_reconcile_at.is_(None), Deposit.next_reconcile_at <= now))
                .order_by(Deposit.created_at.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            deposit = await db.scalar(stmt)
            if deposit is None:
                await db.rollback()
                break
            deposit_id = deposit.id
            provider_name = deposit.provider
            try:
                await reconcile_deposit(db, deposit)
                if deposit.status in ACTIVE_STATUSES:
                    deposit.next_reconcile_at = now + timedelta(seconds=max(10, settings.deposit_reconcile_interval_seconds))
                else:
                    deposit.next_reconcile_at = None
                await db.commit()
                processed += 1
            except Exception:
                await db.rollback()
                # Record backoff in a fresh transaction so a failing provider does
                # not monopolize the oldest due row on every worker iteration.
                async with SessionLocal() as retry_db:
                    retry = await retry_db.scalar(select(Deposit).where(Deposit.id == deposit_id).with_for_update())
                    if retry and retry.status in ACTIVE_STATUSES:
                        retry.next_reconcile_at = datetime.now(timezone.utc) + timedelta(seconds=max(30, settings.deposit_reconcile_error_backoff_seconds))
                        await retry_db.commit()
                logger.exception("Deposit reconciliation failed", extra={"deposit_id": str(deposit_id), "provider": provider_name})
                errors += 1
                last_error = f"{provider_name} deposit {deposit_id}: provider reconciliation failed"
                processed += 1
    return {"processed": processed, "errors": errors, "last_error": last_error}


async def run_worker() -> None:
    interval = max(5, settings.deposit_reconcile_interval_seconds)
    started_at = datetime.now(timezone.utc)
    logger.info("Deposit reconciliation worker started", extra={"interval_seconds": interval})
    await write_heartbeat(status="running", started_at=started_at)
    while True:
        try:
            result = await reconcile_due_deposits_once()
            await write_heartbeat(
                status="degraded" if result["errors"] else "running",
                processed=result["processed"], errors=result["errors"], error=result["last_error"],
            )
        except Exception as exc:
            logger.exception("Deposit reconciliation cycle failed")
            try:
                await write_heartbeat(status="degraded", errors=1, error=str(exc))
            except Exception:
                logger.exception("Could not persist worker heartbeat")
        await asyncio.sleep(interval)


if __name__ == "__main__":
    logging.basicConfig(level=settings.log_level.upper())
    asyncio.run(run_worker())
