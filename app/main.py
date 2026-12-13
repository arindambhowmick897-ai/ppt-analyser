"""FastAPI entry point.

Privacy: uploads are kept in RAM only. Starlette normally spools multipart uploads over 1 MB to a
temporary file on disk; we raise that threshold above our upload limit so files never hit disk.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import textstat
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.formparsers import MultiPartParser

from app.analyzer import EMBEDDER, InvalidDeckError, analyze_pptx
from app.critique import LLM, stream_critique
from app.links import LinkError, fetch_pptx
from app.profiles import get_profile, list_profiles
from app.prompt_builder import build_prompt
from app.report_pdf import build_pdf
from app.visual import find_soffice, warm_up

MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

# Keep every upload in memory (SpooledTemporaryFile never rolls over to disk below this size).
MultiPartParser.spool_max_size = MAX_UPLOAD_BYTES + 1024 * 1024
MAX_CRITIQUE_BODY = 2 * 1024 * 1024  # report JSON without thumbnails
MAX_PDF_BODY = 60 * 1024 * 1024  # report JSON with thumbnails

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("ppt_analyzer")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Warm the embedding model so the first visitor doesn't pay the load time.
    await run_in_threadpool(EMBEDDER.get)
    # textstat loads its hyphenation dictionary lazily (~1.3 s); do it before traffic arrives.
    await run_in_threadpool(textstat.flesch_reading_ease, "Warm up the readability scorer. It is fast after this.")
    # Load the LLM in the background: the audit itself never waits for it.
    threading.Thread(target=LLM.get, name="llm-warmup", daemon=True).start()
    threading.Thread(target=warm_up, name="libreoffice-warmup", daemon=True).start()
    yield


app = FastAPI(title="PPT Analyzer", version="0.2.0", lifespan=lifespan)

_origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "http://localhost:3000,http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "embedder_loaded": EMBEDDER.get() is not None,
        "renderer_available": find_soffice() is not None,
        "llm_available": LLM.path.exists() and os.environ.get("DISABLE_LLM") != "1",
    }


@app.get("/profiles")
def profiles() -> list[dict]:
    return list_profiles()


@app.post("/analyze")
async def analyze(
    file: UploadFile = File(..., description=".pptx file (processed in memory, never stored)"),
    profile: str = Form("hackathon"),
    time_limit_min: float | None = Form(None),
    custom_purpose: str | None = Form(None),
    rubric: str | None = Form(None),
    delivery: str = Form("present"),
) -> dict:
    if not (file.filename or "").lower().endswith(".pptx"):
        raise HTTPException(415, "Please upload a .pptx file (PowerPoint 2007 or newer).")
    try:
        prof = get_profile(profile, custom_purpose=custom_purpose, rubric=rubric, delivery=delivery)
    except KeyError as exc:
        raise HTTPException(422, str(exc.args[0])) from exc
    if rubric and len(rubric) > 5000:
        raise HTTPException(422, "Rubric is too long (max 5000 characters).")
    if time_limit_min is not None and not (0 < time_limit_min <= 240):
        raise HTTPException(422, "time_limit_min must be between 0 and 240 minutes.")

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    await file.close()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"File is larger than {MAX_UPLOAD_MB} MB.")
    if not data:
        raise HTTPException(400, "The uploaded file is empty.")

    try:
        report = await run_in_threadpool(analyze_pptx, data, prof, time_limit_min)
    except InvalidDeckError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        del data  # drop the only reference to the uploaded bytes

    report["ai_prompt"] = build_prompt(report, custom_rubric=rubric if prof.key == "custom" else None)
    # Log only aggregate numbers: never file names or slide content.
    log.info("analyzed deck: profile=%s slides=%s score=%s ms=%s", prof.key,
             report["deck"]["analyzed_slides"], report["scores"]["overall"], report["meta"]["elapsed_ms"])
    return report


async def _read_json(request: Request, limit: int) -> dict:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, "Request body too large.")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise HTTPException(413, "Request body too large.")
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise HTTPException(400, "Body must be JSON.") from exc
    if not isinstance(data, dict):
        raise HTTPException(422, "Body must be a JSON object.")
    return data


def _require_report(report) -> dict:
    if not isinstance(report, dict) or not isinstance(report.get("scores"), dict) or not isinstance(report.get("slides"), list):
        raise HTTPException(422, "Send the report object returned by /analyze.")
    return report


@app.post("/critique")
async def critique(request: Request) -> StreamingResponse:
    """Stream AI coaching as Server-Sent Events. Body: the report from /analyze (thumbnails optional)."""
    body = await _read_json(request, MAX_CRITIQUE_BODY)
    report = _require_report(body.get("report", body))

    def events():
        for ev in stream_critique(report):
            yield f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/report.pdf")
async def report_pdf(request: Request) -> Response:
    """Build the downloadable PDF. Body: {"report": <report from /analyze>, "coaching": "<optional text>"}."""
    body = await _read_json(request, MAX_PDF_BODY)
    report = _require_report(body.get("report"))
    coaching = body.get("coaching") if isinstance(body.get("coaching"), str) else None
    pdf = await run_in_threadpool(build_pdf, report, coaching)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="presentation-audit.pdf"'})


# The web UI. Mounted last so the API routes above take precedence. In production the same files can
# also be served from a static host; set ALLOWED_ORIGINS for that host.
@app.post("/fetch-link")
async def fetch_link(request: Request) -> Response:
    """Download a deck from a Google Drive / Slides, Dropbox or OneDrive share link, in memory only,
    and hand the bytes back to the browser so the normal upload flow can continue."""
    data = await _read_json(request, 8 * 1024)
    url = data.get("url")
    if not isinstance(url, str) or len(url) > 2000:
        raise HTTPException(422, "Send {\"url\": \"<share link>\"}.")
    try:
        deck, name = await fetch_pptx(url, MAX_UPLOAD_BYTES)
    except LinkError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # network trouble: never echo internals
        log.warning("fetch-link failed: %s", type(exc).__name__)
        raise HTTPException(502, "Couldn't download from that link. Check it's shared publicly and try again.") from exc
    log.info("fetched deck from link: bytes=%s", len(deck))
    return Response(deck, media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                    headers={"X-Filename": name.encode("ascii", "replace").decode(), "Cache-Control": "no-store"})


WEB_DIR = Path(os.environ.get("WEB_DIR", Path(__file__).resolve().parent.parent / "web"))
if WEB_DIR.is_dir() and os.environ.get("SERVE_WEB", "1") == "1":
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
