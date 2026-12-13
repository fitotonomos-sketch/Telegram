import asyncio, html, io, logging, zipfile
from datetime import datetime, timezone
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import User
from .config import get_settings
from .db import SessionLocal
from .models import TelegramAccount, BackupRun, ArchiveFile
from .security import decrypt_secret
from .repository import get_effective

log = logging.getLogger(__name__)
settings = get_settings()
active_jobs: dict[int, asyncio.Task] = {}

def esc(value):
    return html.escape(str(value or ""), quote=True)

def page(title: str, body: str) -> str:
    return ("<!doctype html><html lang='fa' dir='rtl'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>" + esc(title) + "</title>"
            "<style>body{font-family:Tahoma,Arial;background:#09121d;color:#e8f2fb;margin:0;padding:24px;line-height:1.9}"
            "main{max-width:1100px;margin:auto}h1{color:#6bc8ff}h2{color:#9edbff;border-bottom:1px solid #24415a}"
            ".item{background:#132437;border:1px solid #25435c;border-radius:13px;padding:14px;margin:12px 0}"
            ".meta{color:#9db4c9;font-size:12px}.text{white-space:pre-wrap;overflow-wrap:anywhere}"
            ".attachment{color:#8ed4ff;background:#0d1d2c;border-radius:8px;padding:7px 10px;margin-top:8px;font-size:12px}</style>"
            "<main><h1>" + esc(title) + "</h1>" + body + "</main></html>")

def media_description(msg):
    if not msg.media:
        return ""
    f = getattr(msg, "file", None)
    kind = type(msg.media).__name__.replace("MessageMedia", "") or "Media"
    name = getattr(f, "name", None) if f else None
    mime = getattr(f, "mime_type", None) if f else None
    size = getattr(f, "size", None) if f else None
    details = [kind, name, mime, (f"{size} bytes" if size else None)]
    return " · ".join(esc(x) for x in details if x) or "رسانه پیوست شده"

async def run_backup(account_id: int):
    run_id = None
    client = None
    try:
        async with SessionLocal() as db:
            account = await db.get(TelegramAccount, account_id)
            if not account or not account.connected:
                return
            run = BackupRun(account_id=account_id, status="running", started_at=datetime.now(timezone.utc))
            db.add(run)
            await db.commit()
            await db.refresh(run)
            run_id = run.id
            encrypted_session = account.encrypted_session
            account_label = account.display_name or str(account.telegram_user_id)
            api_id = await get_effective(db, "telegram_api_id", str(settings.telegram_api_id or ""))
            api_hash = await get_effective(db, "telegram_api_hash", settings.telegram_api_hash or "")
        if not api_id or not api_hash:
            raise RuntimeError("Telegram API configuration is missing")
        client = TelegramClient(StringSession(decrypt_secret(encrypted_session)), int(api_id), api_hash)
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("Telegram session is no longer authorized")

        messages_body, contacts_body = [], []
        message_count = contact_count = media_count = 0
        async for dialog in client.iter_dialogs():
            title = dialog.name or "Conversation"
            peer_id = getattr(dialog.entity, "id", "")
            messages_body.append(f"<h2>{esc(title)}</h2><div class='meta'>شناسه گفتگو: {esc(peer_id)} · نوع: {esc(type(dialog.entity).__name__)}</div>")
            async for msg in client.iter_messages(dialog.entity, limit=None, reverse=True):
                sender = ""
                try:
                    obj = await msg.get_sender()
                    sender = getattr(obj, "first_name", None) or getattr(obj, "title", "") or ""
                    last = getattr(obj, "last_name", None)
                    if last:
                        sender = (sender + " " + last).strip()
                except Exception:
                    pass
                attachment = media_description(msg)
                if attachment:
                    media_count += 1
                date_text = msg.date.isoformat() if msg.date else ""
                messages_body.append(
                    f"<div class='item'><div class='meta'>{esc(sender)} · {esc(date_text)} · #{msg.id}</div>"
                    f"<div class='text'>{esc(msg.message or '')}</div>"
                    + (f"<div class='attachment'>📎 {attachment} · فایل رسانه‌ای دانلود نشده است.</div>" if attachment else "")
                    + "</div>"
                )
                message_count += 1

        contacts = await client.get_contacts()
        for user in contacts.users:
            if isinstance(user, User):
                name = " ".join(x for x in [user.first_name, user.last_name] if x)
                contacts_body.append(f"<div class='item'><strong>{esc(name)}</strong><div class='meta'>ID: {user.id} · Username: @{esc(user.username or '')}</div></div>")
                contact_count += 1

        html_messages = page("Messages – " + account_label, "".join(messages_body) or "<p>No accessible messages found.</p>")
        html_contacts = page("Contacts – " + account_label, "".join(contacts_body) or "<p>No accessible contacts found.</p>")
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("messages.html", html_messages.encode("utf-8"))
            zf.writestr("contacts.html", html_contacts.encode("utf-8"))
        zipped = zbuf.getvalue()
        payloads = [
            ("messages.html", html_messages.encode("utf-8"), "text/html; charset=utf-8"),
            ("contacts.html", html_contacts.encode("utf-8"), "text/html; charset=utf-8"),
            ("backup.zip", zipped, "application/zip"),
        ]
        async with SessionLocal() as db:
            run = await db.get(BackupRun, run_id)
            now = datetime.now(timezone.utc)
            for filename, payload, content_type in payloads:
                db.add(ArchiveFile(backup_id=run_id, account_id=account_id, filename=filename,
                    storage_path=f"neon://account-{account_id}/backup-{run_id}/{filename}",
                    content_data=payload, content_type=content_type, size_bytes=len(payload)))
            run.status = "completed"
            run.messages_count = message_count
            run.contacts_count = contact_count
            run.media_count = media_count
            run.archive_size = sum(len(item[1]) for item in payloads)
            run.completed_at = now
            account = await db.get(TelegramAccount, account_id)
            if account:
                account.last_backup_at = now
            await db.commit()
        log.info("Neon backup %s completed for account %s: %s messages", run_id, account_id, message_count)
    except Exception as exc:
        log.exception("Backup %s failed", run_id)
        if run_id is not None:
            async with SessionLocal() as db:
                run = await db.get(BackupRun, run_id)
                if run:
                    run.status = "failed"
                    run.error_message = type(exc).__name__ + ": " + str(exc)[:300]
                    run.completed_at = datetime.now(timezone.utc)
                    await db.commit()
    finally:
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass
        active_jobs.pop(account_id, None)

async def schedule_backup(account_id: int):
    current = active_jobs.get(account_id)
    if current and not current.done():
        return current
    task = asyncio.create_task(run_backup(account_id))
    active_jobs[account_id] = task
    return task
