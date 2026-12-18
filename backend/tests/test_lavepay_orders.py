from app.payments.lavepay import LavePayClient


def test_lavepay_order_request_payload_paths(monkeypatch):
    # Keep this test independent from network and verify the exact route/body contract.
    import asyncio
    calls = []
    async def fake_request(self, method, path, *, json=None, params=None):
        calls.append((method, path, json))
        return {"id": "st_1", "status": "processing", "debit": "10.25"}
    monkeypatch.setattr(LavePayClient, "request", fake_request)
    client = LavePayClient("LAVE-test")
    asyncio.run(client.create_service_order("steam", {"account": "gamer", "amount": "10", "steam_currency": "USD"}, idempotency_key="steam-order-000001", max_debit="11.00"))
    assert calls[0][0:2] == ("POST", "/steam/orders")
    assert calls[0][2]["max_debit"] == "11.00"
    assert calls[0][2]["idempotency_key"] == "steam-order-000001"


def test_unsupported_service_rejected():
    import asyncio, pytest
    client = LavePayClient("LAVE-test")
    with pytest.raises(ValueError):
        asyncio.run(client.create_service_order("withdrawal", {}, idempotency_key="order-0000000001", max_debit="1"))


def test_lavepay_balance_and_history_paths(monkeypatch):
    import asyncio
    calls = []
    async def fake_request(self, method, path, *, json=None, params=None):
        calls.append((method, path, params))
        if path == "/me":
            return {"balances": {"USD": "12.34"}}
        return {"items": [], "next_cursor": None}
    monkeypatch.setattr(LavePayClient, "request", fake_request)
    client = LavePayClient("LAVE-test")
    async def run():
        return await asyncio.gather(client.get_me(), client.get_history(limit=25, before=100))
    me, history = asyncio.run(run())
    assert me["balances"]["USD"] == "12.34"
    assert history["next_cursor"] is None
    assert calls == [("GET", "/me", None), ("GET", "/history", {"limit": 25, "before": 100})]


def test_lavepay_history_limit_validation():
    import asyncio, pytest
    client = LavePayClient("LAVE-test")
    with pytest.raises(ValueError):
        asyncio.run(client.get_history(limit=201))


def test_lavepay_invoice_create_and_status_paths(monkeypatch):
    import asyncio
    calls = []

    async def fake_request(self, method, path, *, json=None, params=None):
        calls.append((method, path, json))
        return {"id": "inv_123", "order_id": "pd-test", "status": "active", "amount": "25.25", "pay_url": "https://t.me/laveshka?startapp=lpay_test"}

    monkeypatch.setattr(LavePayClient, "request", fake_request)
    client = LavePayClient("LAVE-test")

    async def run():
        created = await client.create_invoice(
            amount=__import__("decimal").Decimal("25.25"), order_id="pd-test",
            description="PayDay top-up", payload='{"deposit_id":"abc"}', ttl=3600,
        )
        fetched = await client.get_invoice("inv_123")
        return created, fetched

    created, fetched = asyncio.run(run())
    assert created["id"] == fetched["id"] == "inv_123"
    assert calls[0][0:2] == ("POST", "/invoices")
    assert calls[0][2]["currency"] == "USDT"
    assert calls[0][2]["order_id"] == "pd-test"
    assert calls[1][0:2] == ("GET", "/invoices/inv_123")


def test_lavepay_get_invoice_rejects_path_injection():
    import asyncio, pytest
    client = LavePayClient("LAVE-test")
    with pytest.raises(ValueError):
        asyncio.run(client.get_invoice("../me"))
