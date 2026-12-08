import asyncio
import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Admin, AdminSession, LoginThrottle

COOKIE = "news_admin"
HASHER = PasswordHasher()
DUMMY = HASHER.hash(secrets.token_urlsafe(32))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def hash_password(value: str) -> str:
    if not 12 <= len(value) <= 256:
        raise ValueError("Пароль должен содержать от 12 до 256 символов.")
    return await asyncio.to_thread(HASHER.hash, value)


async def session(request: Request, db: AsyncSession) -> AdminSession | None:
    token = request.cookies.get(COOKIE, "")
    row = await db.get(AdminSession, digest(token)) if token else None
    if row and row.expires_at > datetime.now(UTC):
        return row
    return None


async def require_admin(request: Request, db: AsyncSession) -> tuple[Admin, AdminSession]:
    row = await session(request, db)
    admin = await db.get(Admin, row.admin_id) if row and row.admin_id else None
    if admin is None or not admin.is_active:
        raise HTTPException(303, headers={"Location": "/admin/login"})
    return admin, row


def csrf(row: AdminSession | None, supplied: str) -> None:
    if row is None or not secrets.compare_digest(row.csrf_token, supplied):
        raise HTTPException(403, "Форма устарела. Обновите страницу.")


def new_session(admin_id=None) -> tuple[str, AdminSession]:
    token = secrets.token_urlsafe(32)
    return token, AdminSession(
        token_hash=digest(token),
        admin_id=admin_id,
        csrf_token=secrets.token_urlsafe(32),
        expires_at=datetime.now(UTC) + timedelta(hours=8),
    )


async def verify_login(
    db: AsyncSession, request: Request, login: str, password: str
) -> Admin | None:
    now = datetime.now(UTC)
    fingerprint = digest(request.client.host if request.client else "unknown")
    await db.execute(
        insert(LoginThrottle)
        .values(fingerprint=fingerprint, expires_at=now + timedelta(minutes=15))
        .on_conflict_do_nothing()
    )
    throttle = await db.scalar(
        select(LoginThrottle).where(LoginThrottle.fingerprint == fingerprint).with_for_update()
    )
    if throttle.expires_at <= now:
        throttle.attempts, throttle.expires_at = 0, now + timedelta(minutes=15)
    if throttle.attempts >= 5:
        await db.commit()
        raise HTTPException(429, "Слишком много попыток входа. Повторите через 15 минут.")
    throttle.attempts += 1
    await db.commit()
    admin = await db.scalar(select(Admin).where(Admin.login == login))
    try:
        valid = await asyncio.to_thread(
            HASHER.verify, admin.password_hash if admin else DUMMY, password[:256]
        )
    except (VerificationError, InvalidHashError):
        valid = False
    return admin if valid and len(password) <= 256 and admin and admin.is_active else None
