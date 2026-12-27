# syntax=docker/dockerfile:1
# One Dockerfile for every Python service: pick the package with PACKAGE and the image with --target.

FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
ARG PACKAGE
COPY pyproject.toml uv.lock ./
COPY libs libs
COPY services services
COPY apps apps
RUN uv sync --frozen --no-dev --no-editable --package "${PACKAGE}"

FROM python:3.13-slim AS runtime
RUN useradd --system --uid 10001 --no-create-home tomato
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1
USER tomato
EXPOSE 8000

FROM runtime AS gateway
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["uvicorn", "tomato_gateway.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--loop", "uvloop", "--http", "httptools", "--no-access-log"]

FROM runtime AS control-plane
COPY services/control_plane/alembic.ini services/control_plane/alembic.ini
COPY services/control_plane/migrations services/control_plane/migrations
COPY infra/seed infra/seed
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/healthz', timeout=2)"]
CMD ["uvicorn", "tomato_control.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

# One image for every stream worker; the command picks the worker (`tomato-workers trace`).
FROM runtime AS workers
CMD ["tomato-workers", "trace"]

# Read-only questions about the platform for AI apps, over MCP.
FROM runtime AS mcp-server
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["uvicorn", "tomato_mcp.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

# The refund-agent reference app: a team's own service, calling LLMs only through the gateway.
FROM runtime AS refund-agent
COPY apps/refund_agent/alembic.ini apps/refund_agent/alembic.ini
COPY apps/refund_agent/migrations apps/refund_agent/migrations
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["uvicorn", "tomato_refund_agent.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

# Dev and test only: fake providers for the compose test overlay. Never deployed.
FROM runtime AS mock-provider
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/_calls', timeout=2)"]
CMD ["uvicorn", "tomato_mock_provider.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

# Test only: the end-to-end suite and its tools; the tests themselves are mounted.
# Runs as root because it stops and starts containers through the Docker socket.
FROM build AS e2e
RUN uv sync --frozen --no-editable
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
CMD ["pytest", "-c", "/app/pyproject.toml", "--rootdir", "/e2e", "-p", "no:cacheprovider", "-v", "--tb=short", "/e2e"]
