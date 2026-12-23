# 1) Build the web app (React + Vite) into backend/static.
FROM node:24-slim AS web
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend ./
RUN npm run build

# 2) The API, MCP server and Genie; FastAPI serves the built web app at "/".
FROM python:3.11-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /usr/local/bin/uv
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY alembic.ini start.sh ./
COPY backend ./backend
COPY data ./data
COPY --from=web /app/backend/static ./backend/static

# Runs as a non-root user. Render sets $PORT (start.sh falls back to 7860 locally).
RUN useradd -m -u 1000 user && chown -R user /app
USER user
EXPOSE 7860
CMD ["./start.sh"]
