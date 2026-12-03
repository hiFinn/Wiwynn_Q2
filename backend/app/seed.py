"""Idempotent account bootstrap. Run after `alembic upgrade head`."""
import asyncio

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, engine
from app.models import AuditLog, User
from app.schemas import Register
from app.security import hash_password


async def seed():
    accounts = [(settings.bootstrap_admin_username, settings.bootstrap_admin_password, "admin")]
    if settings.seed_demo_users:
        accounts.extend([("user", settings.demo_user_password, "user"), ("viewer", settings.demo_viewer_password, "viewer")])
    try:
        async with SessionLocal() as session:
            for username, password, role in accounts:
                existing = await session.scalar(select(User).where(User.username == username.strip().lower()))
                if existing is not None:
                    if role == "admin" and (existing.role != "admin" or not existing.is_active):
                        raise RuntimeError("Configured bootstrap administrator exists but is not an active admin")
                    print(f"Preserved existing account: {existing.username}")
                    continue
                body = Register(username=username, password=password)
                user = User(username=body.username, password_hash=await hash_password(body.password), role=role)
                session.add(user)
                await session.flush()
                session.add(AuditLog(action="user.bootstrap", actor_id=user.id, detail=f"Created {role} account"))
                print(f"Prepared {role} account: {user.username}")
            await session.commit()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
