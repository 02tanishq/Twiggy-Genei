from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


DEV_JWT_SECRET = "dev-only-secret-change-me-in-production-0000"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    database_url: str = f"sqlite:///{ROOT_DIR / 'twiggy.db'}"
    jwt_secret: str = DEV_JWT_SECRET  # create_app refuses to run this on Postgres
    jwt_expire_minutes: int = 60 * 24 * 7  # 7 days
    data_dir: Path = ROOT_DIR / "data"

    confirmation_ttl_seconds: int = 600  # preview_order -> place_order window
    high_value_threshold: int = 2000  # rupees; above this place_order needs the HIGH_VALUE ack
    sim_speed: float = 1.0  # order simulator speed-up for demos (10 = ten times faster)

    # Genie's LLM (the MCP server needs none). Gemini first, Groq as the fallback.
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"  # newer Flash models 503 often on the free tier
    # A second Gemini model has its own free quota (15 requests a minute each); empty = none.
    gemini_fallback_model: str | None = "gemini-3.1-flash-lite"
    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-120b"
    groq_fallback_model: str | None = "openai/gpt-oss-20b"  # its own daily quota on Groq
    llm_timeout_seconds: float = 20  # per LLM request
    llm_retries: int = 1  # per provider, before falling back to the next one
    track_poll_seconds: float = 5  # live order tracking: how often the stream re-reads
    chat_deadline_seconds: float = 90

    # Optional LangSmith tracing of Genie (prompts, tool calls, tokens). Off without a key.
    langsmith_tracing: bool = False
    langsmith_api_key: str | None = None
    langsmith_project: str = "twiggy-genie"  # a whole chat message, all LLM and tool calls included

    @property
    def sqlalchemy_url(self) -> str:
        """Supabase/Heroku-style URLs -> SQLAlchemy URL using the psycopg 3 driver."""
        url = self.database_url
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix) :]
        return url


settings = Settings()
