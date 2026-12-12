# PPT Analyzer

Upload a `.pptx`, pick what the deck is for, and get an objective content and design audit plus a
ready-to-paste prompt for your favourite AI assistant. Everything runs on self-hosted open-weight
models. Uploaded files are processed in memory and never stored.

> Status: **Phase 1** (backend API). Visual analysis, AI coaching and the web UI are coming next.

## What it checks (Phase 1)

| Area | Checks |
| --- | --- |
| Content | Words per slide, bullets per slide, long sentences, empty slides, missing titles |
| Typography | Minimum font size (follows PowerPoint's inheritance chain and auto-fit shrink), font-family count |
| Structure | Expected sections per purpose, matched semantically with `all-MiniLM-L6-v2` (keyword fallback) |
| Readability | Flesch reading ease (`textstat`) |
| Images | Blurry/low-DPI images at displayed size, stretched aspect ratios |
| Pacing | Slide count vs. time limit for the chosen purpose |

Purposes: `hackathon`, `college`, `viva`, `investor`, `research`, `custom` (free text or a pasted grading rubric).

## Run locally (Windows, PowerShell)

```powershell
uv sync
uv run python scripts/download_models.py
uv run uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000/docs to try `POST /analyze`.

## Tests

```powershell
uv run pytest
```

## API

- `GET /health`: liveness and whether the embedder is loaded
- `GET /profiles`: available purposes and their thresholds
- `POST /analyze` (multipart): `file` (.pptx, max 50 MB), `profile`, optional `time_limit_min`, `custom_purpose`, `rubric`.
  Returns scores, section coverage, slide-by-slide flags (with normalized bounding boxes), top 5 fixes and `ai_prompt`.

## Configuration

| Env var | Default | Purpose |
| --- | --- | --- |
| `ALLOWED_ORIGINS` | localhost dev ports | Comma-separated CORS origins (set to the frontend URL in production) |
| `MAX_UPLOAD_MB` | `50` | Upload size limit |
| `EMBEDDER_PATH` | `models/all-MiniLM-L6-v2` | Local sentence-transformers model |
| `DISABLE_EMBEDDER` | unset | Set to `1` to use keyword matching only |
