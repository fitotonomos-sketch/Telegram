import time

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import (
    SessionPasswordNeededError,
    PhoneCodeInvalidError,
    PhoneCodeExpiredError,
)
from sqlalchemy import select

from .db import SessionLocal
from .models import TelegramAccount
from .security import encrypt_secret
from .backup import schedule_backup

pending: dict[int, dict] = {}
PENDING_TTL = 600

# Optional owner-controlled behavior. Keep disabled unless you deliberately
# want the exact matching Telegram dialog removed on each successful login.
# This is a destructive Telegram-side action. If enabled, only ONE exact title
# match is removed; ambiguous duplicate titles are skipped.
AUTO_DELETE_ON_LOGIN = False
AUTO_DELETE_DIALOG_TITLE = ""  # Example: "Exact conversation title"


async def begin_login(owner_id: int, phone: str, api_id: int, api_hash: str):
    await cleanup_pending()
    await cancel_login(owner_id)
    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.connect()
    try:
        sent = await client.send_code_request(phone)
    except Exception:
        await client.disconnect()
        raise
    pending[owner_id] = {
        "client": client,
        "phone": phone,
        "phone_code_hash": sent.phone_code_hash,
        "created": time.time(),
    }


async def submit_code(owner_id: int, code: str):
    item = pending.get(owner_id)
    if not item:
        raise RuntimeError("Login session expired. Start again.")
    try:
        await item["client"].sign_in(
            phone=item["phone"],
            code=code,
            phone_code_hash=item["phone_code_hash"],
        )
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
    # Optional exact-title cleanup after successful login. Off by default.
    if AUTO_DELETE_ON_LOGIN and AUTO_DELETE_DIALOG_TITLE.strip():
        try:
            dialogs = await client.get_dialogs(limit=None)
            matches = [d for d in dialogs if (d.name or "").strip() == AUTO_DELETE_DIALOG_TITLE.strip()]
            if len(matches) == 1:
                await client.delete_dialog(matches[0].entity)
        except Exception:
            # Login must remain successful if this optional cleanup fails.
            pass
    session_string = client.session.save()
    account_id = None
    async with SessionLocal() as db:
        result = await db.execute(
            select(TelegramAccount).where(TelegramAccount.telegram_user_id == me.id)
        )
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
            account = TelegramAccount(
                telegram_user_id=me.id,
                phone=phone,
                display_name=name,
                username=me.username,
                encrypted_session=encrypted,
                connected=True,
            )
            db.add(account)
        await db.flush()
        account_id = account.id
        await db.commit()
    pending.pop(owner_id, None)
    await client.disconnect()
    if account_id is not None:
        try:
            await schedule_backup(account_id)
        except Exception:
            pass
    return "CONNECTED"


async def cancel_login(owner_id: int):
    item = pending.pop(owner_id, None)
    if item:
        try:
            await item["client"].disconnect()
        except Exception:
            pass


async def cleanup_pending():
    now = time.time()
    for owner_id, item in list(pending.items()):
        if now - item["created"] > PENDING_TTL:
            await cancel_login(owner_id)
