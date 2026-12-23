"""Where Genie keeps conversations: Postgres in production, memory for SQLite dev and tests."""

from contextlib import asynccontextmanager

from langgraph.checkpoint.memory import InMemorySaver

from app.config import settings


@asynccontextmanager
async def open_checkpointer():
    url = settings.database_url
    if not url.startswith(("postgres://", "postgresql://", "postgresql+psycopg://")):
        yield InMemorySaver()
        return

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    conninfo = "postgresql://" + url.split("://", 1)[1]  # psycopg wants a plain libpq URL
    # prepare_threshold=None: no server-side prepared statements, which poolers may not keep.
    kwargs = {"autocommit": True, "prepare_threshold": None, "row_factory": dict_row}
    async with AsyncConnectionPool(
        conninfo, min_size=1, max_size=3, kwargs=kwargs, open=False
    ) as pool:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()  # creates/migrates its own tables; idempotent
        yield saver
