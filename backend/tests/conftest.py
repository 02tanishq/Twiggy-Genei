import os
import tempfile
import uuid
from pathlib import Path

import pytest

# Point the app at a throwaway SQLite file *before* anything imports app.config.
_DB_FILE = Path(tempfile.mkdtemp()) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_FILE}"
os.environ["JWT_SECRET"] = "test-secret-at-least-32-bytes-long-000000"

from fastapi.testclient import TestClient  # noqa: E402

from app.db.models import Base  # noqa: E402
from app.db.seed import seed  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def seeded_db():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed(db)
    yield
    engine.dispose()


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def client():
    with TestClient(create_app()) as c:  # `with` runs the lifespan (MCP session manager)
        yield c


@pytest.fixture
def signup(client):
    """Create a real (password) user; returns (token, profile)."""

    def _signup(**overrides):
        body = {
            "email": f"user-{uuid.uuid4().hex[:8]}@example.com",
            "password": "correct-horse-battery",
            "city": "Bengaluru",
            "diet": "veg",
            **overrides,
        }
        r = client.post("/api/auth/signup", json=body)
        assert r.status_code == 201, r.text
        return r.json()["token"], r.json()["user"]

    return _signup


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}
