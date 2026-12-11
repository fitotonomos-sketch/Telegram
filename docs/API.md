# API reference

All `/api/*` endpoints require `Authorization: Bearer <JWT>` except `/api/auth/login`.

## Authentication

### POST `/api/auth/login`
```json
{"username":"alpha","password":"..."}
```

Returns `{ "access_token": "...", "token_type": "bearer" }`.

## Configuration

- `GET /api/config/status` — returns configured flags only, never secrets.
- `PUT /api/config/telegram` — `{ "api_id": 12345, "api_hash": "..." }`
- `PUT /api/config/bot` — `{ "bot_token": "..." }`; bot polling is restarted.
- `PUT /api/config/supabase` — `{ "url": "...", "service_role_key": "..." }`
- `GET /api/system/health` — component health.

## Telegram accounts

- `GET /api/accounts`
- `DELETE /api/accounts/{account_id}`

## Backups

- `POST /api/backups` — `{ "account_id": 1 }` or `{ "all_accounts": true }`
- `GET /api/backups`
- `GET /api/backups/{backup_id}`

## Archives

- `GET /api/archives`
- `GET /api/archives/{archive_id}/download`

## Contacts and messages

- `GET /api/contacts?account_id=1`
- `GET /api/messages?account_id=1&q=hello&limit=50&offset=0`

These endpoints are intended for the private B12 dashboard. They return only data already imported into the archive database. The initial backup worker primarily produces HTML files; database indexing is intentionally limited in this MVP.
