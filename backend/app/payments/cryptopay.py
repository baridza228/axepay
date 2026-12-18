from decimal import Decimal
import httpx


class CryptoPayError(RuntimeError):
    pass


class CryptoPayClient:
    def __init__(self, token: str, *, base_url: str = "https://pay.crypt.bot/api/"):
        if not token:
            raise ValueError("Crypto Pay API token is not configured")
        self.token = token
        self.base_url = base_url.rstrip("/") + "/"

    async def create_usdt_invoice(self, *, amount: Decimal, description: str,
                                 payload: str, expires_in: int = 3600) -> dict:
        body = {
            "currency_type": "crypto",
            "asset": "USDT",
            "amount": format(amount, "f"),
            "description": description[:1024],
            "payload": payload,
            "expires_in": expires_in,
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                self.base_url + "createInvoice",
                headers={"Crypto-Pay-API-Token": self.token},
                json=body,
            )
        response.raise_for_status()
        data = response.json()
        if not data.get("ok") or not isinstance(data.get("result"), dict):
            raise CryptoPayError(f"Crypto Pay rejected invoice request: {data!r}")
        return data["result"]

    async def get_invoice(self, invoice_id: str) -> dict:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(self.base_url + "getInvoices", headers={"Crypto-Pay-API-Token": self.token}, params={"invoice_ids": invoice_id, "count": 1})
        response.raise_for_status()
        data = response.json()
        if not data.get("ok") or not isinstance(data.get("result"), list) or not data["result"]:
            raise CryptoPayError("Crypto Pay invoice was not found")
        return data["result"][0]
