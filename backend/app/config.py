from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    database_url: str = f"sqlite:///{ROOT_DIR / 'twiggy.db'}"
    jwt_secret: str = "dev-only-secret-change-me-in-production-0000"
    jwt_expire_minutes: int = 60 * 24 * 7  # 7 days
    data_dir: Path = ROOT_DIR / "data"

    confirmation_ttl_seconds: int = 600  # preview_order -> place_order window
    high_value_threshold: int = 2000  # rupees; above this place_order needs the HIGH_VALUE ack
    sim_speed: float = 1.0  # order simulator speed-up for demos (10 = ten times faster)

    # Genie's LLM (the MCP server needs none). Gemini first, Groq as the fallback.
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"  # newer Flash models 503 often on the free tier
    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-120b"
    llm_timeout_seconds: float = 30

    @property
    def sqlalchemy_url(self) -> str:
        """Supabase/Heroku-style URLs -> SQLAlchemy URL using the psycopg 3 driver."""
        url = self.database_url
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix) :]
        return url


settings = Settings()
