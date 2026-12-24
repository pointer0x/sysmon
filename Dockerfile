# ---------- builder ----------
FROM python:3.13-slim-bookworm AS builder

# uv: the project's package/dependency manager
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_FROZEN=1

WORKDIR /app

# Install dependencies first (layer cache: only re-run when the lockfile changes)
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Then the application itself
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

# ---------- runtime ----------
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=builder /app/.venv ./.venv

# The app reads /proc at runtime; the host /proc is mounted read-only by
# docker-compose (see docker-compose.yml) so metrics describe the host.
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5)"]

CMD ["uvicorn", "sysmon.api:app", "--host", "0.0.0.0", "--port", "8000"]
