"""Re-lay real decks in modern themes (dark, colourful and light), so the taste judge sees good design
that is not a white academic slide.

v1 learned "plain white slide = good" because nearly every training deck was a white academic deck,
and two of its "bad" degradations (palette_clash, low_contrast) push colour and darkness. Re-theming
the same real content into well-built modern layouts gives "good" examples on dark and colourful
backgrounds; degrade.py then breaks those too, so the colour itself stops being the signal.

    uv run python -m training.taste.reskin SRC_DECKS_DIR OUT_DIR [--share 1.0] [--seed 0]

Each source deck gets ONE theme (seeded), written as OUT_DIR/<source stem>__<theme>.pptx. The part
before "__" lets degrade.py group a re-themed deck with its source, so the train/val split never puts
the same content on both sides.

Design rules every layout follows (so the "original" side of a pair is genuinely tidy): one grid with
fixed margins, titles in one place, at most 6 body items, body text >= 16 pt, high text contrast,
one accent colour (plus a second for numbers), pictures never stretched.
"""

from __future__ import annotations

import argparse
import io
import logging
import random
import sys
from dataclasses import dataclass
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

log = logging.getLogger("taste.reskin")

SLIDE_W, SLIDE_H = Inches(13.333), Inches(7.5)
MARGIN = Inches(0.7)


@dataclass(frozen=True)
class Theme:
    name: str
    bg: str
    surface: str  # card fill
    text: str
    muted: str
    accent: str
    accent2: str
    head_font: str
    body_font: str
    header: str  # "underline" | "side" | "band" | "plain"


# Fonts are open (Ubuntu packages fonts-roboto, fonts-open-sans, fonts-lato; Liberation/DejaVu ship with
# LibreOffice). Colours are original palettes in the spirit of popular open themes (reveal.js Black/Night,
# Marp Gaia/Uncover): dark and light, calm and bold.
THEMES = [
    Theme("midnight_teal", "0F172A", "1E293B", "F1F5F9", "94A3B8", "2DD4BF", "FBBF24", "Roboto", "Roboto", "underline"),
    Theme("charcoal_amber", "18181B", "27272A", "FAFAFA", "A1A1AA", "F59E0B", "38BDF8", "Lato", "Lato", "side"),
    Theme("deep_violet", "1E1B4B", "312E81", "EEF2FF", "A5B4FC", "C084FC", "34D399", "Open Sans", "Open Sans", "underline"),
    Theme("forest_lime", "052E16", "14532D", "F0FDF4", "86EFAC", "A3E635", "FDE047", "Roboto", "Open Sans", "side"),
    Theme("slate_coral", "1F2937", "374151", "F9FAFB", "9CA3AF", "FB7185", "60A5FA", "Lato", "Roboto", "band"),
    Theme("black_cyan", "000000", "171717", "FFFFFF", "A3A3A3", "22D3EE", "F472B6", "Liberation Sans", "Liberation Sans", "plain"),
    Theme("navy_gold", "0B1F3A", "13315C", "F8FAFC", "93A4BF", "E0B84F", "5EEAD4", "Open Sans", "Lato", "side"),
    Theme("plum_peach", "3B0A2A", "5B1340", "FFF1F2", "F9A8D4", "FDBA74", "A5F3FC", "Roboto", "Roboto", "underline"),
    Theme("clean_blue", "FFFFFF", "F1F5F9", "0F172A", "475569", "2563EB", "F97316", "Roboto", "Roboto", "underline"),
    Theme("cream_terracotta", "FBF7F0", "F3EADB", "2B2118", "6B5B4B", "C2410C", "0F766E", "Lato", "Lato", "side"),
    Theme("mist_indigo", "F5F7FB", "E6EBF5", "111827", "4B5563", "4F46E5", "DB2777", "Open Sans", "Open Sans", "band"),
    Theme("mint_ink", "ECFDF5", "D1FAE5", "052E2B", "3F6B63", "059669", "7C3AED", "Roboto", "Open Sans", "plain"),
    Theme("bold_indigo", "312E81", "3730A3", "FFFFFF", "C7D2FE", "FDE68A", "5EEAD4", "Lato", "Lato", "plain"),
    Theme("sunset_red", "7F1D1D", "991B1B", "FFF7ED", "FECACA", "FDBA74", "FDE68A", "Open Sans", "Roboto", "underline"),
]
THEME_BY_NAME = {t.name: t for t in THEMES}


