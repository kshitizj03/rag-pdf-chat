from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    site_origin: str = "http://localhost:3000"
    ip_salt: str = "dev"
    client_ip_header: str = ""  # empty means the socket address
    max_upload_mb: int = 20
    max_pages: int = 300
    max_passages: int = 3000  # per document, so that one upload can't fill the free database
    upload_ttl_hours: int = 24
    # daily upload limits, 0 means no limit
    uploads_per_visitor: int = 2
    uploads_per_ip: int = 4
    uploads_per_day: int = 10
    lease_seconds: int = 60
    max_attempts: int = 3
    pages_per_batch: int = 10
    pdf_timeout_seconds: int = 20
    embed_backend: Literal["local", "cloudflare"] = "local"
    cloudflare_base_url: str = "https://api.cloudflare.com/client/v4"
    cloudflare_account_id: str = ""
    cloudflare_api_token: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
