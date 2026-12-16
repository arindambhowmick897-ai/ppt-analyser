"""Phase 1 content & structure analysis of a .pptx, entirely in memory.

Pipeline: bytes -> extract_deck() -> run_checks() + match_sections() -> score() -> report dict.
Nothing here touches the filesystem except loading the bundled embedding model.
"""

from __future__ import annotations

import io
import logging
import math
import os
import re
import threading
import time
import zipfile
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

import textstat
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.shapes.picture import Picture
from pptx.shapes.placeholder import PlaceholderPicture

from app.profiles import Profile, Section

log = logging.getLogger(__name__)

EMU_PER_INCH = 914_400
EMU_PER_PT = 12_700

# Upload safety limits (zip-bomb / abuse protection).
MAX_UNCOMPRESSED_BYTES = 600 * 1024 * 1024
MAX_ZIP_ENTRIES = 10_000
MAX_SLIDES = 300

TITLE_TYPES = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.VERTICAL_TITLE}
FURNITURE_TYPES = {PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.DATE}
POWERPOINT_DEFAULT_PT = 18.0
VECTOR_IMAGE_TYPES = {"image/x-emf", "image/x-wmf", "image/svg+xml", "image/emf", "image/wmf"}

WORD_RE = re.compile(r"[A-Za-z0-9À-ɏ]+(?:['’\-][A-Za-z0-9À-ɏ]+)*")

SEVERITY_WEIGHT = {"high": 3.0, "medium": 2.0, "low": 1.0}


class InvalidDeckError(ValueError):
    """The upload is not a readable, safe .pptx file."""


# --------------------------------------------------------------------------- data model


@dataclass
class Flag:
    code: str
    severity: str  # high | medium | low
    message: str
    fix: str
    slide: int | None = None  # 1-based; None = deck-wide
    # Normalized [x, y, w, h] as fractions of slide size, for red boxes on thumbnails (Phase 2).
    bbox: list[float] | None = None


@dataclass
class TextRunInfo:
    text: str
    size_pt: float | None
    font: str | None
    is_title: bool
    is_furniture: bool
    bbox: list[float] | None
    bold: bool = False


@dataclass
class ImageInfo:
    px_w: int
    px_h: int
    effective_dpi: float | None
    distortion: float | None  # 0.0 = native aspect ratio
    bbox: list[float] | None


@dataclass
class ShapeGeom:
    # Normalized [x, y, w, h]; NOT clipped, so values outside 0..1 mean "off the slide".
    bbox: list[float]
    kind: str  # title | text | picture | chart | table | group | other
    is_furniture: bool


@dataclass
class SlideData:
    index: int
    title: str | None
    title_text_lines: list[str] = field(default_factory=list)
    body_paragraphs: list[str] = field(default_factory=list)
    runs: list[TextRunInfo] = field(default_factory=list)
    images: list[ImageInfo] = field(default_factory=list)
    chart_count: int = 0
    table_count: int = 0
    has_notes: bool = False
    largest_text_bbox: list[float] | None = None
    shapes: list[ShapeGeom] = field(default_factory=list)
    title_bbox: list[float] | None = None

    @property
    def body_text(self) -> str:
        return "\n".join(self.body_paragraphs)

    @property
    def word_count(self) -> int:
        return len(WORD_RE.findall(self.body_text)) + len(WORD_RE.findall(self.title or ""))

    @property
    def bullet_count(self) -> int:
        return len(self.body_paragraphs)

    @property
    def is_empty(self) -> bool:
        return not self.title and not self.body_paragraphs and not self.images and not self.chart_count and not self.table_count


@dataclass
class DeckData:
    slides: list[SlideData]
    total_slides: int
    hidden_slides: int
    slide_w: int
    slide_h: int


# --------------------------------------------------------------------------- extraction


def _validate_zip(data: bytes) -> None:
    if not data.startswith(b"PK"):
        raise InvalidDeckError("File is not a .pptx (expected a PowerPoint Open XML file).")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise InvalidDeckError("File has too many internal parts to process safely.")
            if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED_BYTES:
                raise InvalidDeckError("File expands to more than 600 MB; refusing to process it.")
            if "ppt/presentation.xml" not in zf.namelist():
                raise InvalidDeckError("File is a zip archive but not a PowerPoint presentation.")
    except zipfile.BadZipFile as exc:
        raise InvalidDeckError("File is corrupted or not a .pptx.") from exc


def _norm_bbox(shape, slide_w: int, slide_h: int) -> list[float] | None:
    try:
        left, top, width, height = shape.left, shape.top, shape.width, shape.height
    except Exception:
        return None
    if None in (left, top, width, height) or not slide_w or not slide_h:
        return None
    return [round(left / slide_w, 4), round(top / slide_h, 4), round(width / slide_w, 4), round(height / slide_h, 4)]


def _ph_type(shape):
    try:
        if shape.is_placeholder:
            return shape.placeholder_format.type
    except Exception:
        pass
    return None


def _first_sz(element, xpath: str) -> float | None:
    try:
        vals = element.xpath(xpath)
    except Exception:
        return None
    for v in vals:
        try:
            return int(v) / 100.0  # sz is in hundredths of a point
        except (TypeError, ValueError):
            continue
    return None


