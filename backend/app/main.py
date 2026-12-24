import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.staticfiles import StaticFiles

from app.agent.checkpoint import open_checkpointer
from app.agent.graph import build_graph
from app.agent.llm import ModelFactory, chat_model
from app.api import auth, chat, health
from app.config import DEV_JWT_SECRET, settings
from app.mcp_server import McpBearerAuth, build_mcp
from app.tools.errors import TwiggyError

logging.basicConfig(format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("genie").setLevel(logging.INFO)  # LLM calls, token counts, failures

# LangChain reads LangSmith settings from the process environment, not from our .env loader.
# Traces hold prompts and tool calls; the bearer token stays in the runtime context, which
# isn't traced.
if settings.langsmith_tracing and settings.langsmith_api_key:
    os.environ.setdefault("LANGSMITH_TRACING", "true")
    os.environ.setdefault("LANGSMITH_API_KEY", settings.langsmith_api_key)
    os.environ.setdefault("LANGSMITH_PROJECT", settings.langsmith_project)

STATIC_DIR = Path(__file__).resolve().parents[1] / "static"  # the built frontend (Docker)


def create_app(model_factory: ModelFactory = chat_model) -> FastAPI:
    if settings.sqlalchemy_url.startswith("postgresql") and settings.jwt_secret == DEV_JWT_SECRET:
        # Anyone could sign tokens with the public development secret.
        raise RuntimeError("Set JWT_SECRET: the development secret can't be used with Postgres.")
    mcp = build_mcp()
    # Stateless + JSON responses: works behind any proxy and on scale-to-zero hosts.
    # host="0.0.0.0" turns off the SDK's localhost-only Host-header check, which would
    # reject requests arriving through the public domain.
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # A mounted Starlette app's own lifespan doesn't run, so start the MCP session
        # manager here. The checkpointer keeps Genie's conversations (and pending
        # confirmations) across turns and restarts.
        async with mcp.session_manager.run(), open_checkpointer() as checkpointer:
            app.state.genie = build_graph(checkpointer)
            app.state.model_factory = model_factory
            yield

    app = FastAPI(title="Twiggy Genie", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(TwiggyError)
    async def twiggy_error(_: Request, e: TwiggyError) -> JSONResponse:
        return JSONResponse(e.payload, status_code=404 if e.code == "NOT_FOUND" else 400)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(chat.router)
    # Mounted at "/" (last) rather than at "/mcp": a "/mcp" mount answers POST /mcp with a
    # 307 redirect to /mcp/, which some MCP clients don't follow. The MCP app serves /mcp;
    # every other path falls through to the web app.
    static = StaticFiles(directory=STATIC_DIR, html=True) if STATIC_DIR.is_dir() else None
    app.mount("/", McpBearerAuth(mcp_app, fallback=static))
    return app


app = create_app()
