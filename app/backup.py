import asyncio, html, io, logging, tempfile, zipfile
from datetime import datetime, timezone, timedelta
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import User
from sqlalchemy import select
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

def page(title, body):
    return ("<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'><title>" + esc(title) +
        "</title><style>body{font-family:Tahoma,Arial;background:#09121d;color:#e8f2fb;padding:22px;line-height:1.9}"
        "main{max-width:1100px;margin:auto}h1{color:#6bc8ff}h2{color:#9edbff;border-bottom:1px solid #24415a}"
        ".item{background:#132437;border:1px solid #25435c;border-radius:13px;padding:14px;margin:12px 0}"
        ".meta{color:#9db4c9;font-size:12px}.text{white-space:pre-wrap;overflow-wrap:anywhere}"
        ".attachment{color:#8ed4ff;background:#0d1d2c;border-radius:8px;padding:7px;margin-top:8px}</style>"
        "</head><body><main><h1>" + esc(title) + "</h1>" + body + "</main></body></html>")

def media_description(msg):
    if not msg.media:
        return ""
    f = getattr(msg, "file", None)
    kind = type(msg.media).__name__.replace("MessageMedia", "") or "Media"
    name = getattr(f, "name", None) if f else None
    mime = getattr(f, "mime_type", None) if f else None
    size = getattr(f, "size", None) if f else None
    return " · ".join(esc(x) for x in [kind, name, mime, (f"{size} bytes" if size else None)] if x) or "رسانه پیوست شده"