class _SizeResolver:
    """Resolve the effective font size of a run by walking PowerPoint's inheritance chain:
    run -> paragraph -> shape lstStyle -> layout/master placeholder lstStyle -> master txStyles
    -> presentation defaultTextStyle -> 18 pt; then apply normAutofit fontScale."""

    def __init__(self, prs):
        self._prs_el = prs._element
        self._cache: dict[tuple, float | None] = {}

    def _base_chain(self, shape) -> list:
        chain, cur = [], shape
        for _ in range(3):
            try:
                cur = cur._base_placeholder
            except Exception:
                break
            if cur is None:
                break
            chain.append(cur)
        return chain

    def resolve(self, shape, paragraph, run, slide, ph_type) -> float | None:
        if run is not None and run.font.size is not None:
            size = run.font.size.pt
        elif paragraph.font.size is not None:
            size = paragraph.font.size.pt
        else:
            size = self._inherited(shape, paragraph.level + 1, slide, ph_type)
        if size is None:
            return None
        return round(size * self._font_scale(shape), 1)

    def _inherited(self, shape, lvl: int, slide, ph_type) -> float | None:
        lst_xpath = f"./p:txBody/a:lstStyle/a:lvl{lvl}pPr/a:defRPr/@sz"
        sz = _first_sz(shape._element, lst_xpath)
        if sz:
            return sz
        if ph_type is not None:
            for base in self._base_chain(shape):
                sz = _first_sz(base._element, lst_xpath)
                if sz:
                    return sz
            master = slide.slide_layout.slide_master
            style = "titleStyle" if ph_type in TITLE_TYPES else "bodyStyle"
            key = (id(master), style, lvl)
            if key not in self._cache:
                self._cache[key] = _first_sz(master._element, f"./p:txStyles/p:{style}/a:lvl{lvl}pPr/a:defRPr/@sz")
            if self._cache[key]:
                return self._cache[key]
        key = ("default", lvl)
        if key not in self._cache:
            self._cache[key] = _first_sz(self._prs_el, f"./p:defaultTextStyle/a:lvl{lvl}pPr/a:defRPr/@sz")
        return self._cache[key] or POWERPOINT_DEFAULT_PT

    @staticmethod
    def _font_scale(shape) -> float:
        try:
            vals = shape._element.xpath("./p:txBody/a:bodyPr/a:normAutofit/@fontScale")
            if vals:
                return max(0.1, int(vals[0]) / 100_000)
        except Exception:
            pass
        return 1.0


def _iter_shapes(shapes):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            # Group children use the group's coordinate space; report the group's box for them.
            # Nested groups recurse; only the outermost group's box is in slide coordinates.
            for child, _inner_group in _iter_shapes(shape.shapes):
                yield child, shape
        else:
            yield shape, None


def _image_info(shape, bbox) -> ImageInfo | None:
    try:
        image = shape.image
        if image.content_type in VECTOR_IMAGE_TYPES:
            return None
        px_w, px_h = image.size
    except Exception:
        return None
    if not px_w or not px_h or not shape.width or not shape.height:
        return None
    crop_lr = (getattr(shape, "crop_left", 0) or 0) + (getattr(shape, "crop_right", 0) or 0)
    crop_tb = (getattr(shape, "crop_top", 0) or 0) + (getattr(shape, "crop_bottom", 0) or 0)
    vis_w = px_w * max(0.01, 1 - crop_lr)
    vis_h = px_h * max(0.01, 1 - crop_tb)
    disp_w_in = shape.width / EMU_PER_INCH
    disp_h_in = shape.height / EMU_PER_INCH
    dpi = min(vis_w / disp_w_in, vis_h / disp_h_in) if disp_w_in > 0 and disp_h_in > 0 else None
    distortion = abs((vis_w / vis_h) / (shape.width / shape.height) - 1)
    return ImageInfo(px_w, px_h, round(dpi, 1) if dpi else None, round(distortion, 3), bbox)


_PUA_RE = re.compile("[\ue000-\uf8ff]")


def _clean(text: str) -> str:
    """Drop symbol-font bullet glyphs (private-use code points) and collapse runs of spaces."""
    return " ".join(_PUA_RE.sub("", text).split())


def _is_manual_footer(shape, ph_type, bbox) -> bool:
    """A plain text box in the bottom strip (e.g. 'Dept. of ECE | Project name | 6/14') acts as a footer."""
    if ph_type is not None or not bbox or not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
        return False
    return bbox[1] >= 0.86 and bbox[3] <= 0.1 and len(WORD_RE.findall(shape.text_frame.text)) <= 25


