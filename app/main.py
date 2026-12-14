import asyncio, logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession
from .config import get_settings
from .db import init_db, get_db, SessionLocal
from .models import TelegramAccount, BackupRun, ArchiveFile, ActivityLog
from .security import require_admin, password_matches, create_token, encrypt_secret
from .repository import get_effective, set_setting
from .telegram_bot import BotManager
from .backup import run_backup, schedule_backup, recover_interrupted_backups, schedule_due_backups
from .web_client import router as web_client_router

settings = get_settings()
logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
bot_manager = BotManager()

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await recover_interrupted_backups()
    async with SessionLocal() as db:
        token = await get_effective(db, "telegram_bot_token", settings.telegram_bot_token)
    if token:
        await bot_manager.start(token)
    asyncio.create_task(schedule_due_backups())
    yield
    await bot_manager.stop()

app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan, docs_url="/docs")
app.mount("/static", StaticFiles(directory="web/static"), name="static")
app.include_router(web_client_router)
if settings.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins,
                       allow_credentials=True, allow_methods=["GET","POST","PUT","DELETE"],
                       allow_headers=["Authorization","Content-Type"])

class LoginBody(BaseModel):
    username: str
    password: str

class TelegramConfig(BaseModel):
    api_id: int = Field(gt=0)
    api_hash: str = Field(min_length=10, max_length=200)

class BotConfig(BaseModel):
    bot_token: str = Field(min_length=20, max_length=300)

class BackupRequest(BaseModel):
    account_id: int | None = None
    all_accounts: bool = False

@app.get("/")
async def root():
    return FileResponse("web/index.html")

@app.get("/health")
async def health():
    return {"status": "ok", "time": datetime.now(timezone.utc).isoformat()}

@app.post("/api/auth/login")
async def login(body: LoginBody):
    if body.username != settings.admin_username or not password_matches(body.password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    return {"access_token": create_token(), "token_type": "bearer", "expires_in": 28800}

@app.get("/api/config/status", dependencies=[Depends(require_admin)])
async def config_status(db: AsyncSession = Depends(get_db)):
    keys = ["telegram_api_id", "telegram_api_hash", "telegram_bot_token"]
    values = {}
    for key in keys:
        env_map = {
            "telegram_api_id": settings.telegram_api_id,
            "telegram_api_hash": settings.telegram_api_hash,
            "telegram_bot_token": settings.telegram_bot_token,
        }
        value = await get_effective(db, key, str(env_map[key]) if env_map[key] is not None else None)
        values[key] = bool(value)
    return {"configured": values}

@app.put("/api/config/telegram", dependencies=[Depends(require_admin)])
async def update_telegram_config(body: TelegramConfig, db: AsyncSession = Depends(get_db)):
    await set_setting(db, "telegram_api_id", str(body.api_id))
    await set_setting(db, "telegram_api_hash", body.api_hash)
    return {"success": True, "message": "Telegram API settings saved."}

@app.put("/api/config/bot", dependencies=[Depends(require_admin)])
async def update_bot_config(body: BotConfig, db: AsyncSession = Depends(get_db)):
    await set_setting(db, "telegram_bot_token", body.bot_token)
    await bot_manager.start(body.bot_token)
    return {"success": True, "message": "Bot token updated and polling restarted."}

@app.get("/api/system/health", dependencies=[Depends(require_admin)])
async def system_health(db: AsyncSession = Depends(get_db)):
    api_id = await get_effective(db, "telegram_api_id", str(settings.telegram_api_id or ""))
    api_hash = await get_effective(db, "telegram_api_hash", settings.telegram_api_hash or "")
    bot_token = await get_effective(db, "telegram_bot_token", settings.telegram_bot_token or "")
    return {
        "api": "online",
        "telegram_api_configured": bool(api_id and api_hash),
        "bot_configured": bool(bot_token),
        "bot_polling": bool(bot_manager.task and not bot_manager.task.done()),
        "database": "connected"
    }

@app.get("/api/accounts", dependencies=[Depends(require_admin)])
async def accounts(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(TelegramAccount).order_by(desc(TelegramAccount.created_at)))).scalars().all()
    return [{
        "id": a.id, "telegram_user_id": a.telegram_user_id, "phone": a.phone,
        "display_name": a.display_name, "username": a.username, "connected": a.connected,
        "created_at": a.created_at, "last_backup_at": a.last_backup_at
    } for a in rows]

@app.delete("/api/accounts/{account_id}", dependencies=[Depends(require_admin)])
async def delete_account(account_id: int, db: AsyncSession = Depends(get_db)):
    account = await db.get(TelegramAccount, account_id)
    if not account:
        raise HTTPException(404, "Account not found")
    account.connected = False
    account.encrypted_session = ""
    await db.commit()
    return {"success": True, "archives_preserved": True}

