from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    app_name: str = "Payday API"
    environment: str = "development"
    api_prefix: str = "/api/v1"
    database_url: str
    redis_url: str = "redis://localhost:6379/0"
    telegram_bot_token: str = ""

    @field_validator("telegram_bot_token", mode="before")
    @classmethod
    def normalize_telegram_bot_token(cls, value: object) -> str:
        # Railway variables are sometimes pasted with a trailing slash/space.
        # Telegram tokens themselves never contain URL separators.
        return str(value or "").strip().rstrip("/")
    telegram_webapp_url: str = ""
    telegram_auth_disabled: bool = False
    telegram_initdata_max_age_seconds: int = 86400
    jwt_secret: str
    jwt_expire_minutes: int = 30
    log_level: str = "INFO"
    xrocket_api_token: str = ""
    xrocket_webhook_secret: str = ""
    xrocket_base_url: str = "https://pay.api.xrocket.exchange"
    xrocket_webhook_url: str = ""
    cryptopay_base_url: str = "https://pay.crypt.bot/api/"
    lavepay_base_url: str = "https://api.laveshka.io/merchant/v1"
    cryptopay_api_token: str = ""
    lavepay_api_key: str = ""
    lavepay_webhook_secret: str = ""
    admin_api_token: str = ""
    payment_fee_xrocket: str = "0"
    payment_fee_cryptopay: str = "0"
    payment_fee_lavepay: str = "0"
    payment_fixed_fee_xrocket: str = "0"
    payment_fixed_fee_cryptopay: str = "0"
    payment_fixed_fee_lavepay: str = "0"
    deposit_reconcile_interval_seconds: int = 45
    deposit_reconcile_error_backoff_seconds: int = 120
    deposit_reconcile_batch_size: int = 100
    admin_telegram_chat_ids: str = ""
    ops_monitor_interval_seconds: int = 60
    ops_alert_repeat_seconds: int = 1800

settings = Settings()
