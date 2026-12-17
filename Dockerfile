# polscan image: one image for every process (migrate, ingest and the later ones).
#
# `polscan db upgrade` finds alembic.ini two directories above src/polscan/cli.py, and the
# wheel holds neither alembic.ini nor migrations/. The image therefore keeps the project
# layout in /app and installs the project in editable mode (the default of `uv sync`).
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /bin/

ENV UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Dependencies first, so that code changes do not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache

COPY alembic.ini ./
COPY migrations ./migrations
COPY src ./src
RUN uv sync --frozen --no-dev --no-cache

RUN useradd --system --no-create-home --home-dir /app polscan
USER polscan

ENTRYPOINT ["polscan"]
CMD ["--help"]