# --------------------------------------------------------------------------- read the source deck


@dataclass
class Content:
    title: str
    paras: list[str]
    pictures: list[tuple[bytes, int, int]]  # blob, width, height (source EMU, for the aspect ratio)


def _iter(shapes):
    for sh in shapes:
        if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _iter(sh.shapes)
        else:
            yield sh


def _is_title(sh) -> bool:
    if not sh.is_placeholder:
        return False
    try:
        return sh.placeholder_format.type in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE)
    except ValueError:
        return False


def _clean(t: str) -> str:
    return " ".join(t.replace("\x0b", " ").split())


def read_slide(slide) -> Content:
    title, paras, pics, texts = "", [], [], []
    for sh in _iter(slide.shapes):
        try:
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE and sh.width and sh.height:
                pics.append((sh.image.blob, int(sh.width), int(sh.height)))
                continue
        except Exception:  # linked or odd images
            continue
        if not getattr(sh, "has_text_frame", False) or not sh.has_text_frame:
            continue
        lines = [_clean(p.text) for p in sh.text_frame.paragraphs]
        lines = [x for x in lines if x and not x.isdigit()]
        if not lines:
            continue
        if _is_title(sh) and not title:
            title = " ".join(lines)
        else:
            texts.append((int(sh.top or 0), lines))
    for _, lines in sorted(texts, key=lambda t: t[0]):
        paras += lines
    if not title and paras:
        title, paras = paras[0], paras[1:]
    return Content(title[:90], paras, pics)


# --------------------------------------------------------------------------- write helpers


def _rgb(h: str) -> RGBColor:
    return RGBColor.from_string(h)


def _box(slide, x, y, w, h, fill: str, rounded: bool = False):
    sh = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE,
                                Emu(int(x)), Emu(int(y)), Emu(int(w)), Emu(int(h)))
    sh.fill.solid()
    sh.fill.fore_color.rgb = _rgb(fill)
    sh.line.fill.background()
    sh.shadow.inherit = False
    if rounded:
        sh.adjustments[0] = 0.08
    return sh


def _text(slide, x, y, w, h, lines, size, color, font, bold=False, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP,
          bullet: str | None = None, spacing: float = 0.35):
    tb = slide.shapes.add_textbox(Emu(int(x)), Emu(int(y)), Emu(int(w)), Emu(int(h)))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        if i:
            p.space_before = Pt(size * spacing * 2)
        if bullet:
            b = p.add_run()
            b.text = "■  "
            b.font.size, b.font.color.rgb, b.font.name = Pt(size * 0.6), _rgb(bullet), font
        r = p.add_run()
        r.text = line
        r.font.size, r.font.bold, r.font.name = Pt(size), bold, font
        r.font.color.rgb = _rgb(color)
    return tb


def _fit(pw: int, ph: int, bw: int, bh: int) -> tuple[int, int]:
    s = min(bw / pw, bh / ph)
    return int(pw * s), int(ph * s)


def _picture(slide, pic, x, y, w, h) -> bool:
    blob, pw, ph = pic
    fw, fh = _fit(pw, ph, w, h)
    try:
        slide.shapes.add_picture(io.BytesIO(blob), Emu(int(x + (w - fw) / 2)), Emu(int(y + (h - fh) / 2)),
                                 Emu(fw), Emu(fh))
        return True
    except Exception:  # EMF/WMF and other formats python-pptx cannot place
        return False


def _trim(paras: list[str], max_items: int, max_words: int) -> list[str]:
    out = []
    for p in paras[:max_items]:
        words = p.split()
        out.append(" ".join(words[:max_words]) + ("..." if len(words) > max_words else ""))
    return out


def _body_size(paras: list[str]) -> int:
    chars = sum(len(p) for p in paras)
    return 22 if chars < 220 else 20 if chars < 400 else 18 if chars < 620 else 16


