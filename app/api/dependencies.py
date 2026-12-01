import secrets

from fastapi import Depends, HTTPException, Security, status
from fastapi.security import APIKeyHeader

from app.config import Settings, get_settings

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def require_api_key(
    supplied: str | None = Security(api_key_header), settings: Settings = Depends(get_settings)
) -> None:
    configured = settings.api_key.get_secret_value() if settings.api_key else None
    if not configured or supplied is None or not secrets.compare_digest(supplied, configured):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")

