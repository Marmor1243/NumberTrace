from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env", env_prefix="NUMBERTRACE_", extra="ignore"
    )

    host: str = "127.0.0.1"
    port: int = 8000
    frontend_url: str = "http://localhost:5173"
    data_dir: Path = BACKEND_DIR / ".data"
    google_client_secrets_file: Path = BACKEND_DIR / "secrets" / "client_secret.json"

    scan_default_messages: int = 25
    scan_max_messages: int = 50
    oauth_state_ttl_seconds: int = 600

    @property
    def db_path(self) -> Path:
        return self.data_dir / "numbertrace.db"

    @property
    def token_path(self) -> Path:
        return self.data_dir / "tokens.bin"

    @property
    def phone_path(self) -> Path:
        return self.data_dir / "phone.bin"

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/gmail/callback"

    @property
    def allowed_origins(self) -> list[str]:
        """The frontend origin, in both localhost spellings. Nothing else is allowed."""
        parsed = urlparse(self.frontend_url)
        port = f":{parsed.port}" if parsed.port else ""
        return [f"{parsed.scheme}://localhost{port}", f"{parsed.scheme}://127.0.0.1{port}"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
