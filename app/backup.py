import asyncio
import html
import io
import logging
import tempfile
import zipfile
from datetime import datetime, timezone, timedelta

from telethon import TelegramClient, functions
from telethon.sessions import StringSession
from telethon.tl.types import User, Chat, Channel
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


def html_page(title, body):
    return ("<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{esc(title)}</title><style>"
            "body{font-family:Tahoma,Arial;background:#06110d;color:#d9fbe9;padding:20px;line-height:1.9}"
            "main{max-width:1100px;margin:auto}h1{color:#55ff9a}h2{color:#7dffb1;border-bottom:1px solid #1d5b3c;padding-bottom:7px}"
            ".item{background:#0b1c14;border:1px solid #174b31;border-radius:12px;padding:12px;margin:10px 0}"
            ".meta{color:#85b99a;font-size:11px}.text{white-space:pre-wrap;overflow-wrap:anywhere}"
            ".attachment{color:#70ffac;background:#08170f;border:1px solid #174b31;padding:7px;border-radius:8px;margin-top:7px}"
            f"</style></head><body><main><h1>▸ {esc(title)}</h1>{body}</main></body></html>")


def media_description(msg):
    if not msg.media:
        return ""
    f = getattr(msg, "file", None)
    kind = type(msg.media).__name__.replace("MessageMedia", "") or "Media"
    name = getattr(f, "name", None) if f else None
    mime = getattr(f, "mime_type", None) if f else None
    size = getattr(f, "size", None) if f else None
    parts = [kind, name, mime, f"{size} bytes" if size else None]
    return " · ".join(esc(x) for x in parts if x) or "رسانه پیوست شده"


def dialog_backup_mode(entity):
    """Broadcast channels and non-group channels are skipped; groups keep latest 20."""
    if isinstance(entity, Channel):
        if bool(getattr(entity, "broadcast", False)):
            return "skip"
        if bool(getattr(entity, "megagroup", False)):
            return "group20"
        return "skip"
    if isinstance(entity, Chat):
        return "group20"
    return "all"


async def recover_interrupted_backups():
    async with SessionLocal() as db:
        rows = (await db.execute(select(BackupRun).where(
            BackupRun.status.in_(["running", "queued"])
        ))).scalars().all()
        now = datetime.now(timezone.utc)
        for row in rows:
            row.status = "failed"
            row.error_message = "اجرای بک‌آپ با راه‌اندازی مجدد سرور قطع شد؛ برای تلاش مجدد بک‌آپ جدید بسازید."
            row.completed_at = now
        if rows:
            await db.commit()
            log.warning("Marked %s interrupted backup jobs as failed", len(rows))


async def _as_async_iter(items):
    for item in items:
        yield item


