import json
from decimal import Decimal

import httpx
import pytest

from app.integrations.lavepay.client import LavePayClient as SDKLavePayClient, LavePayError
from app.payments.lavepay import LavePayClient


@pytest.mark.asyncio
async def test_mobile_order_uses_documented_payload_and_api_key():
    seen = {}
    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("X-Api-Key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "data": {"id": "mob_1", "status": "processing", "debit": "6.80"}})

    client = SDKLavePayClient(base_url="https://api.laveshka.io/merchant/v1", api_key="LAVE-test", transport=httpx.MockTransport(handler))
    result = await client.mobile_order("+79991234567", 500, operator="mts", max_debit=Decimal("7.00"), idempotency_key="mobile-order-123")
    assert result["id"] == "mob_1"
    assert seen["url"].endswith("/mobile/orders")
    assert seen["key"] == "LAVE-test"
    assert seen["body"] == {"phone": "+79991234567", "operator": "mts", "amount_rub": 500, "max_debit": "7.00", "idempotency_key": "mobile-order-123"}


@pytest.mark.asyncio
async def test_provider_error_is_normalized():
    def handler(request: httpx.Request):
        return httpx.Response(409, json={"ok": False, "error": {"code": "rate_changed", "message": "Price changed", "details": {"new_debit": "8.00"}}})
    client = SDKLavePayClient(base_url="https://api.laveshka.io/merchant/v1", api_key="LAVE-test", transport=httpx.MockTransport(handler))
    with pytest.raises(LavePayError) as err:
        await client.steam_order("steamlogin", "1000", max_debit="7.00", idempotency_key="steam-order-123")
    assert err.value.code == "rate_changed"
    assert err.value.status_code == 409
    assert err.value.details == {"new_debit": "8.00"}


def test_api_key_is_required():
    with pytest.raises(ValueError):
        SDKLavePayClient(base_url="https://api.laveshka.io/merchant/v1", api_key="")


def test_lavepay_qr_check_pay_and_status_paths(monkeypatch):
    import asyncio
    calls = []

    async def fake_request(self, method, path, *, json=None, params=None):
        calls.append((method, path, json, params))
        if path == "/qr/check":
            return {"quote_id": "qrq_test", "payee": "Магазин", "amount_rub": "1500", "debit": "18.35", "expires_at": "2026-12-18T10:59:00+05:00"}
        if path == "/qr/payments":
            return {"id": "qr_test", "status": "processing", "debit": "18.35"}
        return {"id": "qr_test", "status": "completed", "debit": "18.35"}

    monkeypatch.setattr(LavePayClient, "request", fake_request)
    client = LavePayClient("LAVE-test")

    async def run():
        quote = await client.check_qr("https://qr.nspk.ru/TEST")
        payment = await client.pay_qr(quote["quote_id"], idempotency_key="qr-order-123456789")
        status = await client.get_qr_payment("qr_test", wait=10, known="processing")
        return quote, payment, status

    quote, payment, status = asyncio.run(run())
    assert quote["quote_id"] == "qrq_test"
    assert payment["status"] == "processing"
    assert status["status"] == "completed"
    assert calls[0][0:2] == ("POST", "/qr/check")
    assert calls[0][2] == {"qr": "https://qr.nspk.ru/TEST"}
    assert calls[1][0:2] == ("POST", "/qr/payments")
    assert calls[1][2]["quote_id"] == "qrq_test"
    assert calls[2][0:2] == ("GET", "/qr/payments/qr_test")
    assert calls[2][3] == {"wait": 10, "known": "processing"}


def test_lavepay_qr_rejects_invalid_quote_id():
    import asyncio, pytest
    client = LavePayClient("LAVE-test")
    with pytest.raises(ValueError):
        asyncio.run(client.pay_qr("../me", idempotency_key="qr-order-123456789"))
