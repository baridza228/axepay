from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING

CENT = Decimal("0.01")


@dataclass(frozen=True)
class DepositQuote:
    receive_amount: Decimal
    fee_amount: Decimal
    pay_amount: Decimal
    fee_rate: Decimal
    fixed_fee: Decimal


def _money(value: Decimal, quantum: Decimal = CENT) -> Decimal:
    return value.quantize(quantum, rounding=ROUND_CEILING)


def quote_deposit(
    receive_amount: Decimal,
    *,
    fee_rate: Decimal,
    fixed_fee: Decimal = Decimal("0"),
    quantum: Decimal = CENT,
) -> DepositQuote:
    """Gross-up when the provider fee is deducted from the gross payment.

    pay = ceil((receive + fixed_fee) / (1 - rate)); fee = pay - receive.
    All inputs are Decimal. The quote rounds the amount payable upward.
    """
    if not receive_amount.is_finite() or receive_amount <= 0:
        raise ValueError("receive_amount must be a positive finite amount")
    if not fee_rate.is_finite() or fee_rate < 0 or fee_rate >= 1:
        raise ValueError("fee_rate must be in [0, 1)")
    if not fixed_fee.is_finite() or fixed_fee < 0:
        raise ValueError("fixed_fee must be non-negative and finite")
    if quantum <= 0:
        raise ValueError("quantum must be positive")

    pay_amount = _money((receive_amount + fixed_fee) / (Decimal("1") - fee_rate), quantum)
    fee_amount = pay_amount - receive_amount
    return DepositQuote(
        receive_amount=receive_amount,
        fee_amount=fee_amount,
        pay_amount=pay_amount,
        fee_rate=fee_rate,
        fixed_fee=fixed_fee,
    )