async def run_backup(account_id: int):
    run_id = None
    client = None
    try:
        async with SessionLocal() as db:
            account = await db.get(TelegramAccount, account_id)
            if not account or not account.connected:
                raise RuntimeError("حساب پیدا نشد یا اتصال آن غیرفعال است.")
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
            raise RuntimeError("تنظیمات Telegram API ناقص است.")
        client = TelegramClient(StringSession(decrypt_secret(encrypted_session)), int(api_id), api_hash)
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("نشست تلگرام معتبر نیست؛ حساب را دوباره متصل کنید.")

        message_count = contact_count = media_count = skipped_channels = 0
        with tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b") as mf:
            mf.write(("<!doctype html><html lang='fa' dir='rtl'><meta charset='utf-8'>"
                      "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                      "<title>ALPHA Telegram Backup</title><style>"
                      "body{font-family:Tahoma,Arial;background:#06110d;color:#d9fbe9;padding:20px;line-height:1.8}"
                      "main{max-width:1100px;margin:auto}h1{color:#55ff9a}h2{color:#7dffb1;border-bottom:1px solid #1d5b3c;padding-bottom:7px}"
                      ".item{background:#0b1c14;border:1px solid #174b31;border-radius:12px;padding:12px;margin:10px 0}"
                      ".meta{color:#85b99a;font-size:11px}.text{white-space:pre-wrap;overflow-wrap:anywhere}"
                      ".attachment{color:#70ffac;background:#08170f;border:1px solid #174b31;padding:7px;border-radius:8px;margin-top:7px}"
                      "</style><main><h1>ALPHA // Messages — " + esc(account_label) + "</h1>"
                      "<p class='meta'>کانال‌ها حذف شده‌اند؛ از هر گروه فقط ۲۰ پیام آخر ثبت می‌شود.</p>").encode("utf-8"))

            async for dialog in client.iter_dialogs():
                entity = dialog.entity
                mode = dialog_backup_mode(entity)
                if mode == "skip":
                    skipped_channels += 1
                    continue
                mf.write((f"<h2>{esc(dialog.name or 'Conversation')}</h2>"
                          f"<div class='meta'>شناسه گفتگو: {esc(getattr(entity, 'id', ''))} · "
                          f"{'۲۰ پیام آخر گروه' if mode == 'group20' else 'گفتگوی خصوصی'}</div>").encode("utf-8"))
                if mode == "group20":
                    recent = [m async for m in client.iter_messages(entity, limit=20)]
                    message_iter = _as_async_iter(reversed(recent))
                else:
                    message_iter = client.iter_messages(entity, limit=None, reverse=True)
                async for msg in message_iter:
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
                    chunk = (f"<div class='item'><div class='meta'>{esc(sender)} · "
                             f"{esc(msg.date.isoformat() if msg.date else '')} · #{msg.id}</div>"
                             f"<div class='text'>{esc(msg.message or '')}</div>" +
                             (f"<div class='attachment'>▣ {attachment} · فایل رسانه‌ای دانلود نشده است.</div>" if attachment else "") +
                             "</div>")
                    mf.write(chunk.encode("utf-8"))
                    message_count += 1
                async with SessionLocal() as progress_db:
                    progress = await progress_db.get(BackupRun, run_id)
                    if progress:
                        progress.messages_count = message_count
                        progress.media_count = media_count
                        await progress_db.commit()

            mf.write(b"</main></html>")
            mf.seek(0)
            html_messages = mf.read()

        # Telethon 1.40 has no TelegramClient.get_contacts(); use its Contacts API request.
        contacts_result = await client(functions.contacts.GetContactsRequest(hash=0))
        contact_parts = []
        for user in contacts_result.users:
            if isinstance(user, User):
                name = " ".join(x for x in [user.first_name, user.last_name] if x)
                username = ("@" + user.username) if user.username else "بدون نام کاربری"
                contact_parts.append(f"<div class='item'><strong>{esc(name or 'بدون نام')}</strong>"
                                     f"<div class='meta'>شناسه: {user.id} · {esc(username)}</div></div>")
                contact_count += 1
        html_contacts = html_page("ALPHA // Contacts — " + account_label,
                                  "".join(contact_parts) or "<p>مخاطبی پیدا نشد.</p>").encode("utf-8")

        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("messages.html", html_messages)
            zf.writestr("contacts.html", html_contacts)
            zf.writestr("README.txt", f"Account: {account_label}\nMessages: {message_count}\nContacts: {contact_count}\n"
                        f"Skipped channels: {skipped_channels}\nGroups limited to last 20 messages each.\n"
                        "Media files were not downloaded; only metadata is included.\n")
        zipped = zip_buffer.getvalue()
        payloads = [("messages.html", html_messages, "text/html; charset=utf-8"),
                    ("contacts.html", html_contacts, "text/html; charset=utf-8"),
                    ("backup.zip", zipped, "application/zip")]
        async with SessionLocal() as db:
            run = await db.get(BackupRun, run_id)
            account = await db.get(TelegramAccount, account_id)
            if not run:
                raise RuntimeError("رکورد اجرای بک‌آپ در دیتابیس پیدا نشد.")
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
            run.error_message = None
            run.completed_at = now
            if account:
                account.last_backup_at = now
            await db.commit()
        log.info("Backup %s completed: messages=%s contacts=%s media=%s skipped_channels=%s",
                 run_id, message_count, contact_count, media_count, skipped_channels)
    except Exception as exc:
        log.exception("Backup %s failed for account %s", run_id, account_id)
        if run_id is not None:
            try:
                async with SessionLocal() as db:
                    run = await db.get(BackupRun, run_id)
                    if run:
                        run.status = "failed"
                        run.error_message = f"{type(exc).__name__}: {str(exc)[:700]}"
                        run.completed_at = datetime.now(timezone.utc)
                        await db.commit()
            except Exception:
                log.exception("Could not persist failed backup status for run %s", run_id)
    finally:
        if client:
            try:
                await client.disconnect()
            except Exception:
                log.exception("Telegram disconnect failed for account %s", account_id)
        active_jobs.pop(account_id, None)


async def schedule_backup(account_id: int):
    current = active_jobs.get(account_id)
    if current and not current.done():
        return current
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
    if due:
        log.info("Scheduled automatic backups for %s connected accounts", len(due))
