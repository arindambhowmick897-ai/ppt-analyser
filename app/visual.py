"""Phase 2 visual & design analysis.

Two layers:
1. Geometry checks from the .pptx itself (always run): element alignment, title-position
   consistency, visual hierarchy, title-size consistency, elements off the slide.
2. Rendered checks (when LibreOffice is available): .pptx -> PDF (LibreOffice headless) ->
   slide images (PyMuPDF), then WCAG text contrast, colour palette, clutter, balance, and
   red bounding boxes drawn on the thumbnails.

Privacy: LibreOffice can only convert files, so the deck is written to a private temporary
directory (RAM-backed /dev/shm when available) for the few seconds of conversion and deleted
immediately afterwards, even on errors. Nothing is kept.
"""

from __future__ import annotations

import base64
import io
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.analyzer import DeckData, Flag, ShapeGeom, is_big_stat, is_label

log = logging.getLogger(__name__)

RENDER_WIDTH = 1280  # analysis resolution
THUMB_WIDTH = 960  # returned thumbnails
MAX_VISUAL_SLIDES = int(os.environ.get("MAX_VISUAL_SLIDES", "60"))
RENDER_TIMEOUT_S = int(os.environ.get("RENDER_TIMEOUT_S", "120"))
SEV_POINTS = {"high": 3, "medium": 2, "low": 1}
VISUAL_CODES = {
    "LOW_CONTRAST", "TOO_MANY_COLORS", "CLUTTERED", "UNBALANCED", "MISALIGNED", "TITLE_POSITION",
    "WEAK_HIERARCHY", "INCONSISTENT_TITLE_SIZES", "OFF_SLIDE", "TEXT_OFF_SLIDE",
}


# --------------------------------------------------------------------------- result container


@dataclass
class VisualResult:
    flags: list[Flag] = field(default_factory=list)
    criteria: dict[str, int] = field(default_factory=dict)
    rendered: bool = False
    reason: str | None = None
    palette: list[dict] = field(default_factory=list)
    images: dict[int, Image.Image] = field(default_factory=dict)  # slide index -> THUMB_WIDTH image
    render_ms: int | None = None
    polish: dict[int, int] = field(default_factory=dict)  # slide index -> 0-100, only with a taste model

    def summary(self) -> dict:
        out = {
            "rendered": self.rendered,
            "reason": self.reason,
            "palette": self.palette,
            "render_ms": self.render_ms,
        }
        if self.polish:
            out["visual_polish"] = int(round(sum(self.polish.values()) / len(self.polish)))
        return out


# --------------------------------------------------------------------------- rendering


def find_soffice() -> str | None:
    env = os.environ.get("SOFFICE_PATH")
    if env and Path(env).exists():
        return env
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/usr/bin/soffice",
        "/usr/lib/libreoffice/program/soffice",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ):
        if Path(candidate).exists():
            return candidate
    return None


_render_lock = threading.Lock()  # one LibreOffice profile = one conversion at a time


def _scratch_base() -> str | None:
    env = os.environ.get("RENDER_TMPDIR")
    if env:
        return env
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return str(shm)  # RAM-backed: the deck never touches a disk
    return None  # system temp dir


def render_pdf(data: bytes, soffice: str) -> bytes:
    """Convert .pptx bytes to PDF bytes with LibreOffice headless; deletes all temp files."""
    # LibreOffice settings only. One folder per process: a second LibreOffice using the same
    # folder (another worker, or a script run by hand) makes the conversion fail with exit 1.
    profile_dir = Path(tempfile.gettempdir()) / f"ppt-analyzer-lo-profile-{os.getpid()}"
    with _render_lock, tempfile.TemporaryDirectory(prefix="pptx-", dir=_scratch_base()) as work:
        src = Path(work) / "deck.pptx"
        src.write_bytes(data)
        cmd = [
            soffice,
            f"-env:UserInstallation={profile_dir.as_uri()}",
            "--headless", "--invisible", "--norestore", "--nolockcheck", "--nodefault", "--nologo",
            "--convert-to", "pdf:impress_pdf_Export",
            "--outdir", work, str(src),
        ]
        out = Path(work) / "deck.pdf"
        for attempt in range(2):  # one retry: a first failure is often a passing clash, not the deck
            try:
                proc = subprocess.run(cmd, capture_output=True, timeout=RENDER_TIMEOUT_S, check=False)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("Rendering timed out") from exc
            if out.exists():
                break
            log.warning("LibreOffice exit %s on attempt %d", proc.returncode, attempt + 1)
        if not out.exists():
            raise RuntimeError(f"LibreOffice produced no PDF (exit {proc.returncode})")
        return out.read_bytes()


