FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.17 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY reconcile ./reconcile
COPY bench/results.json ./bench/results.json

RUN useradd --create-home --uid 10001 reconcile \
    && mkdir -p /data \
    && chown -R reconcile:reconcile /app /data

USER reconcile

ENV RECONCILE_DB=/data/reconcile.db \
    PORT=8080

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD-SHELL python -c "import os,sys,urllib.request; port=os.environ.get('PORT','8080'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=2).status == 200 else 1)"

CMD ["sh", "-c", "exec python -m uvicorn reconcile.dashboard:app --host 0.0.0.0 --port ${PORT:-8080}"]
