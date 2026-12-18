import asyncio
from types import SimpleNamespace

from app import ops_monitor


def test_telegram_targets_support_multiple_chat_ids(monkeypatch):
    monkeypatch.setattr(ops_monitor.settings, "admin_telegram_chat_ids", "123, -456, ,789 ")
    assert ops_monitor._telegram_targets() == ["123", "-456", "789"]


def test_send_telegram_skips_when_not_configured(monkeypatch):
    monkeypatch.setattr(ops_monitor.settings, "telegram_bot_token", "")
    monkeypatch.setattr(ops_monitor.settings, "admin_telegram_chat_ids", "123")
    assert asyncio.run(ops_monitor.send_telegram("test")) is False


def test_send_telegram_uses_bot_api_and_all_targets(monkeypatch):
    calls = []

    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {"ok": True}

    class Client:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def post(self, url, json):
            calls.append((url, json))
            return Response()

    monkeypatch.setattr(ops_monitor.settings, "telegram_bot_token", "bot-token")
    monkeypatch.setattr(ops_monitor.settings, "admin_telegram_chat_ids", "11,22")
    monkeypatch.setattr(ops_monitor.httpx, "AsyncClient", Client)
    assert asyncio.run(ops_monitor.send_telegram("alert")) is True
    assert [item[1]["chat_id"] for item in calls] == ["11", "22"]
    assert all(item[1]["text"] == "alert" for item in calls)