def warm_up() -> None:
    """Convert a one-slide deck so LibreOffice creates its profile before the first visitor."""
    soffice = find_soffice()
    if not soffice:
        return
    from pptx import Presentation

    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[0]).shapes.title.text = "warm up"
    buf = io.BytesIO()
    prs.save(buf)
    t0 = time.perf_counter()
    try:
        render_pdf(buf.getvalue(), soffice)
        log.info("LibreOffice warm-up done in %.1fs", time.perf_counter() - t0)
    except Exception as exc:
        log.warning("LibreOffice warm-up failed: %s", exc)


def _rasterize(pdf: bytes, limit: int):
    """Yield (page_index, RGB ndarray at RENDER_WIDTH, text spans in pixel coords, page size px)."""
    import pymupdf

    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        for i, page in enumerate(doc):
            if i >= limit:
                break
            scale = RENDER_WIDTH / page.rect.width
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
            spans = []
            for block in page.get_text("dict")["blocks"]:
                for line in block.get("lines", []):
                    for sp in line.get("spans", []):
                        text = sp.get("text", "").strip()
                        if len(text) < 2:
                            continue
                        x0, y0, x1, y1 = sp["bbox"]
                        c = sp.get("color", 0)
                        spans.append({
                            "text": text,
                            "size": sp.get("size", 0.0),
                            "bold": bool(sp.get("flags", 0) & 16),
                            "rgb": ((c >> 16) & 255, (c >> 8) & 255, c & 255),
                            "bbox": (x0 * scale, y0 * scale, x1 * scale, y1 * scale),
                        })
            words = [(w[0] * scale, w[1] * scale, w[2] * scale, w[3] * scale, w[4]) for w in page.get_text("words")]
            yield i, img, spans, words, (pix.width, pix.height)


def _line_starts(words: list[tuple]) -> list[tuple[float, float, float]]:
    """Left x of each visible text line (first word of each line), with its vertical extent."""
    rows: dict[int, tuple] = {}
    for x0, y0, x1, y1, _ in words:
        key = round((y0 + y1) / 2 / 4)  # words on the same baseline band
        if key not in rows or x0 < rows[key][0]:
            rows[key] = (x0, y0, y1)
    return sorted(rows.values())


def _text_alignment(slide_no: int, words: list[tuple], size_px: tuple[int, int]) -> Flag | None:
    """Flag text lines whose left edges are a few pixels apart: clearly meant to line up, but don't.
    Gaps of ~1.2%+ of the width are deliberate indents (bullet levels, inset panels) and are ignored."""
    w, h = size_px
    starts = _line_starts(words)
    if len(starts) < 3:
        return None
    # Group line starts into edges (lines within 2 px share an edge).
    edges: list[list[tuple]] = []
    for st in starts:
        if edges and st[0] - edges[-1][-1][0] <= 2:
            edges[-1].append(st)
        else:
            edges.append([st])
    edges = [e for e in edges if len(e) >= 2]
    worst = None
    for a, b in zip(edges, edges[1:]):
        gap = (b[0][0] - a[-1][0]) / w
        if 0.004 < gap < 0.012 and (worst is None or gap > worst[0]):
            worst = (gap, a + b)
    if not worst:
        return None
    gap, lines = worst
    x0 = min(st[0] for st in lines) / w
    y0 = min(st[1] for st in lines) / h
    y1 = max(st[2] for st in lines) / h
    return Flag(
        "MISALIGNED", "low",
        f"Text lines start {gap * 1920:.0f} px apart (at 1920 px wide): nearly, but not exactly, aligned.",
        "Snap these text blocks to the same left edge (use Align Left or guides).",
        slide_no, [round(x0, 4), round(y0, 4), round(gap + 0.02, 4), round(y1 - y0, 4)],
    )


