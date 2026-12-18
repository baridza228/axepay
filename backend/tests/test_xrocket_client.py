import pytest
from decimal import Decimal
from app.payments.xrocket import XRocketClient


def test_xrocket_payload_uses_unique_client_invoice_id(monkeypatch):
    captured = {}
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"data": {"id": "inv_123", "links": {"telegramBotLink": "https://t.me/xrocket"}}}
    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, headers, json):
            captured.update(url=url, headers=headers, json=json)
            return Response()
    monkeypatch.setattr("app.payments.xrocket.httpx.AsyncClient", Client)
    async def run():
        client = XRocketClient("test-token")
        result = await client.create_usdt_invoice(
            amount=Decimal("12.34"), client_invoice_id="dep_123",
            description="Deposit", callback_url="https://wallet.test/hook",
            payload={"order_id": "dep_123"},
        )
        assert result["_payment_url"] == "https://t.me/xrocket"
    import asyncio
    asyncio.run(run())
    assert captured["json"]["clientInvoiceId"] == "dep_123"
    assert captured["json"]["priceAmount"] == "12.34"
    assert captured["json"]["priceCurrency"] == "USDT"