# --------------------------------------------------------------------------- layouts


def _header(slide, t: Theme, title: str) -> int:
    """Draws the title; returns the y where content may start."""
    x, y, w = MARGIN, Inches(0.5), SLIDE_W - 2 * MARGIN
    size = 32 if len(title) < 45 else 26
    if t.header == "band":
        _box(slide, 0, 0, SLIDE_W, Inches(1.35), t.surface)
        _text(slide, x, Inches(0.3), w, Inches(0.8), [title], size, t.text, t.head_font, bold=True, anchor=MSO_ANCHOR.MIDDLE)
        _box(slide, 0, Inches(1.35), SLIDE_W, Inches(0.06), t.accent)
        return Inches(1.85)
    if t.header == "side":
        _box(slide, x, y + Inches(0.05), Inches(0.1), Inches(0.7), t.accent)
        _text(slide, x + Inches(0.3), y, w - Inches(0.3), Inches(0.8), [title], size, t.text, t.head_font, bold=True,
              anchor=MSO_ANCHOR.MIDDLE)
        return Inches(1.7)
    _text(slide, x, y, w, Inches(0.8), [title], size, t.text, t.head_font, bold=True, anchor=MSO_ANCHOR.MIDDLE)
    if t.header == "underline":
        _box(slide, x, y + Inches(0.9), Inches(1.2), Inches(0.07), t.accent)
    return Inches(1.75)


def _footer(slide, t: Theme, n: int) -> None:
    _text(slide, SLIDE_W - MARGIN - Inches(1), SLIDE_H - Inches(0.55), Inches(1), Inches(0.3), [str(n)], 11, t.muted,
          t.body_font, align=PP_ALIGN.RIGHT)


def lay_title(slide, t: Theme, c: Content) -> None:
    w = SLIDE_W - 2 * MARGIN
    _box(slide, MARGIN, Inches(2.55), Inches(1.4), Inches(0.09), t.accent)
    size = 44 if len(c.title) < 50 else 36
    _text(slide, MARGIN, Inches(2.8), w, Inches(1.8), [c.title or "Untitled"], size, t.text, t.head_font, bold=True)
    sub = _trim(c.paras, 2, 18)
    if sub:
        _text(slide, MARGIN, Inches(4.75), w * 0.8, Inches(1.2), sub, 20, t.muted, t.body_font)