def _collect_geometry(slide, sd: SlideData, slide_w: int, slide_h: int) -> None:
    """Top-level shape boxes for layout checks (alignment, title position, off-slide)."""
    for shape in slide.shapes:
        bbox = _norm_bbox(shape, slide_w, slide_h)
        if not bbox:
            continue
        ph = _ph_type(shape)
        has_text = bool(shape.has_text_frame and shape.text_frame.text.strip())
        if ph in TITLE_TYPES:
            if not has_text:
                continue  # empty title placeholders are invisible in the slide show
            kind = "title"
            if sd.title_bbox is None:
                sd.title_bbox = bbox
        elif isinstance(shape, (Picture, PlaceholderPicture)):
            kind = "picture"
        elif getattr(shape, "has_chart", False) and shape.has_chart:
            kind = "chart"
        elif getattr(shape, "has_table", False) and shape.has_table:
            kind = "table"
        elif shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            kind = "group"
        elif has_text:
            kind = "text"
        elif ph is not None:
            continue  # unfilled placeholder ("Click to add text"): not rendered
        else:
            kind = "other"
        sd.shapes.append(ShapeGeom(bbox, kind, ph in FURNITURE_TYPES or _is_manual_footer(shape, ph, bbox)))


def _infer_title(sd: SlideData, text_shapes: list[tuple], is_cover: bool = False) -> None:
    """Find a title when the slide has no title placeholder (Canva, Google Slides, blank layouts):
    1. a short text box whose font is clearly the largest (near the top; anywhere on the cover),
    2. the only, short, text on the slide ("Thank you"), or
    3. a heading written as the first line of the top text box ("ABSTRACT :-", "2. Install Pi-hole:")."""
    def max_size(first: int, last: int) -> float:
        return max((r.size_pt or 0) for r in sd.runs[first:last]) if last > first else 0

    max_y, max_lines, max_words = (1.0, 3, 20) if is_cover else (0.3, 2, 15)
    best = None
    for i, (bbox, lines, first, last, is_table, _) in enumerate(text_shapes):
        if is_table or not bbox or bbox[1] > max_y or len(lines) > max_lines or len(WORD_RE.findall(" ".join(lines))) > max_words:
            continue
        size = max_size(first, last)
        if best is None or size > best[1] or (size == best[1] and bbox[1] < text_shapes[best[0]][0][1]):
            best = (i, size)
    if best and best[1]:
        i, size = best
        others = [max_size(f, l) for j, (_, _, f, l, _, _) in enumerate(text_shapes) if j != i]
        if not others or size >= 1.15 * max(others):
            bbox, lines, first, last, _, _ = text_shapes.pop(i)
            _set_title(sd, " ".join(lines), lines, bbox, sd.runs[first:last])
            return

    # 2) A slide whose only text is one short line ("Thank you", section dividers): that line is the title.
    if len(text_shapes) == 1 and not text_shapes[0][4] and len(WORD_RE.findall(" ".join(text_shapes[0][1]))) <= 6:
        bbox, lines, first, last, _, _ = text_shapes.pop(0)
        _set_title(sd, " ".join(lines), lines, bbox, sd.runs[first:last])
        return

    # 3) Heading line inside the topmost text box.
    cands = [(i, t) for i, t in enumerate(text_shapes) if t[0] and not t[4] and t[0][1] <= 0.3 and len(t[1]) >= 2]
    if not cands:
        return
    i, (bbox, lines, first, last, _, ranges) = min(cands, key=lambda c: c[1][0][1])
    head = lines[0].strip()
    if not 1 <= len(WORD_RE.findall(head)) <= 8:
        return
    hf, hl = ranges[0]
    head_runs, rest_runs = sd.runs[hf:hl], sd.runs[hl:last]
    head_size = max((r.size_pt or 0) for r in head_runs) if head_runs else 0
    rest_size = max((r.size_pt or 0) for r in rest_runs) if rest_runs else 0
    looks_heading = (
        head.endswith((":", ":-", "-", "\u2013"))
        or (head.isupper() and len(head) > 3)
        or (head_runs and all(r.bold for r in head_runs) and not all(r.bold for r in rest_runs))
        or (rest_size and head_size >= 1.1 * rest_size)
    )
    if not looks_heading:
        return
    _set_title(sd, re.sub(r"[\s:\-\u2013]+$", "", head), [head], bbox, head_runs)
    text_shapes[i] = (bbox, lines[1:], hl, last, False, ranges[1:])


def _set_title(sd: SlideData, title: str, lines: list[str], bbox, runs: list) -> None:
    sd.title = title[:200]
    sd.title_text_lines = lines
    sd.title_bbox = bbox
    for r in runs:
        r.is_title = True
    for g in sd.shapes:
        if g.bbox == bbox and g.kind == "text":
            g.kind = "title"
            break


