# PPT Analyzer backend — for Azure Container Apps (scale-to-zero, 2 vCPU / 4 GiB).
# Models are downloaded at BUILD time and baked into the image, so cold starts never hit Hugging Face.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    MODELS_DIR=/app/models \
    EMBEDDER_PATH=/app/models/all-MiniLM-L6-v2

WORKDIR /app

# 1) Dependencies (cached layer; CPU-only torch via pyproject's pytorch-cpu index).
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

# 2) Bake the open-weight models into the image.
COPY scripts ./scripts
RUN uv run --no-sync python scripts/download_models.py

# 3) App code.
COPY app ./app

# Never reach out to Hugging Face at runtime.
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PATH="/app/.venv/bin:$PATH"

RUN useradd --create-home --uid 10001 appuser && chown -R appuser /app
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers"]
