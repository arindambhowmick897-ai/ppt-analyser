# PPT Analyzer backend — for Azure Container Apps (scale-to-zero, 2 vCPU / 4 GiB).
# Models are downloaded at BUILD time and baked into the image, so cold starts never hit Hugging Face.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

# LibreOffice (headless Impress only) renders slides; metric-compatible fonts keep layouts faithful
# (Carlito = Calibri, Caladea = Cambria, Liberation = Arial/Times/Courier). libgomp1 is for llama.cpp.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libreoffice-impress-nogui \
      fonts-dejavu-core fonts-liberation2 fonts-crosextra-carlito fonts-crosextra-caladea \
      libgomp1 \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    MODELS_DIR=/app/models \
    EMBEDDER_PATH=/app/models/all-MiniLM-L6-v2
# The app uses /app/models/coach-qwen2.5-1.5b-q4_k_m.gguf (fine-tuned) if present, else the base GGUF.
# Pass --build-arg COACH_REPO=<hf user>/<repo> to bake the fine-tuned coach in; set LLM_PATH to force a file.
ARG COACH_REPO=""

WORKDIR /app

# 1) Dependencies (cached layer; CPU-only torch and prebuilt CPU llama.cpp wheel via pyproject indexes).
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

# 2) Bake the open-weight models into the image (embedder + fine-tuned coach, or base Qwen2.5-1.5B Q4_K_M).
COPY scripts ./scripts
RUN COACH_REPO="$COACH_REPO" uv run --no-sync python scripts/download_models.py && rm -rf /app/models/.cache

# 3) App code.
COPY app ./app
COPY web ./web

# Never reach out to Hugging Face at runtime.
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PATH="/app/.venv/bin:$PATH"

# Read-only access to /app is enough (no chown: it would copy the 1 GB model into a second layer).
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers"]