def extract_deck(data: bytes) -> DeckData:
    _validate_zip(data)
    try:
        prs = Presentation(io.BytesIO(data))
    except Exception as exc:
        raise InvalidDeckError("Could not open the presentation; it may be corrupted or password-protected.") from exc

    slide_w, slide_h = prs.slide_width or 12_192_000, prs.slide_height or 6_858_000
    sizes = _SizeResolver(prs)
    all_slides = list(prs.slides)
    if len(all_slides) > MAX_SLIDES:
        raise InvalidDeckError(f"Deck has {len(all_slides)} slides; the limit is {MAX_SLIDES}.")

    slides: list[SlideData] = []
    hidden = 0
    for idx, slide in enumerate(all_slides, start=1):
        if slide._element.get("show") == "0":
            hidden += 1
            continue
        sd = SlideData(index=idx, title=None)
        _collect_geometry(slide, sd, slide_w, slide_h)
        text_shapes: list[tuple] = []  # (bbox, lines, first_run, last_run, is_table, line_run_ranges)
        for shape, group in _iter_shapes(slide.shapes):
            bbox = _norm_bbox(group or shape, slide_w, slide_h)
            ph_type = _ph_type(shape)
            is_title = ph_type in TITLE_TYPES
            is_furniture = ph_type in FURNITURE_TYPES or (group is None and _is_manual_footer(shape, ph_type, bbox))

            if isinstance(shape, (Picture, PlaceholderPicture)):
                info = _image_info(shape, bbox)
                if info:
                    sd.images.append(info)
                continue
            if getattr(shape, "has_chart", False) and shape.has_chart:
                sd.chart_count += 1
                continue

            frames = []
            if getattr(shape, "has_table", False) and shape.has_table:
                sd.table_count += 1
                frames = [cell.text_frame for row in shape.table.rows for cell in row.cells]
            elif shape.has_text_frame:
                frames = [shape.text_frame]

            shape_lines: list[str] = []
            line_ranges: list[tuple[int, int]] = []
            first_run = len(sd.runs)
            for tf in frames:
                for para in tf.paragraphs:
                    text = _clean("".join(r.text for r in para.runs)) or _clean(para.text)
                    if not text:
                        continue
                    shape_lines.append(text)
                    line_start = len(sd.runs)
                    runs = para.runs or [None]
                    for run in runs:
                        run_text = _clean(run.text) if run is not None else text
                        if not run_text:
                            continue
                        size = sizes.resolve(shape, para, run, slide, ph_type)
                        name = (run.font.name if run is not None else None) or para.font.name
                        bold = bool((run.font.bold if run is not None else None) or para.font.bold)
                        sd.runs.append(TextRunInfo(run_text, size, name, is_title, is_furniture, bbox, bold))
                    line_ranges.append((line_start, len(sd.runs)))
            if not shape_lines or is_furniture:
                continue
            if is_title and sd.title is None:
                sd.title = " ".join(shape_lines)[:200]
                sd.title_text_lines = shape_lines
            else:
                is_table = bool(getattr(shape, "has_table", False) and shape.has_table)
                text_shapes.append((bbox, shape_lines, first_run, len(sd.runs), is_table, line_ranges))
        if sd.title is None:
            _infer_title(sd, text_shapes, is_cover=(idx == 1))
        for _, lines, *_ in text_shapes:
            sd.body_paragraphs.extend(lines)
        # Box for slide-wide text flags (too many words/bullets): all body text, not just one box.
        boxes = [b for b, *_ in text_shapes if b]
        if boxes:
            x0, y0 = max(0.0, min(b[0] for b in boxes)), max(0.0, min(b[1] for b in boxes))
            x1, y1 = min(1.0, max(b[0] + b[2] for b in boxes)), min(1.0, max(b[1] + b[3] for b in boxes))
            sd.largest_text_bbox = [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]
        try:
            sd.has_notes = slide.has_notes_slide and bool(slide.notes_slide.notes_text_frame.text.strip())
        except Exception:
            sd.has_notes = False
        slides.append(sd)

    return DeckData(slides=slides, total_slides=len(all_slides), hidden_slides=hidden, slide_w=slide_w, slide_h=slide_h)


# --------------------------------------------------------------------------- semantic section matching


