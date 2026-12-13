FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /uvx /bin/
WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

# Needed by job handlers (probing, thumbnails, conversion).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --group api --extra transcribe --extra vision --no-install-project
COPY src/ src/
RUN uv sync --locked --no-dev --group api --extra transcribe --extra vision --no-editable
COPY apps/ apps/

RUN useradd --system --user-group --no-create-home app \
    && install -d -o app -g app /cache
USER app

ENV PATH="/app/.venv/bin:$PATH" \
    XDG_CACHE_HOME=/cache
EXPOSE 8000
CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
