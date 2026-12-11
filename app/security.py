import hashlib, hmac, time, jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from .config import get_settings

settings = get_settings()
bearer = HTTPBearer(auto_error=False)

def password_matches(candidate: str) -> bool:
    # Constant-time comparison; Render environment variable stores the admin password.
    return hmac.compare_digest(candidate.encode(), settings.admin_password.encode())

def create_token(subject: str = "alpha-admin") -> str:
    now = int(time.time())
    return jwt.encode({"sub": subject, "iat": now, "exp": now + 60 * 60 * 8}, settings.jwt_secret, algorithm="HS256")

async def require_admin(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    if not credentials:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        payload = jwt.decode(credentials.credentials, settings.jwt_secret, algorithms=["HS256"])
        if payload.get("sub") != "alpha-admin":
            raise ValueError("Invalid subject")
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return True

def encrypt_secret(value: str) -> str:
    return Fernet(settings.session_encryption_key.encode()).encrypt(value.encode()).decode()

def decrypt_secret(value: str) -> str:
    try:
        return Fernet(settings.session_encryption_key.encode()).decrypt(value.encode()).decode()
    except InvalidToken:
        raise RuntimeError("Cannot decrypt stored secret. Check SESSION_ENCRYPTION_KEY.")