class _Embedder:
    """Lazy, thread-safe loader for the bundled all-MiniLM-L6-v2 model (never downloads at runtime)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._model = None
        self._tried = False

    @property
    def path(self) -> Path:
        default = Path(__file__).resolve().parent.parent / "models" / "all-MiniLM-L6-v2"
        return Path(os.environ.get("EMBEDDER_PATH", default))

    def get(self):
        if self._tried:
            return self._model
        with self._lock:
            if not self._tried:
                if os.environ.get("DISABLE_EMBEDDER") != "1" and (self.path / "config.json").exists():
                    try:
                        from sentence_transformers import SentenceTransformer

                        self._model = SentenceTransformer(str(self.path), device="cpu")
                        # One dummy pass so the first real request doesn't pay torch's warm-up cost.
                        self._model.encode(["warm up"], show_progress_bar=False)
                    except Exception:
                        log.exception("Failed to load embedder; using keyword matching only")
                else:
                    log.warning("Embedder not found at %s; using keyword matching only", self.path)
                self._tried = True
        return self._model


EMBEDDER = _Embedder()

COVERED_AT = 0.50
WEAK_AT = 0.35


def _keyword_hit(keywords: tuple[str, ...], text: str) -> bool:
    """A keyword is a whole word or phrase; one starting with "re:" is a regular expression,
    for phrasings such as "what CircuitLens does"."""
    for k in keywords:
        if not k:
            continue
        pattern = k[3:] if k.startswith("re:") else rf"(?<![a-z]){re.escape(k)}(?![a-z])"
        if re.search(pattern, text):
            return True
    return False


def match_sections(slides: list[SlideData], sections: tuple[Section, ...]) -> tuple[list[dict], str]:
    if not sections:
        return [], "none"
    content = [s for s in slides if s.title or s.body_paragraphs]
    if not content:
        return [
            {"name": sec.name, "status": "missing", "score": 0.0, "best_slide": None, "suggested_after_slide": None}
            for sec in sections
        ], "none"

    # scores[i][j] = how well slide j covers section i
    scores = [[0.0] * len(content) for _ in sections]
    for i, sec in enumerate(sections):
        for j, s in enumerate(content):
            title, body = (s.title or "").lower(), s.body_text.lower()
            if _keyword_hit(sec.keywords, title):
                scores[i][j] = 0.70
            elif _keyword_hit(sec.keywords, body):
                scores[i][j] = 0.40

    model = EMBEDDER.get()
    method = "keyword"
    if model is not None:
        method = "semantic"
        docs = [f"{s.title or ''}. {s.body_text[:600]}" for s in content]
        queries = [f"{sec.name}: {sec.description}" for sec in sections]
        doc_emb = model.encode(docs, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)
        q_emb = model.encode(queries, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)
        sims = q_emb @ doc_emb.T
        for i in range(len(sections)):
            for j in range(len(content)):
                scores[i][j] = max(scores[i][j], float(sims[i][j]))

    results = []
    for i, sec in enumerate(sections):
        j = max(range(len(content)), key=lambda k: scores[i][k])
        best = scores[i][j]
        status = "covered" if best >= COVERED_AT else "weak" if best >= WEAK_AT else "missing"
        results.append({
            "name": sec.name,
            "status": status,
            "score": round(best, 3),
            "best_slide": content[j].index if status != "missing" else None,
            "suggested_after_slide": None,
        })

    # Suggest a position for missing sections: right after the previous expected section found.
    last_found = 1 if slides else None
    for r in results:
        if r["status"] == "missing":
            r["suggested_after_slide"] = last_found
        elif r["best_slide"]:
            last_found = r["best_slide"]
    return results, method


# --------------------------------------------------------------------------- rule checks


def _slides_str(nums: list[int], limit: int = 8) -> str:
    nums = sorted(set(nums))
    shown = ", ".join(str(n) for n in nums[:limit])
    return shown + (f" (+{len(nums) - limit} more)" if len(nums) > limit else "")


_NUMBERISH_RE = re.compile(r"[\W\d_]+")


def is_label(text: str) -> bool:
    """Short decorative text that is not read as body copy: a section eyebrow such as
    "03 SCHEMATIC", a card number such as "01", or a tag such as "SAFETY TIER 1"."""
    t = text.strip()
    if not t or len(WORD_RE.findall(t)) > 3:
        return False
    return bool(_NUMBERISH_RE.fullmatch(t)) or (t.upper() == t and any(c.isalpha() for c in t))


def is_big_stat(text: str) -> bool:
    """A one- or two-word callout such as "Hours" or "94%", set large on purpose."""
    return 0 < len(WORD_RE.findall(text.strip())) <= 2


LABEL_MIN_PT = 9.0  # labels may be small, but not unreadable


def font_credit(size_pt: float, floor_pt: float) -> float:
    """Typography credit for one run: 1 at or above the floor, falling linearly to 0 at half the floor
    (24 pt floor: 24 pt -> 1, 18 pt -> 0.5, 12 pt or less -> 0)."""
    return max(0.0, min(1.0, (size_pt - floor_pt / 2) / (floor_pt / 2)))


def _meaningful(text: str) -> bool:
    """Ignore runs like '.' or '|' that are too short to judge as text."""
    return sum(ch.isalnum() for ch in text) >= 2


def run_checks(deck: DeckData, profile: Profile, time_limit_min: float | None) -> tuple[list[Flag], dict]:
    flags: list[Flag] = []
    stats: dict = {}
    max_words, min_font = profile.max_words_per_slide, profile.min_font_pt

    for s in deck.slides:
        n = s.index
        wc = s.word_count
        if s.is_empty:
            flags.append(Flag("EMPTY_SLIDE", "medium", "Slide has no text or visuals.", "Remove it or add the content it is meant to carry.", n))
            continue
        # The cover conventionally lists the team, guide and college: skip density checks there.
        is_cover = n == 1
        if wc > max_words and not is_cover:
            sev = "high" if wc > 2 * max_words else "medium"
            flags.append(Flag(
                "TOO_MANY_WORDS", sev,
                f"{wc} words (limit {max_words} for {profile.label}).",
                f"Cut to {max_words} words or fewer: keep keywords, move detail to speaker notes or split the slide.",
                n, s.largest_text_bbox,
            ))
        if s.bullet_count > 6 and not is_cover:
            flags.append(Flag(
                "TOO_MANY_BULLETS", "medium", f"{s.bullet_count} text lines/bullets on one slide.",
                "Keep 3-6 bullets; group related points or split into two slides.", n, s.largest_text_bbox,
            ))
        long_paras = [p for p in s.body_paragraphs if len(WORD_RE.findall(p)) > 25]
        if long_paras and not is_cover:
            flags.append(Flag(
                "LONG_SENTENCE", "low", (f"{len(long_paras)} bullet longer than 25 words." if len(long_paras) == 1 else f"{len(long_paras)} bullets longer than 25 words."),
                "Rewrite as short phrases (under 12 words each).", n, s.largest_text_bbox,
            ))
        if not s.title and n != 1:
            flags.append(Flag("MISSING_TITLE", "low", "No slide title.", "Add a short, specific title that states the slide's point.", n))

        small = [r for r in s.runs if r.size_pt is not None and not r.is_furniture and _meaningful(r.text)
                 and r.size_pt < (LABEL_MIN_PT if is_label(r.text) else min_font)]
        if small:
            smallest = min(small, key=lambda r: r.size_pt)
            sev = "high" if smallest.size_pt < min_font - 6 else "medium"
            flags.append(Flag(
                "SMALL_FONT", sev,
                f"Text as small as {smallest.size_pt:g} pt (minimum {min_font:g} pt), e.g. \"{smallest.text[:50]}\".",
                f"Raise all body text to at least {min_font:g} pt; cut words if it no longer fits.",
                n, smallest.bbox,
            ))

        for img in s.images:
            if img.effective_dpi is not None and img.effective_dpi < 96:
                sev = "high" if img.effective_dpi < 60 else "medium"
                flags.append(Flag(
                    "LOW_RES_IMAGE", sev,
                    f"Image is only ~{img.effective_dpi:.0f} DPI at its displayed size ({img.px_w}x{img.px_h}px); it will look blurry.",
                    "Replace with a higher-resolution image (aim for 150+ DPI) or display it smaller.", n, img.bbox,
                ))
            if img.distortion is not None and img.distortion > 0.05:
                flags.append(Flag(
                    "STRETCHED_IMAGE", "medium",
                    f"Image is stretched {img.distortion * 100:.0f}% out of its original aspect ratio.",
                    "Reset the image size and crop instead of stretching (keep aspect ratio locked).", n, img.bbox,
                ))

    # Deck-wide: font families
    family_set: set[str] = set()
    for s in deck.slides:
        for r in s.runs:
            if r.is_furniture:
                continue
            family_set.add("Theme font" if (not r.font or r.font.startswith("+")) else r.font)
    families = sorted(family_set)
    stats["fonts_used"] = families
    if len(families) > 3:
        flags.append(Flag(
            "TOO_MANY_FONTS", "medium", f"{len(families)} font families used: {', '.join(families[:8])}.",
            "Use at most 2 font families (one for headings, one for body).",
        ))

    # Deck-wide: readability
    body = "\n".join(s.body_text for s in deck.slides)
    body_words = len(WORD_RE.findall(body))
    stats["total_words"] = sum(s.word_count for s in deck.slides)
    fre = None
    if body_words >= 80:
        fre = round(textstat.flesch_reading_ease(body.replace("\n", ". ")), 1)
        if fre < 30:
            flags.append(Flag(
                "HARD_TO_READ", "medium", f"Hard to read: long sentences and long words (reading-ease score {fre:.0f} out of 100; aim for 50 or more).",
                "Use shorter sentences and plainer words; replace paragraphs with keyword bullets or visuals.",
            ))
    stats["reading_ease"] = fre

    # Deck-wide: pacing
    content_slides = [s for s in deck.slides if not s.is_empty]
    stats["content_slides"] = len(content_slides)
    stats["ideal_slides"] = None
    if time_limit_min:
        ideal = max(1, round(time_limit_min * profile.slides_per_min))
        stats["ideal_slides"] = ideal
        count = len(content_slides)
        if count > ideal * 1.3:
            flags.append(Flag(
                "TOO_MANY_SLIDES", "high" if count > ideal * 2 else "medium",
                f"{count} slides for {time_limit_min:g} min (about {ideal} fits a {profile.label}).",
                f"Trim to ~{ideal} slides: merge related slides and move backup material to an appendix.",
            ))
        elif count < ideal * 0.5:
            flags.append(Flag(
                "TOO_FEW_SLIDES", "low",
                f"Only {count} slides for {time_limit_min:g} min (about {ideal} expected).",
                "Add visuals or examples so each slide isn't on screen for too long.",
            ))
    return flags, stats


# --------------------------------------------------------------------------- scoring


def _clamp(x: float) -> int:
    return int(round(max(0.0, min(100.0, x))))


def score(deck: DeckData, profile: Profile, flags: list[Flag], sections: list[dict], stats: dict,
          time_limit_min: float | None, visual_criteria: dict[str, int] | None = None) -> dict:
    slides = [s for s in deck.slides if not s.is_empty] or deck.slides
    max_words = profile.max_words_per_slide
    criteria: dict[str, int] = {}

    # Content density: per-slide word overage, plus bullet/sentence penalties.
    per_slide = []
    crowded = 0
    for s in slides:
        if s.index == 1 and len(slides) > 1:
            continue  # cover slide: see run_checks
        wc = s.word_count
        crowded += wc > max_words
        sc = 1.0 if wc <= max_words else max(0.0, 1 - (wc - max_words) / (max_words * 1.5))
        if s.bullet_count > 6:
            sc -= 0.1
        per_slide.append(max(0.0, sc))
    criteria["content_density"] = _clamp(100 * sum(per_slide) / len(per_slide)) if per_slide else 100

    # Typography: characters weighted by how close their size is to the font floor, minus extra font families.
    # Graded, not pass/fail: 18 pt under a 24 pt floor is a real but small problem, 11 pt is a serious one,
    # and counting both as zero pinned modern decks to 0 (and, through the cap below, the whole score).
    total_chars = ok_chars = 0
    for s in slides:
        for r in s.runs:
            if r.is_furniture or r.size_pt is None or not _meaningful(r.text) or is_label(r.text):
                continue
            total_chars += len(r.text)
            ok_chars += len(r.text) * font_credit(r.size_pt, profile.min_font_pt)
    typo = 100 * ok_chars / total_chars if total_chars else 100
    typo -= 10 * max(0, len(stats.get("fonts_used", [])) - 2)
    criteria["typography"] = _clamp(typo)

    # Structure: expected-section coverage, minus missing titles.
    if sections:
        pts = {"covered": 1.0, "weak": 0.5, "missing": 0.0}
        structure = 100 * sum(pts[x["status"]] for x in sections) / len(sections)
    else:
        structure = 100
    structure -= min(20, 5 * sum(1 for f in flags if f.code == "MISSING_TITLE"))
    criteria["structure"] = _clamp(structure)

    fre = stats.get("reading_ease")
    if fre is not None:
        criteria["readability"] = _clamp(20 + (min(max(fre, 0), 60) / 60) * 80)

    image_flags = sum(1 for f in flags if f.code in {"LOW_RES_IMAGE", "STRETCHED_IMAGE"})
    if any(s.images for s in slides):
        criteria["images"] = _clamp(100 - 15 * image_flags)

    if time_limit_min and stats.get("ideal_slides"):
        ratio = len(slides) / stats["ideal_slides"]
        if 0.7 <= ratio <= 1.3:
            pacing = 100
        elif ratio > 1.3:
            pacing = 100 - (ratio - 1.3) * 80
        else:
            pacing = 100 - (0.7 - ratio) * 120
        criteria["pacing"] = _clamp(pacing)

    criteria.update(visual_criteria or {})
    weights = {"content_density": 0.20, "structure": 0.20, "typography": 0.15, "contrast": 0.10, "design": 0.10,
               "readability": 0.08, "images": 0.07, "pacing": 0.10,
               "visual_polish": 0.05}  # only present when the optional taste model is installed
    total_w = sum(weights[k] for k in criteria)
    overall = sum(criteria[k] * weights[k] for k in criteria) / total_w if total_w else 0

    # A plain average lets strong areas hide a weak one, so two stricter rules follow.
    # Each one that changes the score is reported, so the total never looks at odds with the bars.
    adjustments = []
    if per_slide and crowded:
        # Proportional, so already-low scores are not crushed together at the bottom.
        cut = overall * 0.22 * crowded / len(per_slide)
        if cut >= 0.5:
            overall -= cut
            adjustments.append({"points": -int(round(cut)),
                                "reason": f"{crowded} of {len(per_slide)} slides are over the "
                                          f"{max_words}-word limit"})
    if criteria:
        weakest = min(criteria, key=criteria.get)
        ceiling = criteria[weakest] + 35
        if overall > ceiling + 0.5:
            adjustments.append({"points": -int(round(overall - ceiling)),
                                "reason": f"capped at 35 above your weakest area, "
                                          f"{CRITERION_LABELS.get(weakest, weakest)} ({criteria[weakest]})"})
            overall = ceiling
    return {"overall": _clamp(overall), "criteria": criteria, "adjustments": adjustments}


CRITERION_LABELS = {"content_density": "Concise text", "structure": "Structure", "typography": "Font sizes",
                    "contrast": "Contrast", "design": "Layout", "readability": "Readability",
                    "images": "Images", "pacing": "Pacing"}


# --------------------------------------------------------------------------- top fixes


FIX_TITLES = {
    "TOO_MANY_WORDS": "Cut text on crowded slides",
    "SMALL_FONT": "Increase small font sizes",
    "TOO_MANY_BULLETS": "Reduce bullets per slide",
    "LONG_SENTENCE": "Shorten long bullets",
    "MISSING_TITLE": "Add slide titles",
    "EMPTY_SLIDE": "Remove or fill empty slides",
    "LOW_RES_IMAGE": "Replace blurry images",
    "STRETCHED_IMAGE": "Fix stretched images",
    "TOO_MANY_FONTS": "Consolidate fonts",
    "HARD_TO_READ": "Simplify the language",
    "TOO_MANY_SLIDES": "Trim slide count to fit the time",
    "TOO_FEW_SLIDES": "Add supporting slides",
    "LOW_CONTRAST": "Fix low-contrast text",
    "TEXT_OFF_SLIDE": "Fix text running off the slide",
    "OFF_SLIDE": "Bring elements back inside the slide",
    "CLUTTERED": "Declutter crowded slides",
    "TOO_MANY_COLORS": "Simplify the colour palette",
    "MISALIGNED": "Align elements precisely",
    "TITLE_POSITION": "Keep titles in one position",
    "WEAK_HIERARCHY": "Make titles stand out",
    "INCONSISTENT_TITLE_SIZES": "Use one title size",
    "UNBALANCED": "Balance slide layouts",
}


def top_fixes(flags: list[Flag], sections: list[dict], limit: int = 5) -> list[dict]:
    grouped: dict[str, list[Flag]] = defaultdict(list)
    for f in flags:
        if f.code != "MISSING_SECTION":  # sections get their own, more specific candidates below
            grouped[f.code].append(f)

    candidates = []
    for code, fs in grouped.items():
        impact = max(SEVERITY_WEIGHT[f.severity] for f in fs) * (1 + math.log(len(fs)))
        slide_nums = [f.slide for f in fs if f.slide]
        detail = fs[0].fix
        where = f" (slide{'s' if len(set(slide_nums)) > 1 else ''} {_slides_str(slide_nums)})" if slide_nums else ""
        candidates.append({"title": FIX_TITLES.get(code, code.replace("_", " ").title()), "detail": detail + where,
                           "code": code, "slides": sorted(set(slide_nums)), "impact": round(impact, 2)})

    missing = [sec for sec in sections if sec["status"] == "missing"]
    if len(missing) >= 3:  # one combined fix, so missing sections don't crowd out everything else
        names = ", ".join(sec["name"] for sec in missing)
        candidates.append({"title": "Add the missing sections", "code": "MISSING_SECTION",
                           "detail": f"No slides cover: {names}. Add one slide for each, in this order, "
                                     f"after slide {missing[0]['suggested_after_slide']}.",
                           "slides": [], "impact": 3.6})
    for sec in sections:
        if sec["status"] == "missing" and len(missing) < 3:
            after = sec["suggested_after_slide"]
            candidates.append({"title": f"Add the '{sec['name']}' section", "code": "MISSING_SECTION",
                               "detail": f"No slide covers {sec['name']}." + (f" Add it after slide {after}." if after else ""),
                               "slides": [], "impact": 3.2})
        elif sec["status"] == "weak":
            candidates.append({"title": f"Strengthen the '{sec['name']}' section", "code": "WEAK_SECTION",
                               "detail": f"Slide {sec['best_slide']} only partly covers {sec['name']}; make it explicit with a clear title and key points.",
                               "slides": [sec["best_slide"]] if sec["best_slide"] else [], "impact": 1.6})

    candidates.sort(key=lambda c: c["impact"], reverse=True)
    return candidates[:limit]


# --------------------------------------------------------------------------- entry point


def analyze_pptx(data: bytes, profile: Profile, time_limit_min: float | None = None, visual: bool = True) -> dict:
    """Analyze raw .pptx bytes in memory and return the JSON-serializable audit report.

    visual=True adds Phase 2 layout checks and, when LibreOffice is available, rendered-slide
    checks (contrast, palette, clutter, balance) plus red-boxed thumbnails.
    """
    from app import visual as visual_mod
    t0 = time.perf_counter()
    if time_limit_min is not None and time_limit_min <= 0:
        time_limit_min = None
    deck = extract_deck(data)
    flags, stats = run_checks(deck, profile, time_limit_min)
    sections, method = match_sections(deck.slides, profile.expected_sections)
    for sec in sections:
        if sec["status"] == "missing":
            flags.append(Flag("MISSING_SECTION", "high", f"Missing section: {sec['name']}.",
                              f"Add a slide covering {sec['name']}.", None))

    vis = visual_mod.run_visual(data if visual else None, deck)
    flags.extend(vis.flags)
    scores = score(deck, profile, flags, sections, stats, time_limit_min, vis.criteria)

    by_slide: dict[int, list[dict]] = defaultdict(list)
    deck_flags = []
    for f in flags:
        (by_slide[f.slide].append(asdict(f)) if f.slide else deck_flags.append(asdict(f)))

    slides_out = []
    for s in deck.slides:
        sizes = [r.size_pt for r in s.runs if r.size_pt is not None and not r.is_furniture]
        slides_out.append({
            "index": s.index,
            "title": s.title,
            "word_count": s.word_count,
            "bullet_count": s.bullet_count,
            "min_font_pt": min(sizes) if sizes else None,
            "image_count": len(s.images),
            "chart_count": s.chart_count,
            "table_count": s.table_count,
            "has_notes": s.has_notes,
            "text": s.body_paragraphs,
            "flags": by_slide.get(s.index, []),
            "thumbnail": None,
        })
    visual_mod.attach_thumbnails(vis, slides_out)

    return {
        "profile": {**profile.to_dict(), "purpose_note": profile.purpose_note},
        "deck": {
            "slide_count": deck.total_slides,
            "analyzed_slides": len(deck.slides),
            "hidden_slides": deck.hidden_slides,
            "time_limit_min": time_limit_min,
            "aspect_ratio": round(deck.slide_w / deck.slide_h, 3) if deck.slide_h else None,
            **stats,
        },
        "scores": scores,
        "sections": sections,
        "slides": slides_out,
        "deck_flags": deck_flags,
        "top_fixes": top_fixes(flags, sections),
        "visual": vis.summary(),
        "meta": {
            "section_matching": method,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
        },
    }
