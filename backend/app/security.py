import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl
import jwt
from fastapi import HTTPException
from app.config import settings

def verify_telegram_init_data(init_data: str) -> dict:
    if settings.telegram_auth_disabled and settings.environment == "development":
        # Development bypass accepts a small, explicit mock payload only.
        try:
            data = dict(parse_qsl(init_data, keep_blank_values=True))
            user = json.loads(data["user"])
            return user
        except Exception as exc:
            raise HTTPException(401, "Invalid development initData") from exc

    if not settings.telegram_bot_token:
        raise HTTPException(503, "Telegram authentication is not configured")

    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        raise HTTPException(401, "Missing Telegram signature")

    auth_date = int(pairs.get("auth_date", "0"))
    if auth_date <= 0 or time.time() - auth_date > settings.telegram_initdata_max_age_seconds:
        raise HTTPException(401, "Telegram initData expired")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", settings.telegram_bot_token.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        raise HTTPException(401, "Invalid Telegram signature")

    try:
        return json.loads(pairs["user"])
    except (KeyError, json.JSONDecodeError) as exc:
        raise HTTPException(401, "Invalid Telegram user payload") from exc

def create_access_token(user_id: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": user_id, "iat": now, "exp": now + settings.jwt_expire_minutes * 60},
        settings.jwt_secret,
        algorithm="HS256",
    )