# --------------------------------------------------------------------------- colour helpers


def _linear(c: np.ndarray) -> np.ndarray:
    c = c / 255.0
    return np.where(c <= 0.03928, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def luminance(rgb) -> float:
    r, g, b = _linear(np.asarray(rgb, dtype=float))
    return float(0.2126 * r + 0.7152 * g + 0.0722 * b)


def contrast_ratio(a, b) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return round((hi + 0.05) / (lo + 0.05), 2)


def _hex(rgb) -> str:
    return "#{:02X}{:02X}{:02X}".format(*(int(v) for v in rgb))


def kmeans(pixels: np.ndarray, k: int, iters: int = 12, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Tiny k-means (k-means++ init) so we don't need scikit-learn. Returns (centers, counts)."""
    pixels = pixels.astype(np.float32)
    n = len(pixels)
    k = max(1, min(k, n))
    rng = np.random.default_rng(seed)
    centers = [pixels[rng.integers(n)]]
    for _ in range(1, k):
        d2 = np.min(((pixels[:, None, :] - np.array(centers)[None]) ** 2).sum(-1), axis=1)
        total = d2.sum()
        idx = rng.integers(n) if total == 0 else rng.choice(n, p=d2 / total)
        centers.append(pixels[idx])
    centers = np.array(centers)
    for _ in range(iters):
        labels = np.argmin(((pixels[:, None, :] - centers[None]) ** 2).sum(-1), axis=1)
        for j in range(k):
            members = pixels[labels == j]
            if len(members):
                centers[j] = members.mean(0)
    labels = np.argmin(((pixels[:, None, :] - centers[None]) ** 2).sum(-1), axis=1)
    return centers, np.bincount(labels, minlength=k)


def _hsv(pixels: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    p = pixels.astype(np.float32) / 255.0
    mx, mn = p.max(1), p.min(1)
    diff = mx - mn
    s = np.where(mx > 0, diff / np.maximum(mx, 1e-6), 0)
    r, g, b = p[:, 0], p[:, 1], p[:, 2]
    safe = np.maximum(diff, 1e-6)
    h = np.select(
        [diff == 0, mx == r, mx == g],
        [0.0, ((g - b) / safe) % 6, (b - r) / safe + 2],
        (r - g) / safe + 4,
    ) * 60.0
    return h, s, mx


def _image_mask(shape_geoms: list[ShapeGeom], w: int, h: int) -> np.ndarray:
    mask = np.zeros((h, w), dtype=bool)
    for g in shape_geoms:
        if g.kind != "picture":
            continue
        x, y, bw, bh = g.bbox
        x0, y0 = max(0, int(x * w)), max(0, int(y * h))
        x1, y1 = min(w, int((x + bw) * w)), min(h, int((y + bh) * h))
        if x1 > x0 and y1 > y0:
            mask[y0:y1, x0:x1] = True
    return mask


def _small(img: np.ndarray, w: int) -> np.ndarray:
    h = max(1, round(img.shape[0] * w / img.shape[1]))
    return np.asarray(Image.fromarray(img).resize((w, h), Image.BILINEAR))


# --------------------------------------------------------------------------- rendered checks


_NUMBER_ONLY_RE = re.compile(r"[\W_]*\d{1,3}[\W_]*")


def _contrast_check(slide_no: int, img: np.ndarray, spans: list[dict], size_px: tuple[int, int]) -> tuple[list[Flag], int, int]:
    """WCAG contrast of each text span vs. the pixels actually behind it."""
    w, h = size_px
    failures = []
    total_chars = ok_chars = 0
    for sp in spans:
        x0, y0, x1, y1 = (int(round(v)) for v in sp["bbox"])
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
        if x1 - x0 < 3 or y1 - y0 < 3:
            continue
        if _NUMBER_ONLY_RE.fullmatch(sp["text"].strip()):
            continue  # faded card numbers ("01", "02") are decoration, not text to read
        region = img[y0:y1, x0:x1].reshape(-1, 3).astype(np.float32)
        text_rgb = np.array(sp["rgb"], dtype=np.float32)
        dist = np.linalg.norm(region - text_rgb, axis=1)
        background = np.median(region[dist >= np.percentile(dist, 50)], axis=0)
        ratio = contrast_ratio(sp["rgb"], background)
        large = sp["size"] >= 24 or (sp["bold"] and sp["size"] >= 18.66)
        need = 3.0 if large else 4.5
        n = len(sp["text"])
        total_chars += n
        if ratio >= need:
            ok_chars += n
        else:
            failures.append((ratio, need, sp, background, (x0 / w, y0 / h, (x1 - x0) / w, (y1 - y0) / h)))
    flags = []
    if failures:
        worst = min(failures, key=lambda f: f[0] / f[1])
        ratio, need, sp, bg, box = worst
        flags.append(Flag(
            "LOW_CONTRAST", "high" if ratio < 2.0 else "medium",
            f"{len(failures)} text element(s) below WCAG contrast; worst {ratio}:1 (needs {need:g}:1), "
            f"{_hex(sp['rgb'])} text on {_hex(bg)}: \"{sp['text'][:40]}\".",
            "Use dark text on light backgrounds (or the reverse); add a solid overlay behind text on photos.",
            slide_no, [round(v, 4) for v in box],
        ))
    return flags, total_chars, ok_chars


def visual_groups(shapes: list[ShapeGeom]) -> int:
    """How many separate things the eye sees: shapes that overlap (a card's background and the
    icon, heading and text on it) merge into one group, so a tidy grid of cards counts per card."""
    boxes = [g.bbox for g in shapes]
    parent = list(range(len(boxes)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    pad = 0.004  # touching edges count as one group
    for i, a in enumerate(boxes):
        for j in range(i + 1, len(boxes)):
            b = boxes[j]
            if (a[0] - pad < b[0] + b[2] and b[0] - pad < a[0] + a[2]
                    and a[1] - pad < b[1] + b[3] and b[1] - pad < a[1] + a[3]):
                parent[find(i)] = find(j)
    return len({find(i) for i in range(len(boxes))})


# Grouped, not raw, counts: 5 cards in a row is 5 things to look at, not 25.
MAX_GROUPS = 9
MIN_WHITESPACE = 0.30


def _layout_metrics(img: np.ndarray, picture_mask_small: np.ndarray) -> dict:
    """Whitespace and visual balance on a 320 px-wide grayscale copy."""
    small = _small(img, 320).astype(np.float32)
    gray = small @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    edges = (gx + gy) > 40
    # Dilate edges ~2 px so glyphs/shapes count as occupied area.
    occ = edges.copy()
    for dy in (-2, -1, 1, 2):
        occ |= np.roll(edges, dy, axis=0)
    for dx in (-2, -1, 1, 2):
        occ |= np.roll(occ, dx, axis=1)
    occ |= picture_mask_small
    non_picture = ~picture_mask_small
    whitespace = float(1 - occ[non_picture].mean()) if non_picture.mean() > 0.3 else None
    ink = occ.mean()
    cx = extent = None
    if ink > 0.03:
        ys, xs = np.nonzero(occ)
        cx = float(xs.mean() / occ.shape[1])
        lo, hi = np.percentile(xs, [3, 97])
        extent = float((hi - lo) / occ.shape[1])
    return {"whitespace": whitespace, "center_x": cx, "extent": extent, "ink": float(ink)}


def _palette(samples: list[np.ndarray]) -> tuple[list[dict], int]:
    if not samples:
        return [], 0
    px = np.concatenate(samples)
    if len(px) > 60_000:
        px = px[np.random.default_rng(0).choice(len(px), 60_000, replace=False)]
    centers, counts = kmeans(px, 6)
    order = np.argsort(-counts)
    palette = [{"hex": _hex(centers[i]), "share": round(float(counts[i] / counts.sum()), 3)} for i in order if counts[i]]
    return palette, _distinct_hues(px)


def _distinct_hues(px: np.ndarray) -> int:
    """Count clearly different accent colours: cluster saturated pixels, keep clusters with a
    meaningful share, then merge clusters whose hues are within 18 degrees."""
    h, s, v = _hsv(px)
    chroma = px[(s >= 0.35) & (v >= 0.30)]
    if len(chroma) < 0.005 * len(px) or len(chroma) < 50:
        return 0
    if len(chroma) > 20_000:
        chroma = chroma[np.random.default_rng(1).choice(len(chroma), 20_000, replace=False)]
    centers, counts = _kmeans_safe(chroma, 10)
    share = counts / counts.sum()
    hues = sorted(float(_hsv(centers[i:i + 1])[0][0]) for i in range(len(centers)) if share[i] >= 0.04)
    groups: list[float] = []
    for hue in hues:
        if not any(min(abs(hue - g), 360 - abs(hue - g)) < 18 for g in groups):
            groups.append(hue)
    return len(groups)


def _kmeans_safe(px: np.ndarray, k: int):
    return kmeans(px, min(k, len(np.unique(px, axis=0))))


# --------------------------------------------------------------------------- geometry checks (no rendering needed)


def _union(boxes: list[list[float]]) -> list[float]:
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]


def geometry_checks(deck: DeckData, rendered: bool = False) -> list[Flag]:
    flags: list[Flag] = []
    slides = deck.slides
    width_px = 1920  # report offsets in pixels of a Full-HD projector

    for s in slides:
        content = [g for g in s.shapes if not g.is_furniture and g.kind != "other" and (g.bbox[2] > 0.03 or g.bbox[3] > 0.03)]

        # Off-slide elements
        for g in s.shapes:
            x, y, w, h = g.bbox
            covers_slide = w >= 0.9 and h >= 0.9
            out = x < -0.01 or y < -0.01 or x + w > 1.01 or y + h > 1.01
            text_like = g.kind in {"text", "title", "table"}
            if rendered and text_like:
                continue  # an oversized box is harmless unless its words are cut off (TEXT_OFF_SLIDE)
            if out and not (g.kind == "picture" and covers_slide) and not g.is_furniture:
                flags.append(Flag(
                    "OFF_SLIDE", "medium" if text_like else "low",
                    f"{_element_phrase(g.kind)} extends beyond the slide edge and will be cut off.",
                    "Move or resize it so it sits fully inside the slide.", s.index,
                    [max(0.0, x), max(0.0, y), min(1.0, x + w) - max(0.0, x), min(1.0, y + h) - max(0.0, y)],
                ))
                break

        # Near-miss alignment: edges almost, but not exactly, lined up.
        worst = None
        # Text boxes have invisible edges and insets, so text alignment is judged on the rendered
        # text instead (_text_alignment). Here: pictures, charts and tables, whose box is visible.
        solid = [g for g in content if g.kind in {"picture", "chart", "table", "group"}]
        for i in range(len(solid)):
            for j in range(i + 1, len(solid)):
                a, b = solid[i].bbox, solid[j].bbox
                pairs = [(a[0], b[0]), (a[0] + a[2], b[0] + b[2]), (a[0] + a[2] / 2, b[0] + b[2] / 2)]
                for p, q in pairs:
                    d = abs(p - q)
                    # Below ~0.6% of the width (~12 px at 1920) box edges differ from what the eye sees.
                    if 0.006 < d < 0.02 and (worst is None or d > worst[0]):
                        worst = (d, a, b)
        if worst:
            d, a, b = worst
            flags.append(Flag(
                "MISALIGNED", "low",
                f"Elements are nearly aligned but off by ~{d * width_px:.0f} px.",
                "Snap related elements to the same left edge or centre (use Align tools / guides).",
                s.index, _union([a, b]),
            ))

        # Visual hierarchy: title must be clearly bigger than body text.
        title_sizes = [r.size_pt for r in s.runs if r.is_title and r.size_pt]
        body_sizes = [r.size_pt for r in s.runs if not r.is_title and not r.is_furniture and r.size_pt
                      and not is_big_stat(r.text) and not is_label(r.text)]
        if title_sizes and body_sizes and max(title_sizes) <= max(body_sizes) * 1.1:
            flags.append(Flag(
                "WEAK_HIERARCHY", "low",
                f"Title ({max(title_sizes):g} pt) is not clearly larger than body text ({max(body_sizes):g} pt).",
                "Make titles at least ~1.3x the body size, or reduce body text, so the hierarchy is obvious.",
                s.index, s.title_bbox,
            ))

    # Title position consistency across content slides (skip the cover slide).
    body_slides = slides[1:-1] if len(slides) > 2 else slides[1:]  # cover and closing slides differ by design
    titled = [s for s in body_slides if s.title_bbox]
    if len(titled) >= 3:
        med_x = median(s.title_bbox[0] for s in titled)
        med_y = median(s.title_bbox[1] for s in titled)
        for s in titled:
            dx, dy = abs(s.title_bbox[0] - med_x), abs(s.title_bbox[1] - med_y)
            if dx > 0.03 or dy > 0.04:
                flags.append(Flag(
                    "TITLE_POSITION", "low",
                    f"Title sits in a different spot from most slides (shifted ~{max(dx, dy) * width_px:.0f} px).",
                    "Keep titles in the same position on every content slide (use the layout's title placeholder).",
                    s.index, s.title_bbox,
                ))

    # Title size consistency
    sizes = []
    for s in slides[1:]:
        ts = [r.size_pt for r in s.runs if r.is_title and r.size_pt]
        if ts:
            sizes.append(round(max(ts)))
    distinct = sorted(set(sizes))
    if len(sizes) >= 4 and len(distinct) > 2:
        flags.append(Flag(
            "INCONSISTENT_TITLE_SIZES", "low",
            f"Slide titles use {len(distinct)} different sizes ({', '.join(f'{v} pt' for v in distinct[:6])}).",
            "Use one title size across all content slides.",
        ))
    return flags


# --------------------------------------------------------------------------- orchestration


def run_visual(data: bytes | None, deck: DeckData) -> VisualResult:
    """Run geometry checks always; rendered checks if data is given and LibreOffice exists."""
    result = VisualResult()
    if data is None:
        result.reason = "Visual rendering disabled."
    else:
        soffice = find_soffice()
        if not soffice:
            result.reason = "LibreOffice is not installed on the server, so slide rendering was skipped."
        else:
            try:
                _rendered_checks(data, deck, soffice, result)
            except Exception as exc:  # never fail the whole audit because rendering failed
                log.warning("Visual rendering failed: %s", exc)
                result.reason = "Slide rendering failed; showing content and layout checks only."
                result.images.clear()
                result.flags.clear()  # drop partial rendered-check flags
                result.criteria.clear()
    result.flags = geometry_checks(deck, rendered=result.rendered) + result.flags
    _consolidate_template_issues(result, len(deck.slides))

    # Design score from all visual-layer flags (normalized per 10 slides).
    n = max(1, len(deck.slides))
    pts = sum(SEV_POINTS[f.severity] for f in result.flags if f.code != "LOW_CONTRAST")
    result.criteria["design"] = int(max(0, min(100, round(100 - pts * 6 * 10 / max(10, n)))))
    return result


def _consolidate_template_issues(result: VisualResult, n_slides: int) -> None:
    """A layout issue repeated on many slides comes from the template: report it once, deck-wide."""
    for code, fix in (("MISALIGNED", "Fix it once in the slide master / layout so titles and body text share one left edge."),):
        hits = [f for f in result.flags if f.code == code and f.slide]
        if len(hits) >= max(3, 0.4 * n_slides):
            slides = sorted({f.slide for f in hits})
            result.flags = [f for f in result.flags if f not in hits]
            shown = ", ".join(map(str, slides[:10])) + (" ..." if len(slides) > 10 else "")
            result.flags.append(Flag(
                code, "low",
                f"The same near-miss alignment repeats on {len(slides)} slides ({shown}); it comes from the template.",
                fix,
            ))


def _rendered_checks(data: bytes, deck: DeckData, soffice: str, result: VisualResult) -> None:
    t0 = time.perf_counter()
    pdf = render_pdf(data, soffice)
    slides = deck.slides
    limit = min(MAX_VISUAL_SLIDES, len(slides))
    total_chars = ok_chars = 0
    samples: list[np.ndarray] = []
    pages = 0

    for i, img, spans, words, size_px in _rasterize(pdf, limit):
        pages += 1
        s = slides[i]  # LibreOffice skips hidden slides, matching deck.slides order
        h, w = img.shape[:2]

        cflags, tc, oc = _contrast_check(s.index, img, spans, size_px)
        result.flags.extend(cflags)
        total_chars += tc
        ok_chars += oc

        aligned = _text_alignment(s.index, words, size_px)
        if aligned:
            result.flags.append(aligned)

        # Use visible words, not spans: spans include padding spaces that may run off the edge.
        cut = [wd for wd in words if wd[2] > w + 2 or wd[3] > h + 2 or wd[0] < -2 or wd[1] < -2]
        if cut:
            x0 = max(0.0, min(wd[0] for wd in cut) / w)
            y0 = max(0.0, min(wd[1] for wd in cut) / h)
            box = [round(x0, 4), round(y0, 4), round(1 - x0, 4), round(1 - y0, 4)]
            result.flags.append(Flag(
                "TEXT_OFF_SLIDE", "high",
                f"{len(cut)} word(s) run past the slide edge and are cut off, e.g. \"{cut[0][4][:30]}\".",
                "Shorten the text or enlarge its box so all of it is visible.", s.index, box,
            ))

        small = _small(img, 320)
        pmask = _image_mask(s.shapes, small.shape[1], small.shape[0])
        m = _layout_metrics(img, pmask)
        non_furniture = [g for g in s.shapes if not g.is_furniture and not (g.kind == "other" and g.bbox[2] * g.bbox[3] < 0.01)
                         and not (g.bbox[2] >= 0.9 and g.bbox[3] >= 0.9)]  # full-slide backgrounds are not content
        groups = visual_groups(non_furniture)
        cramped = m["whitespace"] is not None and m["whitespace"] < MIN_WHITESPACE and s.word_count
        if cramped or groups > MAX_GROUPS:
            ws = (f"{groups} separate groups of content" if groups > MAX_GROUPS
                  else f"only {m['whitespace'] * 100:.0f}% empty space")
            result.flags.append(Flag(
                "CLUTTERED", "medium", f"Slide looks crowded ({ws}).",
                "Remove decorative elements, cut text, or split the content; aim for ~40% empty space.", s.index,
            ))
        # Left-aligned text is normal; only flag content squeezed into one strip of the slide.
        if m["center_x"] is not None and abs(m["center_x"] - 0.5) > 0.2 and m["extent"] < 0.38 and s.word_count:
            side = "left" if m["center_x"] < 0.5 else "right"
            result.flags.append(Flag(
                "UNBALANCED", "low", f"Visual weight is concentrated on the {side} side.",
                "Balance the layout: spread content across the slide or add a visual on the empty side.", s.index,
            ))

        sample = _small(img, 80)
        smask = _image_mask(s.shapes, sample.shape[1], sample.shape[0])
        samples.append(sample[~smask].reshape(-1, 3))

        thumb_h = round(h * THUMB_WIDTH / w)
        result.images[s.index] = Image.fromarray(img).resize((THUMB_WIDTH, thumb_h), Image.LANCZOS)

    if pages != len(slides):
        log.info("Rendered %s pages for %s visible slides (limit %s)", pages, len(slides), limit)
    if pages < len(slides):
        result.reason = f"Rendered checks cover the first {pages} of {len(slides)} slides."

    result.palette, hue_groups = _palette(samples)
    if hue_groups > 4:
        result.flags.append(Flag(
            "TOO_MANY_COLORS", "low", f"About {hue_groups} distinct accent colours are used across the deck.",
            "Stick to one primary and one or two accent colours, plus neutrals.",
        ))
    if total_chars:
        result.criteria["contrast"] = int(round(100 * ok_chars / total_chars))
    result.rendered = True
    result.render_ms = round((time.perf_counter() - t0) * 1000)
    _taste_polish(result)


def _taste_polish(result: VisualResult) -> None:
    """Optional learned 'Visual polish' criterion (app/taste.py). Skipped, changing nothing, when no
    taste model is installed.

    Scored at a small weight (5%). v1 was kept out of the score because it marked down modern
    dark-theme decks; v2, trained on the same content re-laid in modern themes, no longer does."""
    from app import taste

    polish = taste.score_slides(result.images)
    if polish:
        result.polish = polish
        result.criteria["visual_polish"] = int(round(sum(polish.values()) / len(polish)))


# --------------------------------------------------------------------------- red boxes


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def number_flags(flags: list[dict]) -> None:
    """Give each flag that has a bbox a marker number (1, 2, ...), in flag order."""
    n = 0
    for f in flags:
        if f.get("bbox"):
            n += 1
            f["marker"] = n


def annotate(img: Image.Image, flags: list[dict]) -> Image.Image:
    """Draw numbered red boxes for flags that have a bbox (used for the PDF report); sets markers."""
    img = img.copy()
    draw = ImageDraw.Draw(img)
    W, H = img.size
    stroke = max(3, W // 300)
    font = _font(max(14, W // 45))
    number_flags(flags)
    boxes: dict[tuple, list[int]] = defaultdict(list)
    for f in flags:
        if f.get("bbox") and f.get("marker"):
            boxes[tuple(f["bbox"])].append(f["marker"])
    placed: list[tuple[float, float, float, float]] = []  # label rectangles already drawn
    for (x, y, w, h), markers in boxes.items():
        x0, y0 = max(0, x * W), max(0, y * H)
        x1, y1 = min(W - 1, (x + w) * W), min(H - 1, (y + h) * H)
        if x1 <= x0 or y1 <= y0:
            continue
        draw.rectangle([x0, y0, x1, y1], outline=(230, 30, 30), width=stroke)
        label = ",".join(str(m) for m in markers)
        tb = draw.textbbox((0, 0), label, font=font)
        pad = 5
        lw, lh = tb[2] - tb[0] + 2 * pad, tb[3] - tb[1] + 2 * pad
        if y0 >= lh:
            lx, ly = x0, y0 - lh  # above the box
        elif x0 >= lw + 2:
            lx, ly = x0 - lw - 2, y0  # left of the box, so it doesn't cover the content
        else:
            lx, ly = x0, y0
        # Slide right past any label already drawn there (boxes sharing a corner).
        while any(lx < px1 and lx + lw > px0 and ly < py1 and ly + lh > py0 for px0, py0, px1, py1 in placed):
            lx += lw + 3
        lx = min(lx, W - lw)
        placed.append((lx, ly, lx + lw, ly + lh))
        draw.rectangle([lx, ly, lx + lw, ly + lh], fill=(230, 30, 30))
        draw.text((lx + pad - tb[0], ly + pad - tb[1]), label, fill="white", font=font)
    return img


def to_data_url(img: Image.Image, quality: int = 80) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def attach_thumbnails(result: VisualResult, slides_out: list[dict]) -> None:
    for s in slides_out:
        img = result.images.get(s["index"])
        if img is not None:
            # Clean slide image: the web page draws the marks itself (as red pen over the image),
            # and the PDF builder draws boxes from the same bboxes.
            number_flags(s["flags"])
            s["thumbnail"] = to_data_url(img)
        if s["index"] in result.polish:
            s["visual_polish"] = result.polish[s["index"]]
    result.images.clear()  # free memory as soon as thumbnails are encoded


def _element_phrase(kind: str) -> str:
    """'A picture', 'An image', or 'An element' for shapes of no particular kind."""
    if not kind or kind == "other":
        return "An element"
    return f"{'An' if kind[0].lower() in 'aeiou' else 'A'} {kind} element"
