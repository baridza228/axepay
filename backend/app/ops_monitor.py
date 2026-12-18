"""Independent operational watchdog and Telegram alert delivery."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.models import (
    Deposit, DepositStatus, PaymentOrder, ProviderEvent, WorkerHeartbeat,
    OpsAlertState,
)

logger = logging.getLogger("axepay.ops_monitor")


def _telegram_targets() -> list[str]:
    return [x.strip() for x in settings.admin_telegram_chat_ids.split(",") if x.strip()]


async def send_telegram(text: str) -> bool:
    targets = _telegram_targets()
    if not settings.telegram_bot_token or not targets:
        logger.warning("Telegram alerts are not configured; set TELEGRAM_BOT_TOKEN and ADMIN_TELEGRAM_CHAT_IDS")
        return False
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    ok = True
    async with httpx.AsyncClient(timeout=10) as client:
        for chat_id in targets:
            try:
                response = await client.post(url, json={
                    "chat_id": chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                })
                response.raise_for_status()
                body = response.json()
                if not body.get("ok"):
                    raise RuntimeError("Telegram API returned ok=false")
            except Exception:
                logger.exception("Could not send operational Telegram alert", extra={"chat_id": chat_id})
                ok = False
    return ok


async def collect_alerts(now: datetime | None = None, monitor_started_at: datetime | None = None) -> dict[str, str]:
    """Return active alert key -> human-readable message. Does not mutate data."""
    now = now or datetime.now(timezone.utc)
    alerts: dict[str, str] = {}
    from app.db import SessionLocal
    async with SessionLocal() as db:
        worker = await db.get(WorkerHeartbeat, "deposit-reconciler")
        heartbeat_age = (now - worker.last_heartbeat_at).total_seconds() if worker and worker.last_heartbeat_at else None
        worker_timeout = max(90, settings.deposit_reconcile_interval_seconds * 3)
        missing_heartbeat_grace = max(120, settings.ops_monitor_interval_seconds * 3)
        missing_heartbeat_expired = (
            heartbeat_age is None and monitor_started_at is not None
            and (now - monitor_started_at).total_seconds() >= missing_heartbeat_grace
        )
        if (heartbeat_age is not None and heartbeat_age > worker_timeout) or missing_heartbeat_expired:
            age_text = "heartbeat отсутствует" if heartbeat_age is None else f"нет heartbeat {int(heartbeat_age)} сек."
            alerts["worker_offline"] = f"🚨 AXEPAY: deposit-worker недоступен ({age_text}). Проверьте контейнер и логи."
        elif worker is not None and worker.status == "degraded":
            alerts["worker_degraded"] = f"⚠️ AXEPAY: deposit-worker работает с ошибками. Последняя ошибка: {(worker.last_error or 'не указана')[:350]}"

        review_count = await db.scalar(select(func.count()).select_from(Deposit).where(Deposit.status == DepositStatus.REVIEW)) or 0
        if review_count:
            alerts["deposits_review"] = f"⚠️ AXEPAY: {review_count} пополнений ожидают ручной проверки. Откройте админ-панель → Мониторинг."

        stale_cutoff = now - timedelta(minutes=10)
        stale_deposits = await db.scalar(select(func.count()).select_from(Deposit).where(
            Deposit.status.in_([DepositStatus.CREATED, DepositStatus.PENDING]),
            Deposit.created_at <= stale_cutoff,
        )) or 0
        if stale_deposits:
            alerts["stale_deposits"] = f"⏳ AXEPAY: {stale_deposits} пополнений висят более 10 минут. Проверьте провайдеров и сверку."

        webhook_cutoff = now - timedelta(minutes=5)
        unprocessed = await db.scalar(select(func.count()).select_from(ProviderEvent).where(
            ProviderEvent.processed.is_(False), ProviderEvent.received_at <= webhook_cutoff,
        )) or 0
        if unprocessed:
            alerts["webhook_backlog"] = f"📩 AXEPAY: {unprocessed} webhook-событий не обработаны более 5 минут."

        stale_orders = await db.scalar(select(func.count()).select_from(PaymentOrder).where(
            PaymentOrder.status.in_(["submitting", "processing", "review"]),
            PaymentOrder.updated_at <= stale_cutoff,
        )) or 0
        if stale_orders:
            alerts["stale_orders"] = f"⏳ AXEPAY: {stale_orders} заказов не обновлялись более 10 минут. Проверьте админ-панель."
    return alerts


async def sync_alert_states(active: dict[str, str], now: datetime | None = None) -> dict[str, int]:
    """Send on activation and periodically while active; send recovery on resolution."""
    now = now or datetime.now(timezone.utc)
    sent = 0
    recovered = 0
    cooldown = max(60, settings.ops_alert_repeat_seconds)
    from app.db import SessionLocal
    async with SessionLocal() as db:
        rows = (await db.scalars(select(OpsAlertState).with_for_update())).all()
        by_key = {row.alert_key: row for row in rows}
        for key, message in active.items():
            row = by_key.get(key)
            should_send = row is None or not row.is_active or row.last_sent_at is None or row.last_sent_at <= now - timedelta(seconds=cooldown)
            if row is None:
                row = OpsAlertState(alert_key=key, is_active=True)
                db.add(row)
            else:
                row.is_active = True
            row.last_message = message[:1000]
            if should_send and await send_telegram(message):
                row.last_sent_at = now
                sent += 1
        for key, row in by_key.items():
            if row.is_active and key not in active:
                recovery = f"✅ AXEPAY: проблема устранена — {key}."
                if await send_telegram(recovery):
                    recovered += 1
                row.is_active = False
                row.last_message = None
        await db.commit()
    return {"sent": sent, "recovered": recovered}


async def run_monitor() -> None:
    interval = max(15, settings.ops_monitor_interval_seconds)
    logger.info("Operations watchdog started", extra={"interval_seconds": interval})
    started_at = datetime.now(timezone.utc)
    while True:
        try:
            active = await collect_alerts(monitor_started_at=started_at)
            await sync_alert_states(active)
        except Exception:
            logger.exception("Operations watchdog cycle failed")
        await asyncio.sleep(interval)


if __name__ == "__main__":
    logging.basicConfig(level=settings.log_level.upper())
    asyncio.run(run_monitor())
