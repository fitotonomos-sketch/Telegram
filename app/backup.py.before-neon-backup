import asyncio, html, logging, os, shutil, tempfile, zipfile
from pathlib import Path
from datetime import datetime, timezone
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import User
from sqlalchemy import select
from .config import get_settings
from .db import SessionLocal
from .models import TelegramAccount, BackupRun, ArchiveFile
from .security import decrypt_secret
from .repository import get_effective
from .storage import SupabaseStorage

log = logging.getLogger(__name__)
settings = get_settings()
storage = SupabaseStorage()
active_jobs: dict[int, asyncio.Task] = {}

def esc(value):
    return html.escape(str(value or ""), quote=True)

def page(title: str, body: str) -> str:
    return f'''<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<style>
body{{font-family:Tahoma,Arial,sans-serif;background:#101319;color:#e8edf5;margin:0;padding:24px;line-height:1.8}}
main{{max-width:1100px;margin:auto}}h1{{color:#d7b875}}.item{{background:#1b222d;border:1px solid #303a49;border-radius:12px;padding:14px;margin:12px 0}}
.meta{{color:#aab6c6;font-size:12px}}.text{{white-space:pre-wrap;overflow-wrap:anywhere}}a{{color:#e4c47d}}
</style><main><h1>{esc(title)}</h1>{body}</main></html>'''

async def run_backup(account_id: int):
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
        phone = account.phone
        api_id = await get_effective(db, "telegram_api_id", str(settings.telegram_api_id or ""))
        api_hash = await get_effective(db, "telegram_api_hash", settings.telegram_api_hash or "")
    workdir = Path(tempfile.mkdtemp(prefix="alpha-backup-", dir=settings.backup_temp_dir if Path(settings.backup_temp_dir).exists() else None))
    messages_body = []
    contacts_body = []
    message_count = contact_count = media_count = 0
    client = None
    try:
        if not api_id or not api_hash:
            raise RuntimeError("Telegram API configuration is missing")
        client = TelegramClient(StringSession(decrypt_secret(encrypted_session)), int(api_id), api_hash)
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("Telegram session is no longer authorized")
        me = await client.get_me()
        async for dialog in client.iter_dialogs():
            title = dialog.name or "Conversation"
            messages_body.append(f"<h2>{esc(title)}</h2>")
            count = 0
            async for msg in client.iter_messages(dialog.entity, limit=settings.max_messages_per_dialog, reverse=True):
                sender = ""
                try:
                    sender_obj = await msg.get_sender()
                    sender = getattr(sender_obj, "first_name", None) or getattr(sender_obj, "title", "") or ""
                except Exception:
                    pass
                content = msg.message or ""
                media_html = ""
                if settings.download_media and msg.media:
                    try:
                        max_bytes = settings.max_media_file_mb * 1024 * 1024
                        if getattr(msg, "file", None) and msg.file.size and msg.file.size <= max_bytes:
                            media_dir = workdir / "media"
                            media_dir.mkdir(exist_ok=True)
                            saved = await msg.download_media(file=str(media_dir))
                            if saved:
                                rel = Path(saved).relative_to(workdir).as_posix()
                                media_html = f'<p><a href="{esc(rel)}">Open attachment</a></p>'
                                media_count += 1
                    except Exception:
                        pass
                date_text = msg.date.isoformat() if msg.date else ""
                messages_body.append(
                    f'<div class="item"><div class="meta">{esc(sender)} · {esc(date_text)} · #{msg.id}</div>'
                    f'<div class="text">{esc(content)}</div>{media_html}</div>'
                )
                count += 1
            message_count += count
        contacts = await client.get_contacts()
        for user in contacts.users:
            if isinstance(user, User):
                name = " ".join(x for x in [user.first_name, user.last_name] if x)
                contacts_body.append(
                    f'<div class="item"><strong>{esc(name)}</strong>'
                    f'<div class="meta">ID: {user.id} · Username: @{esc(user.username or "")}</div></div>'
                )
                contact_count += 1
        messages_html = page(f"Messages – {account_label}", "".join(messages_body) or "<p>No accessible messages found.</p>")
        contacts_html = page(f"Contacts – {account_label}", "".join(contacts_body) or "<p>No accessible contacts found.</p>")
        (workdir / "messages.html").write_text(messages_html, encoding="utf-8")
        (workdir / "contacts.html").write_text(contacts_html, encoding="utf-8")
        zip_path = workdir / "backup.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(workdir / "messages.html", "messages.html")
            zf.write(workdir / "contacts.html", "contacts.html")
            media_dir = workdir / "media"
            if media_dir.exists():
                for p in media_dir.rglob("*"):
                    if p.is_file():
                        zf.write(p, p.relative_to(workdir).as_posix())
        zip_bytes = zip_path.read_bytes()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        base = f"account-{account_id}/backup-{run_id}-{stamp}"
        html_path = f"{base}/messages.html"
        contacts_path = f"{base}/contacts.html"
        zip_storage_path = f"{base}/backup.zip"
        await storage.upload(html_path, (workdir / "messages.html").read_bytes(), "text/html; charset=utf-8")
        await storage.upload(contacts_path, (workdir / "contacts.html").read_bytes(), "text/html; charset=utf-8")
        await storage.upload(zip_storage_path, zip_bytes, "application/zip")
        async with SessionLocal() as db:
            run = await db.get(BackupRun, run_id)
            run.status = "completed"
            run.messages_count = message_count
            run.contacts_count = contact_count
            run.media_count = media_count
            run.archive_size = len(zip_bytes)
            run.completed_at = datetime.now(timezone.utc)
            db.add_all([
                ArchiveFile(backup_id=run_id, account_id=account_id, filename="messages.html", storage_path=html_path, content_type="text/html", size_bytes=(workdir / "messages.html").stat().st_size),
                ArchiveFile(backup_id=run_id, account_id=account_id, filename="contacts.html", storage_path=contacts_path, content_type="text/html", size_bytes=(workdir / "contacts.html").stat().st_size),
                ArchiveFile(backup_id=run_id, account_id=account_id, filename="backup.zip", storage_path=zip_storage_path, content_type="application/zip", size_bytes=len(zip_bytes)),
            ])
            account = await db.get(TelegramAccount, account_id)
            account.last_backup_at = datetime.now(timezone.utc)
            await db.commit()
    except Exception as exc:
        log.exception("Backup %s failed", run_id)
        async with SessionLocal() as db:
            run = await db.get(BackupRun, run_id)
            if run:
                run.status = "failed"
                run.error_message = type(exc).__name__ + ": " + str(exc)[:300]
                run.completed_at = datetime.now(timezone.utc)
                await db.commit()
    finally:
        if client:
            try: await client.disconnect()
            except Exception: pass
        shutil.rmtree(workdir, ignore_errors=True)
        active_jobs.pop(run_id, None)

async def schedule_backup(account_id: int):
    task = asyncio.create_task(run_backup(account_id))
    # Task is tracked by run ID after the database row is created by the coroutine.
    return task
