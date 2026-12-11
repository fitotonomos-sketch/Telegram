# ALPHA Telegram Backup

Private, single-owner Telegram archive backend for Render. It provides:
- FastAPI backend for the future B12 dashboard
- Aiogram bot for account connection only
- Telethon MTProto sessions (one independent session per account)
- On-demand HTML and ZIP exports for accessible conversations and contacts
- Supabase Storage integration for private archive storage
- PostgreSQL persistence and encrypted Telegram sessions
- JWT-protected administrator API

## Important security notes

1. This project is intended only for accounts you own or are explicitly authorized to archive.
2. Telegram bot private chats are **not end-to-end encrypted Secret Chats**. If you enter Telegram login codes or 2FA passwords into the bot chat, they pass through Telegram's Bot API and your bot server. This is less private than completing authorization locally. The bot asks for explicit consent and attempts to delete sensitive messages, but deletion is best-effort and does not undo delivery to Telegram's infrastructure.
3. Never share `.env`, API Hash, bot token, database credentials, encryption keys, or exported archives.
4. Keep `SESSION_ENCRYPTION_KEY` backed up securely. Losing it makes encrypted sessions unrecoverable. Rotating it requires re-encrypting all sessions first.
5. The Supabase bucket must be private. The service-role key is backend-only.
6. Render's local filesystem is ephemeral. Archives are uploaded to Supabase Storage; temporary working files are deleted after each job.
7. Secret Chats, deleted messages, inaccessible media, and data unavailable to the logged-in Telegram account cannot be guaranteed or exported.

## 1. Prepare Supabase

- Create a PostgreSQL database (Supabase project database).
- Create a **private** Storage bucket named `alpha-telegram-archives` (or change `SUPABASE_STORAGE_BUCKET`).
- Copy the database connection string. For SQLAlchemy async use `postgresql+asyncpg://...`. If Supabase gives `postgresql://`, change the prefix to `postgresql+asyncpg://`.
- Copy Project URL and service-role key into Render environment variables. Never put service-role credentials in B12/frontend code.

## 2. Generate secrets

Generate a Fernet key locally:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Generate a JWT secret:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Set these in Render. Set a strong `ADMIN_PASSWORD`.

## 3. Find your Telegram numeric user ID

Use a trusted Telegram ID utility or a small personal bot to identify your own numeric Telegram user ID. Put it in `TELEGRAM_OWNER_IDS`. This is the allowlist for the connection bot. Multiple IDs can be comma-separated, but keep this single-owner deployment to your own ID.

## 4. Deploy to Render

1. Upload this folder to a private GitHub repository.
2. Create a Render Web Service from the repository. Docker runtime is detected automatically.
3. Add all required environment variables from `.env.example`.
4. Deploy.
5. Open `https://YOUR-SERVICE.onrender.com/health`.
6. Open `/docs` only while configuring/testing; disable public docs in production if desired.

The service runs the API and bot polling process in one Render web service. Use a paid always-on instance for reliable bot operation. Free instances can sleep and are unsuitable for continuous bot polling.

## 5. Initial configuration

The bot starts with `TELEGRAM_BOT_TOKEN`. API ID and API Hash can be supplied through environment variables initially. They can later be updated through the authenticated dashboard API (`PUT /api/config/telegram`); the bot token can be updated with `PUT /api/config/bot`, which restarts bot polling.

The administrator API login is:

`POST /api/auth/login`

JSON body:

```json
{"username":"alpha","password":"your-password"}
```

Use the returned bearer token for all `/api/*` routes.

## 6. Bot connection flow

- Owner sends `/start`.
- Bot explains the security limitation of entering codes in a normal bot chat.
- Owner must explicitly accept.
- Owner submits phone number, login code, and (if required) 2FA password.
- Bot attempts to delete the sensitive user messages after receiving them.
- Successful MTProto StringSession is encrypted and saved in PostgreSQL.
- Bot sends only a generic success/failure confirmation; it does not display chats, contacts, messages, backup controls, or account data.

The bot only accepts updates from `TELEGRAM_OWNER_IDS`.

## 7. Backup API

- `POST /api/backups` with `{"account_id": 1}` for one account
- `POST /api/backups` with `{"all_accounts": true}` for all connected accounts
- `GET /api/backups` for history
- `GET /api/archives` for archive metadata
- `GET /api/archives/{archive_id}/download` for a short-lived signed download URL
- `GET /api/accounts` for connected account metadata
- `DELETE /api/accounts/{account_id}` to revoke/remove an account

A backup produces:
- `messages.html`
- `contacts.html`
- `backup.zip` containing the HTML exports and optionally downloaded media

The initial implementation uses a configurable per-dialog message cap. It is not a guaranteed full-history mirror. Set `MAX_MESSAGES_PER_DIALOG` according to runtime, storage, and Telegram rate limits.

## 8. B12 integration

The B12 website should call this backend over HTTPS:
- Configure the backend base URL in B12.
- Authenticate with `/api/auth/login`.
- Keep the admin bearer token in a secure server-side session, not localStorage or public frontend constants.
- Use the API endpoints listed in `docs/API.md`.
- Never expose the Supabase service-role key, Telegram API Hash, bot token, or encryption key to the browser.

CORS is intentionally restricted. Set `ALLOWED_ORIGINS` in Render to your exact website origin(s), comma-separated, before browser-based integration.

## Limitations

- This is a deployable MVP foundation, not a Telegram official export replacement.
- Telegram API rate limits may delay or interrupt large exports.
- Media download is disabled by default; enable only if you have sufficient storage and understand the size implications.
- Only information accessible to the authorized Telegram account can be exported.
- Session revocation/deletion should also be followed by revoking the session from Telegram's active sessions if you suspect compromise.