def lay_statement(slide, t: Theme, c: Content, n: int) -> None:
    top = _header(slide, t, c.title) if c.title else Inches(1.2)
    text = _trim(c.paras, 1, 30)
    _text(slide, MARGIN + Inches(0.8), top, SLIDE_W - 2 * MARGIN - Inches(1.6), SLIDE_H - top - Inches(1.2), text, 30,
          t.text, t.head_font, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    _footer(slide, t, n)


def lay_cards(slide, t: Theme, c: Content, n: int) -> None:
    top = _header(slide, t, c.title)
    items = _trim(c.paras, 6, 16)
    cols = 3 if len(items) in (3, 5, 6) else 2
    rows = (len(items) + cols - 1) // cols
    gap = Inches(0.3)
    area_w, area_h = SLIDE_W - 2 * MARGIN, SLIDE_H - top - Inches(0.8)
    cw, ch = (area_w - gap * (cols - 1)) / cols, min(Inches(2.4), (area_h - gap * (rows - 1)) / rows)
    for i, item in enumerate(items):
        x, y = MARGIN + (i % cols) * (cw + gap), top + (i // cols) * (ch + gap)
        _box(slide, x, y, cw, ch, t.surface, rounded=True)
        _text(slide, x + Inches(0.3), y + Inches(0.25), Inches(0.8), Inches(0.5), [f"{i + 1:02d}"], 18, t.accent2,
              t.head_font, bold=True)
        _text(slide, x + Inches(0.3), y + Inches(0.8), cw - Inches(0.6), ch - Inches(1.0), [item], 16, t.text, t.body_font)
    _footer(slide, t, n)


def lay_bullets(slide, t: Theme, c: Content, n: int) -> None:
    top = _header(slide, t, c.title)
    items = _trim(c.paras, 6, 28)
    _text(slide, MARGIN, top, SLIDE_W - 2 * MARGIN - Inches(1), SLIDE_H - top - Inches(0.9), items, _body_size(items),
          t.text, t.body_font, bullet=t.accent)
    _footer(slide, t, n)


def lay_text_image(slide, t: Theme, c: Content, n: int) -> None:
    top = _header(slide, t, c.title)
    items = _trim(c.paras, 5, 22)
    text_w = (SLIDE_W - 2 * MARGIN) * 0.5
    _text(slide, MARGIN, top, text_w, SLIDE_H - top - Inches(0.9), items, min(20, _body_size(items)), t.text,
          t.body_font, bullet=t.accent)
    x = MARGIN + text_w + Inches(0.5)
    if not _picture(slide, c.pictures[0], x, top, SLIDE_W - MARGIN - x, SLIDE_H - top - Inches(0.9)):
        _box(slide, x, top, SLIDE_W - MARGIN - x, SLIDE_H - top - Inches(0.9), t.surface, rounded=True)
    _footer(slide, t, n)


def lay_image(slide, t: Theme, c: Content, n: int) -> None:
    top = _header(slide, t, c.title) if c.title else Inches(0.7)
    pics = c.pictures[:2]
    gap = Inches(0.4)
    w = (SLIDE_W - 2 * MARGIN - gap * (len(pics) - 1)) / len(pics)
    for i, p in enumerate(pics):
        _picture(slide, p, MARGIN + i * (w + gap), top, w, SLIDE_H - top - Inches(0.9))
    _footer(slide, t, n)


def choose_layout(c: Content, n: int) -> str:
    if n == 1:
        return "title"
    if c.pictures and not c.paras:
        return "image"
    if c.pictures:
        return "text_image"
    if len(c.paras) == 1 and len(c.paras[0].split()) <= 30:
        return "statement"
    if 3 <= len(c.paras) <= 6 and all(len(p.split()) <= 16 for p in c.paras):
        return "cards"
    return "bullets"


LAYOUTS = {"statement": lay_statement, "cards": lay_cards, "bullets": lay_bullets, "text_image": lay_text_image,
           "image": lay_image}


def reskin(data: bytes, theme: Theme, max_slides: int = 30) -> bytes | None:
    """New .pptx with the source's content in `theme`; None when nothing usable is left."""
    src = Presentation(io.BytesIO(data))
    prs = Presentation()
    prs.slide_width, prs.slide_height = SLIDE_W, SLIDE_H
    blank = prs.slide_layouts[6]
    made = 0
    for n, s in enumerate(src.slides, start=1):
        if n > max_slides:
            break
        c = read_slide(s)
        if not (c.title or c.paras or c.pictures):
            continue
        slide = prs.slides.add_slide(blank)
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = _rgb(theme.bg)
        kind = choose_layout(c, made + 1)
        if kind == "title":
            lay_title(slide, theme, c)
        else:
            LAYOUTS[kind](slide, theme, c, made + 1)
        made += 1
    if made < 2:
        return None
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--share", type=float, default=1.0, help="fraction of source decks to re-theme")
    ap.add_argument("--themes", nargs="+", choices=sorted(THEME_BY_NAME), default=None)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    themes = [THEME_BY_NAME[n] for n in args.themes] if args.themes else THEMES
    args.out.mkdir(parents=True, exist_ok=True)
    decks = sorted(p for p in args.src.rglob("*.pptx") if not p.name.startswith("~$"))
    ok = 0
    for p in decks:
        rng = random.Random(f"{args.seed}-{p.name}")
        if rng.random() >= args.share:
            continue
        theme = rng.choice(themes)
        dst = args.out / f"{p.stem}__{theme.name}.pptx"
        if dst.exists():
            ok += 1
            continue
        try:
            new = reskin(p.read_bytes(), theme)
        except Exception as exc:
            log.info("skip %s: %s", p.name, exc)
            continue
        if new:
            dst.write_bytes(new)
            ok += 1
    log.info("%d re-themed decks -> %s", ok, args.out)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
