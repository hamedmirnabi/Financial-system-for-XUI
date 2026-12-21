from __future__ import annotations

import secrets
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_name: str = "xui-billing"
    app_host: str = "0.0.0.0"
    app_port: int = 8080
    debug: bool = False
    default_currency: str = "تومان"
    timezone: str = "Asia/Tehran"

    # Database
    database_url: str = "sqlite:///./data/billing.db"

    # Auth
    admin_username: str = "admin"
    admin_password: str = "admin12345"
    jwt_secret: str = secrets.token_urlsafe(32)
    jwt_expire_hours: int = 72

    # 3x-ui Panel Connection
    xui_base_url: str = "http://127.0.0.1:2053"
    xui_sub_base_url: str = ""
    xui_api_token: str = ""
    xui_username: str = ""
    xui_password: str = ""
    xui_verify_ssl: bool = False
    xui_timeout_seconds: float = 30.0
    xui_mock_mode: bool = False

    # Auto-Sync
    sync_enabled: bool = True
    sync_interval_seconds: int = 120

    # Telegram Proxy (optional, e.g. http://user:pass@ip:port or socks5://user:pass@ip:port)
    tg_proxy_url: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
