"""Render .pptx decks to slide PNGs (~512 px wide) for taste-judge training.

Uses the app's own LibreOffice path (app.visual.render_pdf) and PyMuPDF, so training images look
exactly like what the live site scores.

    uv run python -m training.taste.render DECKS_DIR OUT_DIR [--width 512] [--limit-slides 40]

Writes OUT_DIR/<deck_id>/s001.png ... and OUT_DIR/manifest.csv
(deck_id, deck_file, slide, page, path). deck_id is a short hash of the file name so odd
characters in Zenodo file names never reach the file system.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import logging
import sys
from pathlib import Path

from PIL import Image

from app.visual import find_soffice, render_pdf

log = logging.getLogger("taste.render")
WIDTH = 512


def deck_id(path: Path) -> str:
    return hashlib.sha1(path.name.encode("utf-8")).hexdigest()[:12]


def visible_slide_numbers(data: bytes) -> list[int]:
    """1-based numbers of slides LibreOffice will export (hidden slides are skipped)."""
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    return [i for i, s in enumerate(prs.slides, start=1) if s._element.get("show") not in ("0", "false")]


def pdf_to_images(pdf: bytes, width: int = WIDTH, limit: int | None = None) -> list[Image.Image]:
    import pymupdf

    out = []
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        for i, page in enumerate(doc):
            if limit is not None and i >= limit:
                break
            scale = width / page.rect.width
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            out.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    return out


def render_deck(data: bytes, width: int = WIDTH, limit: int | None = None, soffice: str | None = None) -> dict[int, Image.Image]:
    """{slide number (1-based, as in the .pptx): image} for every visible slide."""
    soffice = soffice or find_soffice()
    if not soffice:
        raise RuntimeError("LibreOffice (soffice) not found; install it or set SOFFICE_PATH.")
    numbers = visible_slide_numbers(data)
    images = pdf_to_images(render_pdf(data, soffice), width, limit)
    return dict(zip(numbers, images))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("decks", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--width", type=int, default=WIDTH)
    ap.add_argument("--limit-slides", type=int, default=40, help="max slides per deck")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    decks = sorted(p for p in args.decks.rglob("*.pptx") if not p.name.startswith("~$"))
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for n, path in enumerate(decks, 1):
        did = deck_id(path)
        try:
            images = render_deck(path.read_bytes(), args.width, args.limit_slides)
        except Exception as exc:
            log.warning("[%d/%d] skip %s: %s", n, len(decks), path.name, exc)
            continue
        (args.out / did).mkdir(exist_ok=True)
        for page, (slide, img) in enumerate(images.items(), 1):
            rel = f"{did}/s{slide:03d}.png"
            img.save(args.out / rel, optimize=True)
            rows.append({"deck_id": did, "deck_file": path.name, "slide": slide, "page": page, "path": rel})
        log.info("[%d/%d] %s: %d slides", n, len(decks), path.name, len(images))
    with open(args.out / "manifest.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["deck_id", "deck_file", "slide", "page", "path"])
        w.writeheader()
        w.writerows(rows)
    log.info("%d slide images from %d decks -> %s", len(rows), len(decks), args.out)
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
