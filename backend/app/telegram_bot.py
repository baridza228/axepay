"""Minimal Telegram Bot API long-polling process for AXEPAY.

This process is deliberately separate from the FastAPI web process. It only
handles bot commands and opens the existing Mini App; payment state remains in
FastAPI/PostgreSQL.
"""

import asyncio
import logging
from typing import Any

import httpx
from sqlalchemy import text

from app.config import settings
from app.db import engine

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# httpx logs full Telegram API URLs, which contain the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("axepay.telegram_bot")

API_BASE = "https://api.telegram.org/bot{}"


def start_keyboard() -> dict[str, Any] | None:
    url = settings.telegram_webapp_url.strip()
    if not url:
        return None
    return {
        "inline_keyboard": [[{
            "text": "Открыть AXEPAY",
            "web_app": {"url": url},
        }]]
    }


async def telegram_call(
    client: httpx.AsyncClient,
    method: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    response = await client.post(method, json=payload or {})
    response.raise_for_status()
    body = response.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {body.get('description', body)}")
    return body.get("result")


async def answer_message(client: httpx.AsyncClient, message: dict[str, Any]) -> None:
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if not chat_id:
        return

    text = (message.get("text") or "").strip()
    command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text else ""

    if command in ("/start", "/help"):
        first_name = (message.get("from") or {}).get("first_name") or ""
        greeting = f", {first_name}" if first_name else ""
        body = (
            f"Привет{greeting}! Это AXEPAY.\n\n"
            "Здесь ты можешь пополнить внутренний баланс и оплачивать доступные услуги. "
            "Баланс AXEPAY — это учётный баланс сервиса, а не криптокошелёк."
        )
        keyboard = start_keyboard()
        if not keyboard:
            body += "\n\nMini App пока не подключён: администратору нужно указать TELEGRAM_WEBAPP_URL в настройках Railway."
        payload: dict[str, Any] = {"chat_id": chat_id, "text": body}
        if keyboard:
            payload["reply_markup"] = keyboard
        await telegram_call(client, "sendMessage", payload)
        return

    await telegram_call(client, "sendMessage", {
        "chat_id": chat_id,
        "text": "Используй /start, чтобы открыть AXEPAY.",
    })


POLLING_LOCK_KEY = 824631907221


async def acquire_polling_lock():
    """Hold a PostgreSQL advisory lock so only one replica polls Telegram."""
    connection = await engine.connect()
    try:
        while True:
            acquired = await connection.scalar(
                text("SELECT pg_try_advisory_lock(:lock_key)"),
                {"lock_key": POLLING_LOCK_KEY},
            )
            if acquired:
                logger.info("Telegram polling lock acquired")
                return connection
            logger.warning("Another AXEPAY replica owns Telegram polling; waiting")
            await asyncio.sleep(10)
    except BaseException:
        await connection.close()
        raise


async def run() -> None:
    lock_connection = await acquire_polling_lock()
    try:
        token = settings.telegram_bot_token.strip()
        if not token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is empty; configure it in the Railway service variables")

        base = API_BASE.format(token)
        timeout = httpx.Timeout(40.0, connect=15.0)
        async with httpx.AsyncClient(base_url=base, timeout=timeout) as client:
            me = await telegram_call(client, "getMe")
            logger.info("Telegram bot authenticated as @%s (id=%s)", me.get("username"), me.get("id"))

            # Install the commands shown by Telegram clients.
            await telegram_call(client, "setMyCommands", {"commands": [
                {"command": "start", "description": "Открыть AXEPAY"},
                {"command": "help", "description": "Помощь"},
            ]})

            offset: int | None = None
            logger.info("Telegram long polling started")
            while True:
                try:
                    payload: dict[str, Any] = {"timeout": 30, "allowed_updates": ["message"]}
                    if offset is not None:
                        payload["offset"] = offset
                    updates = await telegram_call(client, "getUpdates", payload)
                    for update in updates or []:
                        offset = int(update["update_id"]) + 1
                        message = update.get("message")
                        if message:
                            try:
                                await answer_message(client, message)
                            except Exception:
                                logger.exception("Failed to process Telegram update_id=%s", update.get("update_id"))
                except httpx.HTTPStatusError as exc:
                    detail = exc.response.text[:500]
                    if exc.response.status_code == 409:
                        logger.error(
                            "Telegram getUpdates returned 409. Another polling process may be running, "
                            "or a webhook is configured. Stop duplicate bot instances / remove the old webhook. Details: %s",
                            detail,
                        )
                    else:
                        logger.exception("Telegram HTTP error: %s", detail)
                    await asyncio.sleep(5)
                except Exception:
                    logger.exception("Telegram polling cycle failed")
                    await asyncio.sleep(5)

    finally:
        try:
            await lock_connection.execute(
                text("SELECT pg_advisory_unlock(:lock_key)"),
                {"lock_key": POLLING_LOCK_KEY},
            )
        finally:
            await lock_connection.close()


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Telegram bot stopped")
