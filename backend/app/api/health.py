from fastapi import APIRouter
from sqlalchemy import func, select

from app.auth.deps import DbSession
from app.db.models import Restaurant

router = APIRouter(tags=["health"])


@router.get("/")
def index() -> dict:
    return {
        "name": "Twiggy Genie",
        "mcp_endpoint": "/mcp",
        "test_token": "POST /api/eval/token",
        "docs": "/docs",
    }


@router.get("/health")
def health() -> dict:
    """Cheap liveness check for keep-alive pings (no database access)."""
    return {"status": "ok"}


@router.get("/health/db")
def health_db(db: DbSession) -> dict:
    """Touches the database; pinged daily so Supabase free never pauses."""
    return {"status": "ok", "restaurants": db.scalar(select(func.count()).select_from(Restaurant))}
