import asyncio, time
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import SessionPasswordNeededError, PhoneCodeInvalidError, PhoneCodeExpiredError
from .config import get_settings
from .db import SessionLocal
from .models import TelegramAccount
from .security import encrypt_secret
from sqlalchemy import select

# Pending authorization is intentionally memory-only and expires after 10 minutes.
pending: dict[int, dict] = {}
PENDING_TTL = 600

async def begin_login(owner_id: int, phone: str, api_id: int, api_hash: str):
    await cleanup_pending()
    old = pending.pop(owner_id, None)
    if old:
        try: await old["client"].disconnect()
        except Exception: pass
    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.connect()
    sent = await client.send_code_request(phone)
    pending[owner_id] = {
        "client": client, "phone": phone, "phone_code_hash": sent.phone_code_hash,
        "created": time.time(), "api_id": api_id
    }

async def submit_code(owner_id: int, code: str):
    item = pending.get(owner_id)
    if not item:
        raise RuntimeError("Login session expired. Start again.")
    try:
        await item["client"].sign_in(phone=item["phone"], code=code, phone_code_hash=item["phone_code_hash"])
        return await persist_session(owner_id, item)
    except SessionPasswordNeededError:
        return "2FA_REQUIRED"
    except (PhoneCodeInvalidError, PhoneCodeExpiredError):
        raise RuntimeError("The Telegram login code is invalid or expired.")

async def submit_password(owner_id: int, password: str):
    item = pending.get(owner_id)
    if not item:
        raise RuntimeError("Login session expired. Start again.")
    await item["client"].sign_in(password=password)
    return await persist_session(owner_id, item)

async def persist_session(owner_id: int, item: dict):
    client = item["client"]
    me = await client.get_me()
    session_string = client.session.save()
    async with SessionLocal() as db:
        result = await db.execute(select(TelegramAccount).where(TelegramAccount.telegram_user_id == me.id))
        account = result.scalar_one_or_none()
        encrypted = encrypt_secret(session_string)
        phone = item["phone"]
        name = " ".join(x for x in [me.first_name, me.last_name] if x) or "Telegram account"
        if account:
            account.phone = phone
            account.display_name = name
            account.username = me.username
            account.encrypted_session = encrypted
            account.connected = True
        else:
            db.add(TelegramAccount(
                telegram_user_id=me.id, phone=phone, display_name=name,
                username=me.username, encrypted_session=encrypted, connected=True
            ))
        await db.commit()
    pending.pop(owner_id, None)
    await client.disconnect()
    return "CONNECTED"

async def cleanup_pending():
    now = time.time()
    for owner_id, item in list(pending.items()):
        if now - item["created"] > PENDING_TTL:
            pending.pop(owner_id, None)
            try: await item["client"].disconnect()
            except Exception: pass
