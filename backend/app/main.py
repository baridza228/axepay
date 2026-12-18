from pathlib import Path
from fastapi import FastAPI, Depends, HTTPException
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.config import settings
from app.db import get_db
from app.models import User
from app.schemas import TelegramAuthRequest, TokenResponse
from app.security import verify_telegram_init_data, create_access_token
from app.payments.routes import router as payments_router

app = FastAPI(title=settings.app_name, version="0.3.0")
app.include_router(payments_router, prefix=settings.api_prefix)

@app.get("/health")
async def health():
    return {"status": "ok"}

@app.get("/ready")
async def ready(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(select(1))
        return {"status": "ready", "database": "ok"}
    except Exception as exc:
        raise HTTPException(503, "Database unavailable") from exc

@app.post(f"{settings.api_prefix}/auth/telegram", response_model=TokenResponse)
async def telegram_auth(payload: TelegramAuthRequest, db: AsyncSession = Depends(get_db)):
    telegram_user = verify_telegram_init_data(payload.init_data)
    telegram_id = int(telegram_user["id"])
    user = await db.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        user = User(
            telegram_id=telegram_id,
            username=telegram_user.get("username"),
            first_name=telegram_user.get("first_name"),
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
    if user.status.value != "active":
        raise HTTPException(403, "Account is not active")
    return TokenResponse(access_token=create_access_token(str(user.id)))


# Serve the Telegram Mini App from the same Railway service.
# API routes above take precedence; remaining paths resolve to frontend assets.
STATIC_DIR = Path(__file__).resolve().parent / "static"
if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="frontend")
