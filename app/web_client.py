import hashlib
import hmac
import json
import time
from pathlib import Path
from io import BytesIO
from urllib.parse import quote
import asyncio
import jwt
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon import events

from .config import get_settings
from .db import get_db, SessionLocal
from .models import TelegramAccount
from .repository import get_effective
from .security import require_admin, decrypt_secret
from .telegram_auth import begin_login, submit_code, submit_password, cancel_login

settings = get_settings()
router = APIRouter()
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


class MiniRequest(BaseModel):
    init_data: str = Field(min_length=20, max_length=10000)


class MiniPhone(MiniRequest):
    phone: str = Field(min_length=5, max_length=32)


class MiniCode(MiniRequest):
    code: str = Field(min_length=3, max_length=20)


class MiniPassword(MiniRequest):
    password: str = Field(min_length=1, max_length=256)


class SendMessage(BaseModel):
    account_id: int
    peer_id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=4096)


def verify_telegram_init_data(raw: str) -> int:
    """Verify Telegram Mini App initData; never trust a user ID sent separately."""
    if not settings.telegram_bot_token:
        raise HTTPException(503, "Bot is not configured")
    try:
        pairs = dict(parse_qsl(raw, keep_blank_values=True, strict_parsing=True))
        received_hash = pairs.pop("hash")
        auth_date = int(pairs["auth_date"])
        user = json.loads(pairs["user"])
    except Exception:
        raise HTTPException(401, "Invalid Telegram Mini App authorization data")

    data_check = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
    secret_key = hmac.new(
        b"WebAppData", settings.telegram_bot_token.encode(), hashlib.sha256
    ).digest()
    calculated = hmac.new(secret_key, data_check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        raise HTTPException(401, "Telegram authorization signature is invalid")
    if abs(int(time.time()) - auth_date) > 86400:
        raise HTTPException(401, "Telegram Mini App authorization data expired")
    try:
        owner_id = int(user["id"])
    except Exception:
        raise HTTPException(401, "Telegram user identity is missing")
    if owner_id not in settings.owner_ids:
        raise HTTPException(403, "This private Mini App is not enabled for this account")
    return owner_id


async def api_credentials():
    async with SessionLocal() as db:
        api_id = await get_effective(db, "telegram_api_id", str(settings.telegram_api_id or ""))
        api_hash = await get_effective(db, "telegram_api_hash", settings.telegram_api_hash or "")
    if not api_id or not api_hash:
        raise HTTPException(503, "Telegram API credentials are not configured")
    return int(api_id), api_hash


async def open_account_client(account_id: int, db: AsyncSession):
    account = await db.get(TelegramAccount, account_id)
    if not account or not account.connected:
        raise HTTPException(404, "Connected account not found")
    api_id, api_hash = await api_credentials()
    client = TelegramClient(
        StringSession(decrypt_secret(account.encrypted_session)),
        api_id,
        api_hash,
    )
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        raise HTTPException(401, "Telegram session is no longer authorized")
    return client


async def resolve_dialog_entity(client: TelegramClient, peer_id: str):
    """Resolve a peer using the entity already attached to Telegram's dialog.

    This is important for private users: a bare numeric user ID may not carry
    the access_hash Telethon needs, while Dialog.entity does.
    """
    wanted = str(peer_id)
    dialogs = await client.get_dialogs(limit=None)
    for dialog in dialogs:
        if str(dialog.id) == wanted:
            return dialog.entity
    # Fallback for usernames/phone-like identifiers supplied by trusted UI.
    if wanted.startswith('@'):
        return await client.get_entity(wanted)
    raise HTTPException(404, "گفتگو در این حساب پیدا نشد یا دیگر در دسترس نیست.")


@router.get("/mini-app")
async def mini_app():
    return FileResponse(WEB_DIR / "mini-app.html")


@router.post("/api/mini/connect/start")
async def mini_connect_start(body: MiniPhone):
    owner_id = verify_telegram_init_data(body.init_data)
    api_id, api_hash = await api_credentials()
    try:
        await begin_login(owner_id, body.phone.strip(), api_id, api_hash)
    except Exception as exc:
        # Do not return Telegram internals or secrets to the Mini App.
        raise HTTPException(400, f"Could not start Telegram authorization ({type(exc).__name__})")
    return {"ok": True, "step": "code", "message": "کد رسمی تلگرام ارسال شد."}


@router.post("/api/mini/connect/code")
async def mini_connect_code(body: MiniCode):
    owner_id = verify_telegram_init_data(body.init_data)
    try:
        result = await submit_code(owner_id, body.code.strip().replace(" ", ""))
    except Exception as exc:
        raise HTTPException(400, f"Code verification failed ({type(exc).__name__})")
    if result == "2FA_REQUIRED":
        return {"ok": True, "step": "password", "message": "رمز دومرحله‌ای لازم است."}
    return {"ok": True, "step": "done", "message": "حساب با موفقیت متصل شد."}


@router.post("/api/mini/connect/password")
async def mini_connect_password(body: MiniPassword):
    owner_id = verify_telegram_init_data(body.init_data)
    try:
        await submit_password(owner_id, body.password)
    except Exception as exc:
        raise HTTPException(400, f"Two-step verification failed ({type(exc).__name__})")
    return {"ok": True, "step": "done", "message": "حساب با موفقیت متصل شد."}


@router.post("/api/mini/connect/cancel")
async def mini_connect_cancel(body: MiniRequest):
    owner_id = verify_telegram_init_data(body.init_data)
    await cancel_login(owner_id)
    return {"ok": True}


class ProfileUpdate(BaseModel):
    first_name: str = Field(min_length=1, max_length=64)
    last_name: str = Field(default="", max_length=64)
    about: str = Field(default="", max_length=70)
    username: str | None = Field(default=None, max_length=32)


class PasswordUpdate(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)
    hint: str = Field(default="", max_length=128)


@router.get("/api/web/profile", dependencies=[Depends(require_admin)])
async def web_profile(account_id: int, db: AsyncSession = Depends(get_db)):
    client = await open_account_client(account_id, db)
    try:
        from telethon.tl.functions.users import GetFullUserRequest
        me = await client.get_me()
        full = await client(GetFullUserRequest(me))
        return {
            "id": me.id,
            "first_name": me.first_name or "",
            "last_name": me.last_name or "",
            "display_name": " ".join(x for x in [me.first_name, me.last_name] if x),
            "username": me.username or "",
            "phone": me.phone or "",
            "about": getattr(full.full_user, "about", "") or "",
            "is_verified": bool(getattr(me, "verified", False)),
            "has_profile_photo": bool(getattr(me, "photo", None)),
        }
    finally:
        await client.disconnect()


@router.put("/api/web/profile", dependencies=[Depends(require_admin)])
async def web_update_profile(body: ProfileUpdate, account_id: int, db: AsyncSession = Depends(get_db)):
    from telethon.tl.functions.account import UpdateProfileRequest, UpdateUsernameRequest
    client = await open_account_client(account_id, db)
    try:
        await client(UpdateProfileRequest(
            first_name=body.first_name.strip(),
            last_name=body.last_name.strip(),
            about=body.about.strip(),
        ))
        if body.username is not None:
            username = body.username.strip().lstrip("@")
            await client(UpdateUsernameRequest(username=username))
        me = await client.get_me()
        async with SessionLocal() as session:
            account = await session.get(TelegramAccount, account_id)
            if account:
                account.display_name = " ".join(x for x in [me.first_name, me.last_name] if x)
                account.username = me.username
                account.phone = me.phone or account.phone
                await session.commit()
        return {"ok": True, "message": "پروفایل تلگرام به‌روزرسانی شد."}
    except Exception as exc:
        raise HTTPException(400, f"به‌روزرسانی پروفایل انجام نشد ({type(exc).__name__}).")
    finally:
        await client.disconnect()


@router.post("/api/web/profile/photo", dependencies=[Depends(require_admin)])
async def web_update_profile_photo(
    account_id: int = Form(...),
    upload: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    payload = await upload.read(10 * 1024 * 1024 + 1)
    if not payload or len(payload) > 10 * 1024 * 1024:
        raise HTTPException(413, "تصویر باید حداکثر ۱۰ مگابایت باشد.")
    if upload.content_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(415, "فرمت تصویر پشتیبانی نمی‌شود.")
    client = await open_account_client(account_id, db)
    try:
        image_file = BytesIO(payload)
        image_file.name = Path(upload.filename or "profile.jpg").name
        await client.upload_profile_photo(image_file)
        return {"ok": True, "message": "تصویر پروفایل تغییر کرد."}
    except Exception as exc:
        raise HTTPException(400, f"تغییر تصویر انجام نشد ({type(exc).__name__}).")
    finally:
        await upload.close()
        await client.disconnect()


@router.put("/api/web/password", dependencies=[Depends(require_admin)])
async def web_update_password(body: PasswordUpdate, account_id: int, db: AsyncSession = Depends(get_db)):
    client = await open_account_client(account_id, db)
    try:
        await client.edit_2fa(
            current_password=body.current_password,
            new_password=body.new_password,
            hint=body.hint.strip() or None,
        )
        return {"ok": True, "message": "رمز دومرحله‌ای تلگرام تغییر کرد."}
    except Exception as exc:
        raise HTTPException(400, f"تغییر رمز انجام نشد ({type(exc).__name__}).")
    finally:
        await client.disconnect()


@router.get("/api/web/dialogs", dependencies=[Depends(require_admin)])
async def web_dialogs(account_id: int, archived: bool = False, db: AsyncSession = Depends(get_db)):
    client = await open_account_client(account_id, db)
    try:
        dialogs = await client.get_dialogs(limit=None, folder=1 if archived else 0)
        result = []
        for dialog in dialogs:
            entity = dialog.entity
            result.append({
                "peer_id": str(dialog.id),
                "title": dialog.name or "گفتگو",
                "username": getattr(entity, "username", None),
                "phone": getattr(entity, "phone", None),
                "unread_count": dialog.unread_count,
                "last_message": (dialog.message.message or "")[:180] if dialog.message else "",
                "date": dialog.date.isoformat() if dialog.date else None,
                "is_group": bool(getattr(entity, "megagroup", False) or getattr(entity, "broadcast", False)),
                "archived": bool(archived),
                "verified": bool(getattr(entity, "verified", False)),
            })
        return {"items": result, "archived": archived}
    finally:
        await client.disconnect()


@router.get("/api/web/messages", dependencies=[Depends(require_admin)])
async def web_messages(
    account_id: int,
    peer_id: str,
    db: AsyncSession = Depends(get_db),
):
    client = await open_account_client(account_id, db)
    try:
        entity = await resolve_dialog_entity(client, peer_id)
        messages = await client.get_messages(entity, limit=60)
        items = []
        for message in reversed(messages):
            sender = await message.get_sender() if message.sender_id else None
            sender_name = " ".join(
                x for x in [
                    getattr(sender, "first_name", None),
                    getattr(sender, "last_name", None),
                ] if x
            ) or getattr(sender, "title", None) or ""
            items.append({
                "id": message.id,
                "text": message.message or "",
                "date": message.date.isoformat() if message.date else None,
                "outgoing": bool(message.out),
                "sender": sender_name,
                "has_media": bool(message.media),
                "media_name": getattr(getattr(message, "file", None), "name", None),
                "media_mime": getattr(getattr(message, "file", None), "mime_type", None),
                "media_size": getattr(getattr(message, "file", None), "size", None),
            })
        return {"items": items}
    finally:
        await client.disconnect()


@router.post("/api/web/send", dependencies=[Depends(require_admin)])
async def web_send(body: SendMessage, db: AsyncSession = Depends(get_db)):
    client = await open_account_client(body.account_id, db)
    try:
        entity = await resolve_dialog_entity(client, body.peer_id)
        sent = await client.send_message(entity, body.text)
        return {"ok": True, "message_id": sent.id}
    finally:
        await client.disconnect()



@router.post("/api/web/upload", dependencies=[Depends(require_admin)])
async def web_upload(
    account_id: int = Form(...),
    peer_id: str = Form(...),
    caption: str = Form(""),
    upload: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """Upload a user-selected file to a Telegram dialog with a strict size cap."""
    limit = max(1, settings.max_media_file_mb) * 1024 * 1024
    payload = await upload.read(limit + 1)
    if not payload:
        raise HTTPException(400, "فایل خالی است.")
    if len(payload) > limit:
        raise HTTPException(413, f"حداکثر اندازه فایل {settings.max_media_file_mb} مگابایت است.")
    filename = Path(upload.filename or "upload.bin").name.replace("\x00", "")[:180]
    client = await open_account_client(account_id, db)
    try:
        entity = await resolve_dialog_entity(client, peer_id)
        stream = BytesIO(payload)
        stream.name = filename
        sent = await client.send_file(
            entity,
            stream,
            caption=caption[:1024] or None,
            force_document=False,
            mime_type=upload.content_type or "application/octet-stream",
        )
        return {
            "ok": True,
            "message_id": sent.id,
            "filename": filename,
            "size": len(payload),
        }
    finally:
        await upload.close()
        await client.disconnect()


@router.get("/api/web/media", dependencies=[Depends(require_admin)])
async def web_download_media(
    account_id: int,
    peer_id: str,
    message_id: int,
    db: AsyncSession = Depends(get_db),
):
    """Download a media attachment from a message belonging to the selected dialog."""
    client = await open_account_client(account_id, db)
    try:
        entity = await resolve_dialog_entity(client, peer_id)
        message = await client.get_messages(entity, ids=message_id)
        if not message or not message.media:
            raise HTTPException(404, "رسانه‌ای برای این پیام پیدا نشد.")
        media_size = getattr(getattr(message, "file", None), "size", None)
        limit = max(1, settings.max_media_file_mb) * 1024 * 1024
        if media_size and media_size > limit:
            raise HTTPException(413, f"حداکثر اندازه دانلود {settings.max_media_file_mb} مگابایت است.")
        data = await message.download_media(file=bytes)
        if not data:
            raise HTTPException(404, "دانلود رسانه ناموفق بود.")
        if len(data) > limit:
            raise HTTPException(413, f"حداکثر اندازه دانلود {settings.max_media_file_mb} مگابایت است.")
        raw_name = getattr(getattr(message, "file", None), "name", None) or f"telegram-{message_id}"
        filename = Path(raw_name).name.replace("\r", "").replace("\n", "")[:180]
        mime = getattr(getattr(message, "file", None), "mime_type", None) or "application/octet-stream"
        return Response(
            content=data,
            media_type=mime,
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    finally:
        await client.disconnect()


@router.websocket("/api/web/live")
async def web_live(websocket: WebSocket):
    """
    Authenticated, per-tab MTProto live updates.
    The client sends its short-lived admin JWT in the first WebSocket frame,
    rather than putting credentials in the URL where they may enter access logs.
    """
    await websocket.accept()
    client = None
    db = None
    handler = None
    try:
        try:
            auth = await asyncio.wait_for(websocket.receive_json(), timeout=10)
            token = auth.get("token", "")
            payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
            if payload.get("sub") != "alpha-admin":
                raise ValueError("Invalid token subject")
            account_id = int(auth["account_id"])
            peer_id = int(auth["peer_id"])
        except Exception:
            await websocket.close(code=4401)
            return

        db = SessionLocal()
        client = await open_account_client(account_id, db)
        entity = await resolve_dialog_entity(client, str(peer_id))
        queue = asyncio.Queue(maxsize=100)

        async def on_new_message(event):
            msg = event.message
            item = {
                "type": "new_message",
                "account_id": account_id,
                "peer_id": str(peer_id),
                "message_id": msg.id,
                "outgoing": bool(msg.out),
                "text": msg.message or "",
                "has_media": bool(msg.media),
                "date": msg.date.isoformat() if msg.date else None,
            }
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                # A full queue means the browser is too slow; a refresh event
                # forces it to reconcile with Telegram's authoritative history.
                while not queue.empty():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                queue.put_nowait({"type": "refresh_required"})

        handler = on_new_message
        client.add_event_handler(handler, events.NewMessage(chats=entity))
        await websocket.send_json({"type": "ready"})
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=20)
                await websocket.send_json(item)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "heartbeat"})
    except WebSocketDisconnect:
        pass
    except Exception:
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
    finally:
        if client:
            try:
                if handler:
                    client.remove_event_handler(handler)
                await client.disconnect()
            except Exception:
                pass
        if db:
            await db.close()
