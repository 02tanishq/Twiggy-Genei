import os
import socket
import tempfile
import threading
import time
import uuid
from pathlib import Path

import pytest

# Point the app at a throwaway database *before* anything imports app.config.
# Default: a temp SQLite file. Set TEST_DATABASE_URL to run the suite on Postgres (CI does);
# that database is wiped.
_DB_FILE = Path(tempfile.mkdtemp()) / "test.db"
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_DB_FILE}"
os.environ["JWT_SECRET"] = "test-secret-at-least-32-bytes-long-000000"
os.environ["WEATHER_URL"] = ""  # no network in tests: the season stands in for the weather
os.environ["CLOCK_IST"] = "20:00"  # 8 pm: within every listed restaurant's opening hours

import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db.models import Base  # noqa: E402
from app.db.seed import seed  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def seeded_db():
    Base.metadata.drop_all(engine)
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


@pytest.fixture(scope="session")
def live_url():
    """The real app on a real port, so tests can use the official MCP client over HTTP.

    TRAPS_BASE_URL=https://... runs the MCP trap tests against that deployment instead (tests
    that edit the database directly are skipped there).
    """
    if remote := os.environ.get("TRAPS_BASE_URL"):
        yield remote.rstrip("/")
        return
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "test server did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def anyio_backend():
    return "asyncio"
