import asyncio
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from app.models import DepositStatus
from app.payments import deposit_settlement


class FakeDB:
    def __init__(self, results):
        self.results = iter(results)

    async def scalar(self, _statement):
        return next(self.results)


def make_deposit():
    return SimpleNamespace(
        id=uuid4(), user_id=uuid4(), status=DepositStatus.PENDING,
        external_order_id="pd-test-order", pay_amount=Decimal("10.10"),
        receive_amount=Decimal("10.00"), provider_invoice_id=None,
        provider_payload=None, actual_gross=None, actual_fee=None,
        actual_net=None, paid_at=None,
    )


def test_lavepay_deposit_exact_settlement_posts_once(monkeypatch):
    deposit = make_deposit()
    available = SimpleNamespace(id=uuid4())
    accounts = []
    transactions = []

    async def fake_get_or_create(db, **kwargs):
        account = SimpleNamespace(id=uuid4(), account_code=kwargs["account_code"])
        accounts.append(account)
        return account

    async def fake_post_transaction(db, **kwargs):
        transactions.append(kwargs)

    monkeypatch.setattr(deposit_settlement, "get_or_create_account", fake_get_or_create)
    monkeypatch.setattr(deposit_settlement, "post_transaction", fake_post_transaction)
    db = FakeDB([deposit, available, None])
    invoice = {
        "id": "inv_123", "order_id": deposit.external_order_id, "status": "paid",
        "currency": "USDT", "paid_asset": "USDT", "amount": "10.10", "fee": "0.10", "net": "10.00",
        "paid_via": "chain", "paid_at": "2026-12-18T10:00:00+00:00",
    }

    credited = asyncio.run(deposit_settlement.settle_lavepay_invoice(db, deposit, invoice))
    assert credited is True
    assert deposit.status == DepositStatus.PAID
    assert deposit.actual_net == Decimal("10.00")
    assert len(transactions) == 1
    assert transactions[0]["reference"] == f"deposit:{deposit.id}"
    assert transactions[0]["amount"] == Decimal("10.00")


def test_lavepay_deposit_net_mismatch_goes_to_review_without_credit(monkeypatch):
    deposit = make_deposit()
    transactions = []

    async def should_not_create_account(*args, **kwargs):
        raise AssertionError("No ledger account should be touched for a mismatched settlement")

    async def fake_post_transaction(*args, **kwargs):
        transactions.append(kwargs)

    monkeypatch.setattr(deposit_settlement, "get_or_create_account", should_not_create_account)
    monkeypatch.setattr(deposit_settlement, "post_transaction", fake_post_transaction)
    db = FakeDB([deposit])
    invoice = {
        "id": "inv_123", "order_id": deposit.external_order_id, "status": "paid",
        "currency": "USDT", "paid_asset": "USDT", "amount": "10.10", "fee": "0.40", "net": "9.70",
    }

    credited = asyncio.run(deposit_settlement.settle_lavepay_invoice(db, deposit, invoice))
    assert credited is False
    assert deposit.status == DepositStatus.REVIEW
    assert deposit.actual_net == Decimal("9.70")
    assert transactions == []