@app.post("/api/backups", dependencies=[Depends(require_admin)])
async def create_backup(body: BackupRequest, db: AsyncSession = Depends(get_db)):
    if body.all_accounts:
        ids = (await db.execute(select(TelegramAccount.id).where(TelegramAccount.connected == True))).scalars().all()
    elif body.account_id:
        account = await db.get(TelegramAccount, body.account_id)
        if not account or not account.connected:
            raise HTTPException(404, "Connected account not found")
        ids = [account.id]
    else:
        raise HTTPException(400, "Provide account_id or all_accounts=true")
    if not ids:
        raise HTTPException(400, "No connected accounts")
    tasks = []
    for account_id in ids:
        task = await schedule_backup(account_id)
        tasks.append(task)
    return {"success": True, "queued_accounts": ids, "message": "Backup jobs accepted."}

@app.get("/api/backups", dependencies=[Depends(require_admin)])
async def backup_history(db: AsyncSession = Depends(get_db), limit: int = 100):
    rows = (await db.execute(select(BackupRun).order_by(desc(BackupRun.created_at)).limit(min(limit, 500)))).scalars().all()
    return [{
        "id": r.id, "account_id": r.account_id, "status": r.status,
        "messages_count": r.messages_count, "contacts_count": r.contacts_count,
        "media_count": r.media_count, "archive_size": r.archive_size,
        "error_message": r.error_message, "created_at": r.created_at,
        "started_at": r.started_at, "completed_at": r.completed_at
    } for r in rows]

@app.delete("/api/backups/{backup_id}", dependencies=[Depends(require_admin)])
async def delete_backup(backup_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.get(BackupRun, backup_id)
    if not row:
        raise HTTPException(404, "Backup not found")
    if row.status in ("running", "queued"):
        raise HTTPException(409, "Cannot delete a backup while it is running.")
    files = (await db.execute(select(ArchiveFile).where(ArchiveFile.backup_id == backup_id))).scalars().all()
    for item in files:
        await db.delete(item)
    await db.delete(row)
    await db.commit()
    return {"success": True, "deleted_backup_id": backup_id, "deleted_files": len(files)}

@app.delete("/api/archives/{archive_id}", dependencies=[Depends(require_admin)])
async def delete_archive(archive_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.get(ArchiveFile, archive_id)
    if not row:
        raise HTTPException(404, "Archive not found")
    await db.delete(row)
    await db.commit()
    return {"success": True, "deleted_archive_id": archive_id}

@app.get("/api/backups/{backup_id}", dependencies=[Depends(require_admin)])
async def backup_detail(backup_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.get(BackupRun, backup_id)
    if not row:
        raise HTTPException(404, "Backup not found")
    return {"id": row.id, "account_id": row.account_id, "status": row.status,
            "messages_count": row.messages_count, "contacts_count": row.contacts_count,
            "media_count": row.media_count, "archive_size": row.archive_size,
            "error_message": row.error_message, "created_at": row.created_at,
            "completed_at": row.completed_at}

@app.get("/api/archives", dependencies=[Depends(require_admin)])
async def archives(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(
        select(ArchiveFile)
        .where(ArchiveFile.filename.in_(["messages.html", "contacts.html"]))
        .order_by(desc(ArchiveFile.created_at))
        .limit(500)
    )).scalars().all()
    return [{"id": a.id, "backup_id": a.backup_id, "account_id": a.account_id,
             "filename": a.filename, "content_type": a.content_type,
             "size_bytes": a.size_bytes, "created_at": a.created_at} for a in rows]

@app.get("/api/archives/{archive_id}/download", dependencies=[Depends(require_admin)])
async def archive_download(archive_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.get(ArchiveFile, archive_id)
    if not row:
        raise HTTPException(404, "Archive not found")
    if not row.filename.lower().endswith(".html") or not row.content_type.startswith("text/html"):
        raise HTTPException(404, "HTML archive not found")
    if row.content_data is None:
        raise HTTPException(410, "Legacy archive bytes are not in Neon. New backups are Neon-only.")
    headers = {"Content-Disposition": 'attachment; filename="' + row.filename + '"'}
    return StreamingResponse(iter([bytes(row.content_data)]), media_type=row.content_type, headers=headers)

@app.get("/api/contacts", dependencies=[Depends(require_admin)])
async def contacts(account_id: int, db: AsyncSession = Depends(get_db)):
    # Contacts are exported into HTML in this MVP; this endpoint points the dashboard to the archive.
    rows = (await db.execute(select(ArchiveFile).where(
        ArchiveFile.account_id == account_id, ArchiveFile.filename == "contacts.html"
    ).order_by(desc(ArchiveFile.created_at)).limit(1))).scalars().all()
    if not rows:
        return {"items": [], "archive_available": False}
    return {"items": [], "archive_available": True, "archive_id": rows[0].id}

@app.get("/api/messages", dependencies=[Depends(require_admin)])
async def messages(account_id: int, db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(ArchiveFile).where(
        ArchiveFile.account_id == account_id, ArchiveFile.filename == "messages.html"
    ).order_by(desc(ArchiveFile.created_at)).limit(1))).scalars().all()
    if not rows:
        return {"items": [], "archive_available": False}
    return {"items": [], "archive_available": True, "archive_id": rows[0].id}
