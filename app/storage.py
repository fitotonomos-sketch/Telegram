import httpx
from .config import get_settings
from .db import SessionLocal
from .repository import get_effective

class SupabaseStorage:
    def __init__(self):
        self.s = get_settings()

    async def credentials(self):
        async with SessionLocal() as db:
            url = await get_effective(db, "supabase_url", self.s.supabase_url)
            key = await get_effective(db, "supabase_service_role_key", self.s.supabase_service_role_key)
        if not url or not key:
            raise RuntimeError("Supabase Storage is not configured")
        return url.rstrip("/"), key

    async def configured(self):
        try:
            await self.credentials()
            return True
        except Exception:
            return False

    async def upload(self, path: str, data: bytes, content_type: str):
        base_url, service_key = await self.credentials()
        url = f"{base_url}/storage/v1/object/{self.s.supabase_storage_bucket}/{path}"
        headers = {
            "Authorization": f"Bearer {service_key}",
            "apikey": service_key,
            "Content-Type": content_type,
            "x-upsert": "true",
        }
        async with httpx.AsyncClient(timeout=180) as client:
            response = await client.post(url, content=data, headers=headers)
            response.raise_for_status()
        return path

    async def signed_url(self, path: str, expires: int = 300):
        base_url, service_key = await self.credentials()
        url = f"{base_url}/storage/v1/object/sign/{self.s.supabase_storage_bucket}/{path}"
        headers = {"Authorization": f"Bearer {service_key}", "apikey": service_key}
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(url, json={"expiresIn": expires}, headers=headers)
            response.raise_for_status()
            payload = response.json()
        signed = payload.get("signedURL") or payload.get("signedUrl")
        if not signed:
            raise RuntimeError("Supabase did not return a signed URL")
        if signed.startswith("/"):
            signed = base_url + "/storage/v1" + signed
        return signed
