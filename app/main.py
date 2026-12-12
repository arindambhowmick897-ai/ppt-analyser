"""FastAPI entry point.

Privacy: uploads are kept in RAM only. Starlette normally spools multipart uploads over 1 MB to a
temporary file on disk; we raise that threshold above our upload limit so files never hit disk.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

import textstat
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from starlette.formparsers import MultiPartParser

from app.analyzer import EMBEDDER, InvalidDeckError, analyze_pptx
from app.profiles import get_profile, list_profiles
from app.prompt_builder import build_prompt

MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

# Keep every upload in memory (SpooledTemporaryFile never rolls over to disk below this size).
MultiPartParser.spool_max_size = MAX_UPLOAD_BYTES + 1024 * 1024

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("ppt_analyzer")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Warm the embedding model so the first visitor doesn't pay the load time.
    await run_in_threadpool(EMBEDDER.get)
    # textstat loads its hyphenation dictionary lazily (~1.3 s); do it before traffic arrives.
    await run_in_threadpool(textstat.flesch_reading_ease, "Warm up the readability scorer. It is fast after this.")
    yield


app = FastAPI(title="PPT Analyzer", version="0.1.0", lifespan=lifespan)

_origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "http://localhost:3000,http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "embedder_loaded": EMBEDDER.get() is not None}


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
) -> dict:
    if not (file.filename or "").lower().endswith(".pptx"):
        raise HTTPException(415, "Please upload a .pptx file (PowerPoint 2007 or newer).")
    try:
        prof = get_profile(profile, custom_purpose=custom_purpose, rubric=rubric)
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
