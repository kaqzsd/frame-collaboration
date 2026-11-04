from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PLATFORM_", env_file=".env", extra="ignore")
    data_dir: Path = ROOT / "runtime/server"
    origin: str = "http://127.0.0.1:8000"
    additional_origins: str = ""
    secure_cookies: bool = False
    cookie_domain: str | None = None
    admin_username: str = "admin"
    admin_password_hash: str = ""
    worker_token: str = ""
    project_worker_token: str = ""
    worker_id: str = "ai-server"
    retention_days: int = 15
    stun_url: str = "stun:stun.l.google.com:19302"
    session_days: int = 30
    upload_limit: int = 10 * 1024 * 1024
    upload_global_budget: int = 1024 * 1024 * 1024
    upload_user_budget: int = 100 * 1024 * 1024
    upload_min_free: int = 2 * 1024 * 1024 * 1024
    web_dist: Path = ROOT / "web/dist"

    @property
    def origins(self) -> set[str]:
        return {value.strip().rstrip("/") for value in
                (self.origin, *self.additional_origins.split(",")) if value.strip()}
