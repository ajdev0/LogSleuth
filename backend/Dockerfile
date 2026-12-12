FROM python:3.12-slim
# uv binary from its official image (pin a version for fully reproducible builds).
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

# Dependencies first: this layer is cached until uv.lock changes, so rebuilds are fast.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev

# Run as a normal user, not root: limits damage if the app is ever compromised.
RUN useradd --create-home app && mkdir -p /data && chown app /data
USER app

ENV PATH="/app/.venv/bin:$PATH" LOGSLEUTH_DB=/data/logsleuth.duckdb
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
CMD ["uvicorn", "logsleuth.api:app", "--host", "0.0.0.0", "--port", "8000"]