async def recover_interrupted_backups():
    async with SessionLocal() as db:
        rows = (await db.execute(select(BackupRun).where(BackupRun.status.in_(["running", "queued"])))).scalars().all()
        now = datetime.now(timezone.utc)
        for row in rows:
            row.status = "failed"
            row.error_message = "سرور هنگام اجرای بک‌آپ متوقف یا راه‌اندازی مجدد شده است؛ بک‌آپ را دوباره اجرا کنید."
            row.completed_at = now
        if rows:
            await db.commit()
            log.warning("Marked %s interrupted backups as failed", len(rows))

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
            raise RuntimeError("تنظیمات Telegram API کامل نیست.")
        client = TelegramClient(StringSession(decrypt_secret(encrypted_session)), int(api_id), api_hash)
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("نشست تلگرام دیگر مجاز نیست؛ حساب را دوباره متصل کنید.")

        message_count = contact_count = media_count = 0
        # Spool message HTML to disk after 2 MB instead of retaining a Python list of every message.
        with tempfile.SpooledTemporaryFile(max_size=2*1024*1024, mode="w+b") as mf:
            mf.write(("<!doctype html><html lang='fa' dir='rtl'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Messages</title><style>body{font-family:Tahoma,Arial;background:#09121d;color:#e8f2fb;padding:22px;line-height:1.8}"
                "main{max-width:1100px;margin:auto}h1{color:#6bc8ff}h2{color:#9edbff;border-bottom:1px solid #24415a}"
                ".item{background:#132437;border:1px solid #25435c;border-radius:12px;padding:12px;margin:10px 0}"
                ".meta{color:#9db4c9;font-size:12px}.text{white-space:pre-wrap;overflow-wrap:anywhere}"
                ".attachment{color:#8ed4ff;background:#0d1d2c;padding:7px;border-radius:8px;margin-top:7px}</style>"
                f"<main><h1>{esc('Messages – ' + account_label)}</h1>").encode("utf-8"))
            async for dialog in client.iter_dialogs():
                mf.write((f"<h2>{esc(dialog.name or 'Conversation')}</h2><div class='meta'>شناسه گفتگو: {esc(getattr(dialog.entity,'id',''))} · نوع: {esc(type(dialog.entity).__name__)}</div>").encode("utf-8"))
                async for msg in client.iter_messages(dialog.entity, limit=None, reverse=True):
                    sender = ""
                    try:
                        obj = await msg.get_sender()
                        sender = getattr(obj, "first_name", None) or getattr(obj, "title", "") or ""
                        last = getattr(obj, "last_name", None)
                        if last: sender = (sender + " " + last).strip()
                    except Exception:
                        pass
                    attachment = media_description(msg)
                    if attachment: media_count += 1
                    chunk = (f"<div class='item'><div class='meta'>{esc(sender)} · {esc(msg.date.isoformat() if msg.date else '')} · #{msg.id}</div>"
                        f"<div class='text'>{esc(msg.message or '')}</div>" +
                        (f"<div class='attachment'>📎 {attachment} · فایل رسانه‌ای دانلود نشده است.</div>" if attachment else "") + "</div>")
                    mf.write(chunk.encode("utf-8"))
                    message_count += 1
                    if message_count % 250 == 0:
                        async with SessionLocal() as pd:
                            pr = await pd.get(BackupRun, run_id)
                            if pr:
                                pr.messages_count = message_count
                                pr.media_count = media_count
                                await pd.commit()
            mf.write(b"</main></html>")
            mf.seek(0)
            html_messages = mf.read()

        contact_parts = []
        contacts = await client.get_contacts()
        for user in contacts.users:
            if isinstance(user, User):
                name = " ".join(x for x in [user.first_name, user.last_name] if x)
                contact_parts.append(f"<div class='item'><strong>{esc(name)}</strong><div class='meta'>ID: {user.id} · Username: @{esc(user.username or '')}</div></div>")
                contact_count += 1
        html_contacts = page("Contacts – " + account_label, "".join(contact_parts) or "<p>مخاطبی پیدا نشد.</p>").encode("utf-8")

        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("messages.html", html_messages)
            zf.writestr("contacts.html", html_contacts)
        zipped = zbuf.getvalue()
        payloads = [("messages.html", html_messages, "text/html; charset=utf-8"),
                    ("contacts.html", html_contacts, "text/html; charset=utf-8"),
                    ("backup.zip", zipped, "application/zip")]
        async with SessionLocal() as db:
            run = await db.get(BackupRun, run_id)
            now = datetime.now(timezone.utc)
            for filename, payload, ctype in payloads:
                db.add(ArchiveFile(backup_id=run_id, account_id=account_id, filename=filename,
                    storage_path=f"neon://account-{account_id}/backup-{run_id}/{filename}",
                    content_data=payload, content_type=ctype, size_bytes=len(payload)))
            run.status = "completed"
            run.messages_count = message_count
            run.contacts_count = contact_count
            run.media_count = media_count
            run.archive_size = sum(len(x[1]) for x in payloads)
            run.completed_at = now
            account = await db.get(TelegramAccount, account_id)
            if account: account.last_backup_at = now
            await db.commit()
        log.info("Neon backup %s completed for account %s: %s messages", run_id, account_id, message_count)
    except Exception as exc:
        log.exception("Backup %s failed", run_id)
        if run_id is not None:
            async with SessionLocal() as db:
                run = await db.get(BackupRun, run_id)
                if run:
                    run.status = "failed"
                    run.error_message = type(exc).__name__ + ": " + str(exc)[:500]
                    run.completed_at = datetime.now(timezone.utc)
                    await db.commit()
    finally:
        if client:
            try: await client.disconnect()
            except Exception: pass
        active_jobs.pop(account_id, None)

async def schedule_backup(account_id: int):
    current = active_jobs.get(account_id)
    if current and not current.done(): return current
    task = asyncio.create_task(run_backup(account_id), name=f"telegram-backup-{account_id}")
    active_jobs[account_id] = task
    return task

async def schedule_due_backups(max_age_hours: int = 24):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    async with SessionLocal() as db:
        accounts = (await db.execute(select(TelegramAccount).where(TelegramAccount.connected == True))).scalars().all()
        due = [a.id for a in accounts if not a.last_backup_at or a.last_backup_at < cutoff]
    for account_id in due:
        await schedule_backup(account_id)
    if due: log.info("Scheduled automatic backups for %s connected accounts", len(due))
