from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/ is the package root; repo root is one level up
BACKEND_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = BACKEND_ROOT / "data"


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "AI Insurance Portal Automation"
    app_env: str = "development"
    # CORS origins for the Next.js frontend (comma-separated)
    cors_origins: str = "http://localhost:3000"

    # Persistence: point DATA_DIR at a mounted volume in production
    data_dir: Path = DEFAULT_DATA_DIR
    database_url: str | None = None

    # Upload limits
    max_upload_bytes: int = 10 * 1024 * 1024  # 10 MB per file
    max_documents_per_job: int = 20

    # Basic app authentication (required in non-test use)
    app_username: str = "admin"
    app_password: str = "change-me"
    jwt_secret: str = "dev-only-change-me-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 12

    # OpenAI vision extraction (Phase 2)
    openai_api_key: str | None = None
    # gpt-4o: better Arabic letter and long-digit OCR than gpt-4o-mini
    openai_model: str = "gpt-4o"
    # Refuse PDFs larger than this rather than silently skipping pages
    openai_max_pdf_pages: int = 8

    # Fidelity United portal (Phase 4B) — server-side only; never expose to frontend
    fidelity_portal_url: str = "https://insure.fidelityunited.ae/"
    fidelity_portal_username: str | None = None
    fidelity_portal_password: str | None = None
    # Keep false until portal selectors are verified against an authorized session
    fidelity_portal_live_enabled: bool = False
    # Reuse Playwright cookies/localStorage across test runs (avoids repeated logins)
    fidelity_portal_reuse_session: bool = True
    # Optional override; default is DATA_DIR/browser/fidelity_storage_state.json
    fidelity_portal_storage_state_path: Path | None = None
    # Plan Details MVP default: Motor Third Party Liability (tpl). Configurable for later plans.
    fidelity_default_plan_key: str = "tpl"
    # Buy → VCC live steps (navigation, initial-form fill, Additional Details →
    # Summary) were built from the client recording's visible labels only. Their
    # portal selectors are NOT live-verified, so live VCC runs stay disabled until
    # an authorized read-only discovery confirms them and this is set to true.
    fidelity_vcc_live_verified: bool = False

    # Shared Playwright browser settings (Phase 4B prep)
    playwright_headless: bool = True
    playwright_timeout_ms: int = 30_000
    playwright_navigation_timeout_ms: int = 45_000
    playwright_slow_mo_ms: int = 0
    # Pause before closing Chromium so operators can inspect the portal (0 = close immediately)
    playwright_keep_open_ms: int = 0
    # If true (and not headless), wait until the Chromium window is closed manually
    playwright_keep_open_until_closed: bool = False

    # Live browser view: stream the server-side Chromium (Xvfb + x11vnc) into the app.
    # Off by default. When on, Chromium runs headed on the virtual display.
    live_view_enabled: bool = False
    live_vnc_port: int = 5900
    live_ticket_ttl_seconds: int = 30

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def browser_dir(self) -> Path:
        return self.data_dir / "browser"

    @property
    def fidelity_storage_state_file(self) -> Path:
        if self.fidelity_portal_storage_state_path is not None:
            return Path(self.fidelity_portal_storage_state_path)
        return self.browser_dir / "fidelity_storage_state.json"

    @property
    def sqlite_url(self) -> str:
        if self.database_url:
            return self.database_url
        db_path = (self.data_dir / "app.db").resolve()
        return f"sqlite:///{db_path.as_posix()}"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.browser_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_directories()
    return settings
