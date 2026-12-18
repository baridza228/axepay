from __future__ import annotations
from typing import Any
import httpx

class LavePayError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None, payload: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload or {}

class LavePayClient:
    def __init__(self, api_key: str, *, base_url: str = "https://api.laveshka.io/merchant/v1"):
        if not api_key:
            raise ValueError("LavePay API key is not configured")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    async def request(self, method: str, path: str, *, json: dict | None = None, params: dict | None = None) -> dict:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), follow_redirects=False) as client:
                response = await client.request(method, self.base_url + path, headers={"X-Api-Key": self.api_key}, json=json, params=params)
        except httpx.HTTPError as exc:
            raise LavePayError("LavePay connection failed", payload={"error_type": type(exc).__name__}) from exc
        try:
            body = response.json()
        except ValueError:
            body = {"message": response.text[:500]}
        if response.is_error or (isinstance(body, dict) and body.get("ok") is False):
            error = body.get("error", {}) if isinstance(body, dict) else {}
            raise LavePayError(error.get("message", f"LavePay HTTP {response.status_code}"), status_code=response.status_code, payload=body if isinstance(body, dict) else {})
        if not isinstance(body, dict):
            raise LavePayError("Unexpected LavePay response")
        data = body.get("data", body.get("result", body))
        if not isinstance(data, dict):
            raise LavePayError("Unexpected LavePay data envelope")
        return data

    async def get_me(self) -> dict:
        """Return merchant profile and balances from GET /me."""
        return await self.request("GET", "/me")

    async def get_history(self, *, limit: int = 50, before: int | str | None = None) -> dict:
        if not 1 <= limit <= 200:
            raise ValueError("history limit must be between 1 and 200")
        params: dict[str, Any] = {"limit": limit}
        if before is not None:
            params["before"] = before
        return await self.request("GET", "/history", params=params)

    async def create_invoice(self, *, amount, order_id: str, description: str, payload: str, ttl: int = 3600) -> dict:
        return await self.request("POST", "/invoices", json={"amount": format(amount, ".2f"), "currency": "USDT", "accept": ["USDT"], "description": description[:256], "order_id": order_id, "payload": payload, "ttl": ttl})

    async def get_invoice(self, invoice_id: str) -> dict:
        if not invoice_id or "/" in invoice_id:
            raise ValueError("Invalid LavePay invoice id")
        return await self.request("GET", "/invoices/" + invoice_id)

    async def check_qr(self, qr: str) -> dict:
        if not qr or len(qr) > 2048:
            raise ValueError("Invalid QR payload")
        return await self.request("POST", "/qr/check", json={"qr": qr})

    async def pay_qr(self, quote_id: str, *, idempotency_key: str) -> dict:
        if not quote_id or not quote_id.startswith("qrq_") or "/" in quote_id:
            raise ValueError("Invalid QR quote id")
        return await self.request("POST", "/qr/payments", json={
            "quote_id": quote_id,
            "idempotency_key": idempotency_key[:64],
        })

    async def get_qr_payment(self, payment_id_or_key: str, *, wait: int = 0, known: str | None = None) -> dict:
        if not payment_id_or_key or "/" in payment_id_or_key:
            raise ValueError("Invalid QR payment id")
        params: dict[str, Any] = {}
        if wait:
            if not 1 <= wait <= 25:
                raise ValueError("wait must be between 1 and 25 seconds")
            params["wait"] = wait
            if known:
                params["known"] = known
        return await self.request("GET", "/qr/payments/" + payment_id_or_key, params=params or None)

    async def create_service_order(self, kind: str, details: dict[str, Any], *, idempotency_key: str, max_debit: str) -> dict:
        body = dict(details)
        body["idempotency_key"] = idempotency_key[:64]
        body["max_debit"] = max_debit
        paths = {"steam": "/steam/orders", "mobile": "/mobile/orders", "telegram": "/telegram/orders"}
        if kind not in paths:
            raise ValueError("Unsupported LavePay service kind")
        return await self.request("POST", paths[kind], json=body)

    async def get_service_order(self, kind: str, order_id: str) -> dict:
        paths = {"steam": "/steam/orders/", "mobile": "/mobile/orders/", "telegram": "/telegram/orders/"}
        if kind not in paths:
            raise ValueError("Unsupported LavePay service kind")
        return await self.request("GET", paths[kind] + order_id)
