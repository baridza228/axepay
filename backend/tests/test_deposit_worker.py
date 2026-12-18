import asyncio
from decimal import Decimal
from types import SimpleNamespace

from app.models import DepositStatus
from app import deposit_worker


class FakeDB:
    def __init__(self):
        self.calls = []


class FakeCryptoPay:
    invoice = {}

    def __init__(self, *args, **kwargs):
        pass

    async def get_invoice(self, invoice_id):
        return self.invoice


def test_cryptopay_paid_invoice_uses_verified_net_amount(monkeypatch):
    deposit = SimpleNamespace(
        provider="cryptopay", provider_invoice_id="inv-1", status=DepositStatus.PENDING,
        pay_amount=Decimal("10.20"), receive_amount=Decimal("10.00"),
    )
    FakeCryptoPay.invoice = {
        "invoice_id": 123, "status": "paid", "amount": "10.20", "asset": "USDT",
        "fee_amount": "0.20", "fee_asset": "USDT",
    }
    monkeypatch.setattr(deposit_worker, "CryptoPayClient", FakeCryptoPay)
    async def settle(db, row, **kwargs):
        db.calls.append(kwargs)
        return True
    monkeypatch.setattr(deposit_worker, "settle_direct_provider_deposit", settle)
    monkeypatch.setattr(deposit_worker.settings, "cryptopay_api_token", "test-token")

    db = FakeDB()
    asyncio.run(deposit_worker.reconcile_deposit(db, deposit))

    assert len(db.calls) == 1
    assert db.calls[0]["paid_amount"] == Decimal("10.20")
    assert db.calls[0]["net_amount"] == Decimal("10.00")
    assert db.calls[0]["paid_asset"] == "USDT"


def test_cryptopay_fee_in_other_asset_is_held_for_review(monkeypatch):
    deposit = SimpleNamespace(
        provider="cryptopay", provider_invoice_id="inv-2", status=DepositStatus.PENDING,
        pay_amount=Decimal("10.20"), receive_amount=Decimal("10.00"), provider_payload=None,
    )
    FakeCryptoPay.invoice = {
        "invoice_id": 124, "status": "paid", "amount": "10.20", "asset": "USDT",
        "fee_amount": "0.20", "fee_asset": "TON",
    }
    monkeypatch.setattr(deposit_worker, "CryptoPayClient", FakeCryptoPay)
    monkeypatch.setattr(deposit_worker.settings, "cryptopay_api_token", "test-token")

    asyncio.run(deposit_worker.reconcile_deposit(FakeDB(), deposit))

    assert deposit.status == DepositStatus.REVIEW
    assert deposit.provider_payload["reason"] == "cryptopay_fee_asset_mismatch"


def test_xrocket_paid_invoice_waits_for_finalized_payment(monkeypatch):
    class FakeXRocket:
        def __init__(self, *args, **kwargs): pass
        async def get_invoice(self, **kwargs): return {"id": "xr-1", "status": "paid"}
        async def get_invoice_payments(self, invoice_id): return [{"status": "paid", "payAmount": "10.20"}]

    deposit = SimpleNamespace(
        provider="xrocket", provider_invoice_id="xr-1", status=DepositStatus.PENDING,
        provider_payload=None,
    )
    monkeypatch.setattr(deposit_worker, "XRocketClient", FakeXRocket)
    monkeypatch.setattr(deposit_worker.settings, "xrocket_api_token", "test-token")

    asyncio.run(deposit_worker.reconcile_deposit(FakeDB(), deposit))

    assert deposit.status == DepositStatus.PENDING
    assert deposit.provider_payload["reconciliation"] == "awaiting_finalized_payment"
