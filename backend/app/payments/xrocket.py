from decimal import Decimal
import httpx


class XRocketError(RuntimeError):
    pass


class XRocketClient:
    def __init__(self, token: str, *, base_url: str = "https://pay.api.xrocket.exchange"):
        if not token:
            raise ValueError("xRocket Pay API token is not configured")
        self.token = token
        self.base_url = base_url.rstrip("/")

    async def create_usdt_invoice(self, *, amount: Decimal, client_invoice_id: str,
                                  description: str, callback_url: str, payload: dict) -> dict:
        body = {
            "priceAmount": format(amount, "f"),
            "priceCurrency": "USDT",
            "payCurrencies": ["USDT"],
            "clientInvoiceId": client_invoice_id,
            "description": description[:255],
            "callback": {"callbackUrl": callback_url, "payload": payload},
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                self.base_url + "/api/v1/invoices",
                headers={"Authorization": f"Bearer {self.token}"}, json=body,
            )
        response.raise_for_status()
        data = response.json()
        result = data.get("data", data) if isinstance(data, dict) else None
        if not isinstance(result, dict) or not result.get("id"):
            raise XRocketError(f"Unexpected xRocket invoice response: {data!r}")
        links = result.get("links") or {}
        url = (links.get("telegramBotLink") if isinstance(links, dict) else None) or result.get("url")
        if not url:
            raise XRocketError("xRocket response did not include a payment link")
        result["_payment_url"] = url
        return result

    async def get_invoice(self, *, invoice_id: str | None = None, client_invoice_id: str | None = None) -> dict:
        if not invoice_id and not client_invoice_id:
            raise ValueError("invoice_id or client_invoice_id is required")
        params = {"invoiceId": invoice_id} if invoice_id else {"clientInvoiceId": client_invoice_id}
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(self.base_url + "/api/v1/invoice", headers={"Authorization": f"Bearer {self.token}"}, params=params)
        response.raise_for_status()
        data = response.json()
        result = data.get("data", data) if isinstance(data, dict) else None
        if not isinstance(result, dict):
            raise XRocketError("Unexpected xRocket invoice lookup response")
        return result

    async def get_invoice_payments(self, invoice_id: str) -> list[dict]:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(
                self.base_url + "/api/v1/invoice/payments",
                headers={"Authorization": f"Bearer {self.token}"},
                params={"invoiceId": invoice_id},
            )
        response.raise_for_status()
        data = response.json()
        result = data.get("data", data) if isinstance(data, dict) else None
        if isinstance(result, dict):
            result = result.get("payments", result.get("items", []))
        if not isinstance(result, list):
            raise XRocketError("Unexpected xRocket invoice payments response")
        return result
