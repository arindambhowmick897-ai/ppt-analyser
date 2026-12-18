# PPT Analyzer

Upload a `.pptx`, pick what the deck is for, and get an objective content and design audit plus a
ready-to-paste prompt for your favourite AI assistant. Everything runs on self-hosted open-weight
models. Uploaded files are processed in memory and never stored.

> **Live demo:** https://ppt-analyzer.politemeadow-ed46eda2.centralindia.azurecontainerapps.io (the first load after a quiet spell takes a few seconds while the server wakes up)

![PPT Analyzer home page: "See your slides from the back row", with a sample slide marked up in red](docs/screenshots/landing.png)

## Screenshots

A real 14-slide project review deck, checked as a "Project review / viva":

**The score, the five fixes that matter most, and notes from the fine-tuned AI coach**

![Report: overall score 52/100 with per-criterion bars, a ranked fix list, and speaker notes written by the self-hosted Qwen2.5 coach](docs/screenshots/report.png)

**Every problem circled on the slide itself**

![Slide viewer: an Abstract slide with red numbered boxes around a 153-word text block and 11.5 pt bullets, each explained on the right](docs/screenshots/slide-review.png)

**The storyline: which expected sections are covered, and where a missing one should go**

![Storyline: seven sections covered with their slide numbers; References missing, to be added after slide 11](docs/screenshots/storyline.png)

## What it checks

| Area | Checks |
| --- | --- |
| Content | Words per slide, bullets per slide, long sentences, empty slides, missing titles |
| Typography | Minimum font size (follows PowerPoint's inheritance chain and auto-fit shrink), font-family count |
| Structure | Expected sections per purpose, matched semantically with `all-MiniLM-L6-v2` (keyword fallback) |
| Readability | Flesch reading ease (`textstat`) |
| Images | Blurry/low-DPI images at displayed size, stretched aspect ratios |
| Pacing | Slide count vs. time limit for the chosen purpose |
| Contrast | WCAG text-to-background contrast per text span, measured on the rendered slide |
| Design | Colour palette (k-means), clutter/whitespace, visual balance, near-miss alignment, title position and size consistency, title-vs-body hierarchy, elements or text off the slide |

Flagged areas are drawn as numbered **red boxes** on slide thumbnails. A self-hosted
**Qwen2.5-1.5B-Instruct** (4-bit GGUF, `llama.cpp` on CPU) streams coaching text built from the
audit facts, with an automatic fallback to the rule-based top 5 fixes. The full audit downloads as a PDF.

### How rendering stays private

LibreOffice can only convert files, so for the few seconds of conversion the deck is written to a
private temporary folder (RAM-backed `/dev/shm` in the container) and deleted immediately, even on errors.

Purposes: `hackathon`, `college`, `viva`, `investor`, `research`, `custom` (free text or a pasted grading rubric).

## Run locally (Windows, PowerShell)

Install [LibreOffice](https://www.libreoffice.org/) for slide rendering (optional: without it the
audit skips rendered checks and thumbnails). Then:

```powershell
uv sync
uv run python scripts/download_models.py
uv run uvicorn app.main:app --reload
```

`download_models.py` fetches all-MiniLM-L6-v2 (~90 MB) and the Qwen GGUF (~1 GB); pass `--skip-llm` to skip the GGUF.

Open http://127.0.0.1:8000 for the website, or http://127.0.0.1:8000/docs for the API.

The website lives in `web/`: plain HTML, CSS and JavaScript with no build step, served by the same
FastAPI app. The audit appears as soon as it is ready; the AI coaching then streams in below it.

## Deploy

See [docs/DEPLOY.md](docs/DEPLOY.md): GitHub Actions builds the image, pushes it to ghcr.io and
updates an Azure Container App that scales to zero.

## Tests

```powershell
uv run pytest
```

## API

- `GET /health`: liveness and whether the embedder is loaded
- `GET /profiles`: available purposes and their thresholds
- `POST /analyze` (multipart): `file` (.pptx, max 50 MB), `profile`, optional `time_limit_min`, `custom_purpose`, `rubric`.
  Returns scores, section coverage, slide-by-slide flags (with normalized bounding boxes and red-box `marker`
  numbers), red-boxed `thumbnail` data URLs, palette, top 5 fixes and `ai_prompt`.
- `POST /critique` (JSON: `{"report": ...}`): streams AI coaching as Server-Sent Events
  (`token` events, then `done` with `source` = `qwen` or `rules`).
- `POST /report.pdf` (JSON: `{"report": ..., "coaching": "..."}`): returns the PDF report.
  The server stays stateless: the browser sends back the report it already has.

## Configuration

| Env var | Default | Purpose |
| --- | --- | --- |
| `ALLOWED_ORIGINS` | localhost dev ports | Comma-separated CORS origins (set to the frontend URL in production) |
| `MAX_UPLOAD_MB` | `50` | Upload size limit |
| `EMBEDDER_PATH` | `models/all-MiniLM-L6-v2` | Local sentence-transformers model |
| `DISABLE_EMBEDDER` | unset | Set to `1` to use keyword matching only |
| `LLM_PATH` | `models/coach-qwen2.5-1.5b-q4_k_m.gguf` if present, else `models/qwen2.5-1.5b-instruct-q4_k_m.gguf` | GGUF model for coaching |
| `DISABLE_LLM` | unset | Set to `1` to always use rule-based coaching |
| `LLM_THREADS` | CPU count (max 8) | llama.cpp threads |
| `SOFFICE_PATH` | auto-detected | LibreOffice executable |
| `RENDER_TMPDIR` | `/dev/shm` if available | Scratch folder for the few-second conversion |
| `MAX_VISUAL_SLIDES` | `60` | Slides rendered and checked visually |
| `SERVE_WEB` | `1` | Set to `0` to serve only the API (when the site is hosted elsewhere) |

## License

MIT. See [LICENSE](LICENSE). The trained model files are not in this repository.
