from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import auth, health
from app.mcp_server import McpBearerAuth, build_mcp


def create_app() -> FastAPI:
    mcp = build_mcp()
    # Stateless + JSON responses: works behind any proxy and on scale-to-zero hosts.
    # host="0.0.0.0" turns off the SDK's localhost-only Host-header check, which would
    # reject requests arriving through the public domain.
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # A mounted Starlette app's own lifespan doesn't run, so start the MCP session
        # manager here.
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="Twiggy Genie", version="0.1.0", lifespan=lifespan)
    app.include_router(health.router)
    app.include_router(auth.router)
    # Mounted at "/" (last) rather than at "/mcp": a "/mcp" mount answers POST /mcp with a
    # 307 redirect to /mcp/, which some MCP clients don't follow. The MCP app serves /mcp.
    app.mount("/", McpBearerAuth(mcp_app))
    return app


app = create_app()
