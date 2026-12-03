from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.db import get_session
from app.models import User

password_hasher = PasswordHash.recommended()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token")
_dummy_hash = password_hasher.hash("dummy-password-for-timing-only")


async def hash_password(password: str) -> str:
    return await run_in_threadpool(password_hasher.hash, password)


async def verify_password(password: str, hashed: str | None) -> bool:
    return await run_in_threadpool(password_hasher.verify, password, hashed or _dummy_hash)


def create_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": str(user.id), "ver": user.token_version, "type": "access", "iat": now,
         "exp": now + timedelta(minutes=settings.jwt_expire_minutes),
         "iss": settings.jwt_issuer, "aud": settings.jwt_audience},
        settings.jwt_secret, algorithm=settings.jwt_algorithm,
    )


def decode_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm],
                             issuer=settings.jwt_issuer, audience=settings.jwt_audience,
                             options={"require": ["sub", "exp", "iat", "ver", "type"]})
        if payload.get("type") != "access" or not str(payload["sub"]).isdigit():
            raise jwt.InvalidTokenError()
        return payload
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token",
                            headers={"WWW-Authenticate": "Bearer"}) from exc


async def get_user_for_token(token: str, session: AsyncSession) -> User:
    payload = decode_token(token)
    user = await session.scalar(select(User).where(User.id == int(payload["sub"])).execution_options(populate_existing=True))
    if user is None or not user.is_active or user.token_version != payload["ver"]:
        raise HTTPException(401, "Session is no longer valid", headers={"WWW-Authenticate": "Bearer"})
    return user


async def get_current_user(token: str = Depends(oauth2_scheme), session: AsyncSession = Depends(get_session)) -> User:
    return await get_user_for_token(token, session)


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Administrator access required")
    return user


async def require_writer(user: User = Depends(get_current_user)) -> User:
    if user.role not in {"admin", "user"}:
        raise HTTPException(403, "Write access required")
    return user
