import asyncio
from decimal import Decimal
from types import SimpleNamespace

from app.payments import order_settlement


def test_qr_reversal_credits_only_new_cumulative_return(monkeypatch):
    available = SimpleNamespace(id="available", asset="USDT")
    clearing = SimpleNamespace(id="clearing", asset="USDT")
    posted = []

    async def fake_get_or_create_account(db, **kwargs):
        return available if kwargs["account_code"] == "available" else clearing

    async def fake_post_transaction(db, **kwargs):
        posted.append(kwargs)

    class FakeDB:
        def __init__(self): self.lock_count = 0
        async def scalar(self, statement):
            self.lock_count += 1
            return available if self.lock_count % 2 == 1 else clearing

    monkeypatch.setattr(order_settlement, "get_or_create_account", fake_get_or_create_account)
    monkeypatch.setattr(order_settlement, "post_transaction", fake_post_transaction)

    order = SimpleNamespace(
        id="order-1", user_id="user-1", status="completed",
        returned_amount=Decimal("0"), actual_debit=Decimal("5.00"), failure_reason=None,
    )

    async def run():
        db = FakeDB()
        await order_settlement.reverse_order_funds(db, order, Decimal("2.00"), event_id="evt-1")
        await order_settlement.reverse_order_funds(db, order, Decimal("2.00"), event_id="poll-1")
        await order_settlement.reverse_order_funds(db, order, Decimal("3.50"), event_id="evt-2")

    asyncio.run(run())
    assert len(posted) == 2
    assert posted[0]["amount"] == Decimal("2.00")
    assert posted[1]["amount"] == Decimal("1.50")
    assert posted[0]["debit_account"] is clearing
    assert posted[0]["credit_account"] is available
    assert order.returned_amount == Decimal("3.50")


def test_qr_reversal_rejects_return_above_capture(monkeypatch):
    posted = []
    async def fake_post_transaction(db, **kwargs):
        posted.append(kwargs)
    async def fake_get_or_create_account(db, **kwargs):
        return SimpleNamespace(id="a", asset="USDT")
    monkeypatch.setattr(order_settlement, "post_transaction", fake_post_transaction)
    monkeypatch.setattr(order_settlement, "get_or_create_account", fake_get_or_create_account)
    order = SimpleNamespace(id="order-2", user_id="user-2", status="completed", returned_amount=Decimal("0"), actual_debit=Decimal("1.00"), failure_reason=None)
    asyncio.run(order_settlement.reverse_order_funds(object(), order, Decimal("1.01"), event_id="evt-3"))
    assert order.status == "review"
    assert order.failure_reason == "Provider returned amount is outside captured amount"
    assert posted == []


def test_late_provider_success_after_failure_does_not_capture():
    order = SimpleNamespace(
        id="order-late", user_id="user-1", status="failed",
        reserved_amount=Decimal("5.00"), actual_debit=Decimal("5.00"),
        failure_reason=None,
    )
    asyncio.run(order_settlement.capture_order_funds(object(), order))
    assert order.status == "review"
    assert "success arrived after funds were released" in order.failure_reason


def test_capture_refuses_to_overdraw_reserved_account(monkeypatch):
    available = SimpleNamespace(id="available", asset="USDT")
    reserved = SimpleNamespace(id="reserved", asset="USDT")
    clearing = SimpleNamespace(id="clearing", asset="USDT")
    posted = []

    async def fake_get_or_create_account(db, **kwargs):
        return {"available": available, "reserved": reserved, "service_clearing": clearing}[kwargs["account_code"]]

    async def fake_balance(db, account_id):
        return Decimal("0.00") if account_id == "reserved" else Decimal("100.00")

    async def fake_post_transaction(db, **kwargs):
        posted.append(kwargs)

    class FakeDB:
        async def scalar(self, statement):
            return reserved

    monkeypatch.setattr(order_settlement, "get_or_create_account", fake_get_or_create_account)
    monkeypatch.setattr(order_settlement, "account_balance", fake_balance)
    monkeypatch.setattr(order_settlement, "post_transaction", fake_post_transaction)
    order = SimpleNamespace(
        id="order-empty-reserve", user_id="user-1", status="processing",
        reserved_amount=Decimal("5.00"), actual_debit=Decimal("5.00"),
        failure_reason=None,
    )
    asyncio.run(order_settlement.capture_order_funds(FakeDB(), order))
    assert order.status == "review"
    assert "reserve is no longer available" in order.failure_reason
    assert posted == []


def test_release_refuses_to_overdraw_reserved_account(monkeypatch):
    available = SimpleNamespace(id="available", asset="USDT")
    reserved = SimpleNamespace(id="reserved", asset="USDT")
    async def fake_get_or_create_account(db, **kwargs):
        return available
    async def fake_balance(db, account_id):
        return Decimal("1.00")
    async def fake_post_transaction(db, **kwargs):
        raise AssertionError("must not post an overdraft")
    class FakeDB:
        async def scalar(self, statement):
            return reserved
    monkeypatch.setattr(order_settlement, "get_or_create_account", fake_get_or_create_account)
    monkeypatch.setattr(order_settlement, "account_balance", fake_balance)
    monkeypatch.setattr(order_settlement, "post_transaction", fake_post_transaction)
    order = SimpleNamespace(
        id="order-partial-reserve", user_id="user-1", status="review",
        reserved_amount=Decimal("5.00"), failure_reason=None,
    )
    asyncio.run(order_settlement.release_order_funds(FakeDB(), order))
    assert order.status == "review"
    assert "Reserved balance is lower" in order.failure_reason
