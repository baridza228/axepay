from decimal import Decimal
import pytest
from app.payments.pricing import quote_deposit


def test_percent_fee_is_grossed_up_and_rounded_up():
    quote = quote_deposit(Decimal("100"), fee_rate=Decimal("0.015"))
    assert quote.pay_amount == Decimal("101.53")
    assert quote.fee_amount == Decimal("1.53")


def test_fixed_fee_and_rate():
    quote = quote_deposit(
        Decimal("100"), fee_rate=Decimal("0.01"), fixed_fee=Decimal("0.25")
    )
    assert quote.pay_amount == Decimal("101.27")


@pytest.mark.parametrize("amount,rate", [
    (Decimal("0"), Decimal("0.01")),
    (Decimal("1"), Decimal("1")),
    (Decimal("1"), Decimal("-0.1")),
])
def test_invalid_quote(amount, rate):
    with pytest.raises(ValueError):
        quote_deposit(amount, fee_rate=rate)
