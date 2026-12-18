from pydantic import BaseModel, Field
from decimal import Decimal

class TelegramAuthRequest(BaseModel):
    init_data: str = Field(min_length=1)

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

class TransferRequest(BaseModel):
    recipient_telegram_id: int
    amount: Decimal = Field(gt=0, max_digits=28, decimal_places=8)
    idempotency_key: str = Field(min_length=16, max_length=128)

class BalanceResponse(BaseModel):
    asset: str = "USDT"
    available: Decimal
    reserved: Decimal
