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
    EMBEDDER_PATH=/app/models/all-MiniLM-L6-v2 \
    TASTE_MODEL_PATH=/app/models/taste/taste_int8.onnx
# The app uses /app/models/coach-qwen2.5-1.5b-q4_k_m.gguf (fine-tuned) if present, else the base GGUF.
# The coach is downloaded during the build from COACH_URL (a direct HTTPS link, e.g. a short-lived
# read-only Azure Blob SAS link; it is recorded in the image history, so let it expire) or from the
# Hugging Face repo COACH_REPO. Set LLM_PATH to force a file.
ARG COACH_REPO=""
ARG COACH_URL=""

WORKDIR /app

# 1) Dependencies (cached layer; CPU-only torch and prebuilt CPU llama.cpp wheel via pyproject indexes).
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

# 2) Bake the open-weight models into the image.
#    From the build context: models/taste/taste_int8.onnx, the v2 taste judge (.dockerignore lets only
#    this model file through; it is gitignored, so build from a checkout that has it, see docs/DEPLOY.md).
#    Required unless --build-arg REQUIRE_TASTE=0.
#    Then download_models.py fetches the embedder and the coach (COACH_URL or COACH_REPO, else base Qwen).
ARG REQUIRE_TASTE=1
COPY models ./models
RUN if [ -f models/taste/taste_int8.onnx ]; then echo "Taste model baked in"; \
    elif [ "$REQUIRE_TASTE" = "1" ]; then echo "models/taste/taste_int8.onnx is missing from the build context" >&2; exit 1; \
    else echo "No taste model: the visual polish score is disabled"; fi
COPY scripts ./scripts
RUN COACH_REPO="$COACH_REPO" COACH_URL="$COACH_URL" uv run --no-sync python scripts/download_models.py && rm -rf /app/models/.cache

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
