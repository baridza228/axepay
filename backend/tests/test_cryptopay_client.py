import asyncio
from decimal import Decimal
from app.payments.cryptopay import CryptoPayClient


def test_create_usdt_invoice_payload(monkeypatch):
    captured = {}
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"ok": True, "result": {"invoice_id": 123, "asset": "USDT", "amount": "10.00", "bot_invoice_url": "https://t.me/CryptoBot?start=pay"}}
    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, headers, json):
            captured.update(url=url, headers=headers, json=json)
            return Response()
    monkeypatch.setattr("app.payments.cryptopay.httpx.AsyncClient", Client)
    async def run():
        result = await CryptoPayClient("token").create_usdt_invoice(amount=Decimal("10.00"), description="Payday deposit", payload='{"external_order_id":"pd-test"}')
        assert result["invoice_id"] == 123
    asyncio.run(run())
    assert captured["json"]["asset"] == "USDT"
    assert captured["json"]["currency_type"] == "crypto"
    assert captured["json"]["amount"] == "10.00"


def test_get_invoice_uses_invoice_ids(monkeypatch):
    captured = {}
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"ok": True, "result": [{"invoice_id": 123, "status": "paid"}]}
    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url, headers, params):
            captured.update(url=url, headers=headers, params=params)
            return Response()
    monkeypatch.setattr("app.payments.cryptopay.httpx.AsyncClient", Client)
    async def run():
        result = await CryptoPayClient("token").get_invoice("123")
        assert result["status"] == "paid"
    asyncio.run(run())
    assert captured["params"]["invoice_ids"] == "123"
