from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from .models import Setting
from .security import encrypt_secret, decrypt_secret

async def get_setting(db: AsyncSession, key: str, default: str | None = None):
    row = await db.get(Setting, key)
    return decrypt_secret(row.encrypted_value) if row else default

async def set_setting(db: AsyncSession, key: str, value: str):
    row = await db.get(Setting, key)
    encrypted = encrypt_secret(value)
    if row:
        row.encrypted_value = encrypted
    else:
        db.add(Setting(key=key, encrypted_value=encrypted))
    await db.commit()

async def get_effective(db: AsyncSession, key: str, env_value: str | None = None):
    return await get_setting(db, key, env_value)
