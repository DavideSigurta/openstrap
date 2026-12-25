FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /bin/uv

ARG APP_UID=1000
ARG APP_GID=1000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_NO_CACHE=1 \
    PATH="/app/.venv/bin:${PATH}"

WORKDIR /app

# Install locked runtime dependencies from uv.lock (exact parity with CI; no dev packages)
COPY backend/pyproject.toml backend/uv.lock /app/
RUN uv sync --locked --no-dev --no-install-project

# Copy backend code and pure-Python protocol codec
COPY backend/whoop_protocol /app/whoop_protocol
COPY backend/migrations /app/migrations
COPY backend/app /app/app
COPY backend/scripts /app/scripts

# Align container UID/GID with host user so bind-mounted /data/raw has matching ownership
RUN groupadd --gid "${APP_GID}" whoop \
    && useradd --uid "${APP_UID}" --gid "${APP_GID}" --create-home --shell /bin/bash whoop \
    && mkdir -p /data/raw \
    && chown -R "${APP_UID}:${APP_GID}" /app /data

USER whoop

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
