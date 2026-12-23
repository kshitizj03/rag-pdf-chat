from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # compose passes a value that isn't set as an empty one
    model_config = SettingsConfigDict(env_ignore_empty=True)

    database_url: str
    site_origin: str = "http://localhost:3000"
    ip_salt: str = "dev"
    client_ip_header: str = ""  # empty means the socket address
    max_upload_mb: int = 20
    max_pages: int = 300
    # per document, so that a few uploads can't fill the free database or use up the day's models
    max_passages: int = 1000
    upload_ttl_hours: int = 24
    # daily limits, 0 means no limit
    visitors_per_ip: int = 50  # no site-wide one: a single person could use it up for everyone
    uploads_per_visitor: int = 2
    uploads_per_ip: int = 4
    uploads_per_day: int = 10
    questions_per_visitor: int = 20
    questions_per_ip: int = 40
    model_calls_per_day: int = 100  # the whole site, a follow-up question takes two
    # page images, which are most of what leaves the site. A cached one in the browser isn't counted
    pages_per_visitor: int = 100
    pages_per_ip: int = 120  # so that one person can't use up everyone's
    pages_per_day: int = 250
    # how often an idle worker asks for work. Only where it shares a temporary folder with the API,
    # which then wakes it for an upload, can this be long: the live value is 600
    idle_poll_seconds: int = 2
    lease_seconds: int = 60
    max_attempts: int = 3
    pages_per_batch: int = 10
    pdf_timeout_seconds: int = 20
    embed_backend: Literal["local", "cloudflare"] = "local"
    cloudflare_base_url: str = "https://api.cloudflare.com/client/v4"
    cloudflare_account_id: str = ""
    cloudflare_api_token: str = ""
    llm_base_url: str = ""  # any OpenAI-compatible one, empty means Workers AI
    llm_api_key: str = ""  # empty: the Cloudflare token for Workers AI, none for llm_base_url
    llm_model: str = "@cf/google/gemma-4-26b-a4b-it"
    # without this the model spends its whole budget on hidden reasoning; other providers may
    # refuse the field, then set {}
    llm_extra_body: dict = {"chat_template_kwargs": {"enable_thinking": False}}


@lru_cache
def get_settings() -> Settings:
    return Settings()
