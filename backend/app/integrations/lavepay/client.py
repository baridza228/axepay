from __future__ import annotations

from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx


class LavePayError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int = 502, details: Any = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.details = details


class LavePayClient:
    """Async client for the documented Lave Pay Merchant API.

    This adapter intentionally exposes provider-native operations. Business logic,
    ledger reservations and order state transitions belong to the application layer.
    """

    def __init__(self, *, base_url: str, api_key: str, timeout: float = 20.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        if not api_key:
            raise ValueError("LAVE_API_KEY is required")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.transport = transport

    async def request(self, method: str, path: str, *, json: dict | None = None,
                      params: dict | None = None) -> dict[str, Any]:
        if not path.startswith("/"):
            raise ValueError("path must start with '/'")
        headers = {"Accept": "application/json", "Content-Type": "application/json",
                   "X-Api-Key": self.api_key}
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
            try:
                response = await client.request(method, f"{self.base_url}{path}",
                                                headers=headers, json=json, params=params)
            except httpx.HTTPError as exc:
                raise LavePayError("transport_error", "LavePay request failed") from exc
        try:
            body = response.json()
        except ValueError as exc:
            raise LavePayError("invalid_response", "LavePay returned non-JSON response",
                               status_code=response.status_code) from exc
        if not response.is_success or body.get("ok") is False:
            error = body.get("error") or {}
            raise LavePayError(str(error.get("code", "provider_error")),
                               str(error.get("message", "LavePay request rejected")),
                               status_code=response.status_code, details=error.get("details"))
        data = body.get("data", body)
        if not isinstance(data, dict):
            raise LavePayError("invalid_response", "Unexpected LavePay response shape")
        return data

    async def merchant(self) -> dict[str, Any]:
        return await self.request("GET", "/me")

    async def rates(self, direction: str, **params: Any) -> dict[str, Any]:
        allowed = {"qr": "/qr/rate", "card": "/card/rate", "sbp": "/sbp/rate",
                   "steam": "/steam/rate", "mobile": "/mobile/rate", "telegram": "/telegram/rate"}
        if direction not in allowed:
            raise ValueError("Unsupported LavePay rate direction")
        return await self.request("GET", allowed[direction], params=params or None)

    async def mobile_operators(self) -> dict[str, Any]:
        return await self.request("GET", "/mobile/operators")

    async def sbp_banks(self) -> dict[str, Any]:
        return await self.request("GET", "/sbp/banks")

    async def pay_qr(self, qr: str, *, idempotency_key: str) -> dict[str, Any]:
        return await self.request("POST", "/qr/payments",
                                  json={"qr": qr, "idempotency_key": idempotency_key})

    async def pay_qr_quote(self, quote_id: str, *, idempotency_key: str) -> dict[str, Any]:
        return await self.request("POST", "/qr/payments",
                                  json={"quote_id": quote_id, "idempotency_key": idempotency_key})

    async def card_payout(self, card_number: str, amount_rub: Decimal | str,
                          *, idempotency_key: str) -> dict[str, Any]:
        return await self.request("POST", "/card/payouts", json={
            "card_number": card_number, "amount_rub": str(amount_rub),
            "idempotency_key": idempotency_key})

    async def sbp_payout(self, phone: str, bank_id: str, recipient_name: str,
                         amount_rub: Decimal | str, *, idempotency_key: str) -> dict[str, Any]:
        return await self.request("POST", "/sbp/payouts", json={
            "phone": phone, "bank_id": bank_id, "recipient_name": recipient_name,
            "amount_rub": str(amount_rub), "idempotency_key": idempotency_key})

    async def steam_order(self, account: str, amount: Decimal | str, *,
                          steam_currency: str = "RUB", max_debit: Decimal | str,
                          idempotency_key: str) -> dict[str, Any]:
        return await self.request("POST", "/steam/orders", json={
            "account": account, "amount": str(amount), "steam_currency": steam_currency,
            "max_debit": str(max_debit), "idempotency_key": idempotency_key})

    async def mobile_order(self, phone: str, amount_rub: int, *, operator: str = "other",
                           max_debit: Decimal | str, idempotency_key: str) -> dict[str, Any]:
        return await self.request("POST", "/mobile/orders", json={
            "phone": phone, "operator": operator, "amount_rub": amount_rub,
            "max_debit": str(max_debit), "idempotency_key": idempotency_key})

    async def telegram_order(self, service: str, recipient: str, quantity: int, *,
                             max_debit: Decimal | str, idempotency_key: str) -> dict[str, Any]:
        if service not in {"stars", "premium"}:
            raise ValueError("service must be stars or premium")
        return await self.request("POST", "/telegram/orders", json={
            "service": service, "recipient": recipient, "quantity": quantity,
            "max_debit": str(max_debit), "idempotency_key": idempotency_key})

    async def order_status(self, resource: str, provider_id: str) -> dict[str, Any]:
        paths = {"qr": "/qr/payments/", "card": "/card/payouts/", "sbp": "/sbp/payouts/",
                 "steam": "/steam/orders/", "mobile": "/mobile/orders/", "telegram": "/telegram/orders/"}
        if resource not in paths:
            raise ValueError("Unsupported LavePay order resource")
        return await self.request("GET", paths[resource] + quote(provider_id, safe=""))
