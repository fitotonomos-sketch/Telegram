from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache

class Settings(BaseSettings):
    app_name: str = "ALPHA Telegram Backup"
    database_url: str
    admin_username: str
    admin_password: str
    jwt_secret: str
    session_encryption_key: str
    telegram_bot_token: str | None = None
    telegram_api_id: int | None = None
    telegram_api_hash: str | None = None
    telegram_owner_ids: str = ""
    supabase_url: str | None = None
    supabase_service_role_key: str | None = None
    supabase_storage_bucket: str = "alpha-telegram-archives"
    public_base_url: str = ""
    max_messages_per_dialog: int = 10000
    download_media: bool = False
    max_media_file_mb: int = 25
    backup_temp_dir: str = "/tmp/alpha-backups"
    log_level: str = "INFO"
    allowed_origins: str = ""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def owner_ids(self) -> set[int]:
        result = set()
        for item in self.telegram_owner_ids.split(","):
            item = item.strip()
            if item.isdigit():
                result.add(int(item))
        return result

    @property
    def cors_origins(self) -> list[str]:
        return [x.strip().rstrip("/") for x in self.allowed_origins.split(",") if x.strip()]

@lru_cache
def get_settings():
    return Settings()
