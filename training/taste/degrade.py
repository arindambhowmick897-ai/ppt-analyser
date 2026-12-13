"""Make labelled preference pairs for free: break good slides in controlled ways.

For every deck: render the original, then build R degraded copies (default 2). In each copy every
slide gets ONE degradation chosen from those that apply to it (balanced across the deck), so a deck
costs 1 + R LibreOffice renders however many slides it has. Each changed slide becomes a pair:

    (original image, degraded image, better="original", degradation type)

Degradations (edited in the .pptx, then rendered, so they look like real authoring mistakes):
    small_text       body text shrunk to ~half size
    misaligned       elements nudged 1-3.5% off their positions, each by a different amount
    palette_clash    text and shape fills recoloured with clashing saturated colours
    clutter          6-10 extra shapes and 2-3 stray text boxes piled on
    stretched_image  a picture's aspect ratio distorted (x1.6 wide or x0.55 tall)
    low_contrast     all text recoloured to nearly the background's brightness

    uv run python -m training.taste.degrade DECKS_DIR OUT_DIR [--rounds 2] [--workers 4]

Writes OUT_DIR/img/<deck_id>/orig/s001.png, OUT_DIR/img/<deck_id>/r1/s001.png, ... and
OUT_DIR/pairs.csv with columns: pair_id, deck_id, slide, original, degraded, better, degradation.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import logging
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.util import Emu, Pt

from training.taste.render import WIDTH, deck_id, render_deck

log = logging.getLogger("taste.degrade")

DEGRADATIONS = ["small_text", "misaligned", "palette_clash", "clutter", "stretched_image", "low_contrast"]
CLASH = ["FF00FF", "00FF00", "FF6600", "0000FF", "FFFF00", "FF0000", "00FFFF", "8B4513"]
FILLER = ["Important!", "See note", "Key point: synergy", "TBD", "Lorem ipsum dolor", "NEW", "Click here", "FYI"]
MIN_DIFF = 0.8  # mean absolute pixel difference (0-255) below which a "degraded" slide is a no-op
FIELDS = ["pair_id", "deck_id", "slide", "original", "degraded", "better", "degradation"]


# --------------------------------------------------------------------------- shape helpers


def iter_shapes(shapes):
    for sh in shapes:
        if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from iter_shapes(sh.shapes)
        else:
            yield sh


def is_title(sh) -> bool:
    if not sh.is_placeholder:
        return False
    try:
        return sh.placeholder_format.type in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE)
    except ValueError:
        return False


def is_picture(sh) -> bool:
    return sh.shape_type == MSO_SHAPE_TYPE.PICTURE or (sh.is_placeholder and hasattr(sh, "image"))


def text_runs(sh):
    if not sh.has_text_frame:
        return
    for p in sh.text_frame.paragraphs:
        for r in p.runs:
            if r.text.strip():
                yield p, r


def _has_text(sh) -> bool:
    return any(True for _ in text_runs(sh))


def _movable(slide, W, H):
    out = []
    for sh in slide.shapes:
        try:
            if sh.width and sh.height and sh.width > 0.03 * W and sh.width < 0.95 * W:
                out.append(sh)
        except (AttributeError, ValueError):
            continue
    return out


def applicable(slide, W, H) -> list[str]:
    shapes = list(iter_shapes(slide.shapes))
    body_text = any(_has_text(s) and not is_title(s) for s in shapes)
    any_text = any(_has_text(s) for s in shapes)
    kinds = ["clutter"]
    if body_text:
        kinds.append("small_text")
    if len(_movable(slide, W, H)) >= 2:
        kinds.append("misaligned")
    if any_text:
        kinds += ["palette_clash", "low_contrast"]
    if any(is_picture(s) and s.width and s.width > 0.05 * W for s in shapes):
        kinds.append("stretched_image")
    return kinds


# --------------------------------------------------------------------------- degradations (mutate one slide)


def small_text(slide, rng, W, H, luma):
    changed = False
    for sh in iter_shapes(slide.shapes):
        if is_title(sh):
            continue
        for _, r in text_runs(sh):
            size = r.font.size.pt if r.font.size else 18.0
            r.font.size = Pt(max(7, round(size * rng.uniform(0.42, 0.55))))
            changed = True
    return changed


def misaligned(slide, rng, W, H, luma):
    shapes = _movable(slide, W, H)
    for sh in shapes:
        dx = rng.choice([-1, 1]) * rng.uniform(0.012, 0.035) * W
        dy = rng.choice([-1, 1]) * rng.uniform(0.008, 0.03) * H
        sh.left = Emu(int(min(max(0, sh.left + dx), W - sh.width)))
        sh.top = Emu(int(min(max(0, sh.top + dy), H - sh.height)))
    return len(shapes) >= 2


def palette_clash(slide, rng, W, H, luma):
    changed = False
    for sh in iter_shapes(slide.shapes):
        for p, r in text_runs(sh):
            r.font.color.rgb = RGBColor.from_string(rng.choice(CLASH))
            changed = True
        # Recolour about half of the filled shapes: a subtler clash is a more useful training signal.
        if sh.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE and not sh.is_placeholder and rng.random() < 0.5:
            sh.fill.solid()
            sh.fill.fore_color.rgb = RGBColor.from_string(rng.choice(CLASH))
            changed = True
    return changed


def clutter(slide, rng, W, H, luma):
    kinds = [MSO_SHAPE.RECTANGLE, MSO_SHAPE.OVAL, MSO_SHAPE.STAR_5_POINT, MSO_SHAPE.ISOSCELES_TRIANGLE,
             MSO_SHAPE.ROUNDED_RECTANGLE, MSO_SHAPE.RIGHT_ARROW]
    for _ in range(rng.randint(6, 10)):
        w, h = rng.uniform(0.04, 0.13) * W, rng.uniform(0.05, 0.15) * H
        sh = slide.shapes.add_shape(rng.choice(kinds), Emu(int(rng.uniform(0, W - w))), Emu(int(rng.uniform(0, H - h))),
                                    Emu(int(w)), Emu(int(h)))
        sh.fill.solid()
        sh.fill.fore_color.rgb = RGBColor.from_string(rng.choice(CLASH + ["999999", "333333"]))
        sh.rotation = rng.choice([0, 0, 15, -20, 30])
    for _ in range(rng.randint(2, 3)):
        w = rng.uniform(0.18, 0.35) * W
        tb = slide.shapes.add_textbox(Emu(int(rng.uniform(0, W - w))), Emu(int(rng.uniform(0, 0.85) * H)), Emu(int(w)), Emu(int(0.1 * H)))
        tb.text_frame.text = rng.choice(FILLER)
        run = tb.text_frame.paragraphs[0].runs[0]
        run.font.size = Pt(rng.randint(12, 22))
        run.font.color.rgb = RGBColor.from_string(rng.choice(CLASH + ["000000"]))
    return True


def stretched_image(slide, rng, W, H, luma):
    changed = False
    for sh in iter_shapes(slide.shapes):
        if not is_picture(sh) or not sh.width or sh.width <= 0.05 * W:
            continue
        if sh.width * 1.6 <= W and rng.random() < 0.6:
            cx = sh.left + sh.width / 2
            sh.width = Emu(int(sh.width * 1.6))
            sh.left = Emu(int(min(max(0, cx - sh.width / 2), W - sh.width)))
        else:
            sh.height = Emu(int(sh.height * 0.55))
        changed = True
    return changed


def low_contrast(slide, rng, W, H, luma):
    # Text a few shades from the background: light grey on light slides, dark grey on dark ones.
    color = "D2D2D2" if luma >= 0.5 else "4A4A4A"
    changed = False
    for sh in iter_shapes(slide.shapes):
        for _, r in text_runs(sh):
            r.font.color.rgb = RGBColor.from_string(color)
            changed = True
    return changed


APPLY = {f.__name__: f for f in (small_text, misaligned, palette_clash, clutter, stretched_image, low_contrast)}


# --------------------------------------------------------------------------- deck level


def plan_round(prs, rng: random.Random, used: Counter, kinds: list[str]) -> dict[int, str]:
    """One degradation per slide, preferring kinds used least so far (keeps the types balanced)."""
    W, H = prs.slide_width, prs.slide_height
    plan = {}
    for n, slide in enumerate(prs.slides, start=1):
        options = [k for k in applicable(slide, W, H) if k in kinds]
        if not options:
            continue
        low = min(used[k] for k in options)
        choice = rng.choice([k for k in options if used[k] == low])
        plan[n] = choice
        used[choice] += 1
    return plan


def degrade_deck(data: bytes, plan: dict[int, str], luma: dict[int, float], seed: int = 0) -> tuple[bytes, dict[int, str]]:
    """Apply plan {slide number: kind}; returns new .pptx bytes and {slide: kind} actually changed."""
    rng = random.Random(seed)
    prs = Presentation(io.BytesIO(data))
    W, H = prs.slide_width, prs.slide_height
    done = {}
    for n, slide in enumerate(prs.slides, start=1):
        kind = plan.get(n)
        if not kind:
            continue
        try:
            if APPLY[kind](slide, rng, W, H, luma.get(n, 1.0)):
                done[n] = kind
        except Exception as exc:  # odd shapes in real-world decks: skip the slide, keep the deck
            log.debug("slide %d %s failed: %s", n, kind, exc)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue(), done


def mean_luma(img: Image.Image) -> float:
    return float(np.asarray(img.convert("L"), dtype=np.float32).mean() / 255.0)


def image_diff(a: Image.Image, b: Image.Image) -> float:
    b = b.resize(a.size) if b.size != a.size else b
    return float(np.abs(np.asarray(a, dtype=np.int16) - np.asarray(b, dtype=np.int16)).mean())


def process_deck(path: Path, out: Path, rounds: int = 2, kinds: list[str] | None = None, width: int = WIDTH,
                 max_slides: int = 30, seed: int = 0) -> list[dict]:
    kinds = kinds or DEGRADATIONS
    data = path.read_bytes()
    did = deck_id(path)
    rng = random.Random(f"{seed}-{did}")
    originals = render_deck(data, width, max_slides)
    originals = {n: im for n, im in originals.items() if np.asarray(im.convert("L")).std() > 3}  # skip blank slides
    if not originals:
        return []
    base = out / "img" / did
    (base / "orig").mkdir(parents=True, exist_ok=True)
    for n, im in originals.items():
        im.save(base / "orig" / f"s{n:03d}.png", optimize=True)
    luma = {n: mean_luma(im) for n, im in originals.items()}

    prs = Presentation(io.BytesIO(data))
    used: Counter = Counter()
    rows = []
    for r in range(1, rounds + 1):
        plan = {n: k for n, k in plan_round(prs, rng, used, kinds).items() if n in originals}
        if not plan:
            break
        new, done = degrade_deck(data, plan, luma, seed=rng.randrange(1 << 30))
        if not done:
            continue
        degraded = render_deck(new, width, max_slides)
        (base / f"r{r}").mkdir(exist_ok=True)
        for n, kind in sorted(done.items()):
            if n not in degraded or image_diff(originals[n], degraded[n]) < MIN_DIFF:
                continue
            rel_d = f"img/{did}/r{r}/s{n:03d}.png"
            degraded[n].save(out / rel_d, optimize=True)
            rows.append({
                "pair_id": f"{did}-r{r}-s{n:03d}", "deck_id": did, "slide": n,
                "original": f"img/{did}/orig/s{n:03d}.png", "degraded": rel_d,
                "better": "original", "degradation": kind,
            })
    return rows


def _safe_process(args):
    path, out, rounds, kinds, width, max_slides, seed = args
    try:
        return path.name, process_deck(path, out, rounds, kinds, width, max_slides, seed), None
    except Exception as exc:
        return path.name, [], str(exc)


def write_pairs(rows: list[dict], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("decks", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--rounds", type=int, default=2, help="degraded copies per deck (renders = 1 + rounds)")
    ap.add_argument("--kinds", nargs="+", choices=DEGRADATIONS, default=DEGRADATIONS)
    ap.add_argument("--width", type=int, default=WIDTH)
    ap.add_argument("--max-slides", type=int, default=30)
    ap.add_argument("--workers", type=int, default=1, help="parallel LibreOffice processes")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    decks = sorted(p for p in args.decks.rglob("*.pptx") if not p.name.startswith("~$"))
    args.out.mkdir(parents=True, exist_ok=True)
    jobs = [(p, args.out, args.rounds, args.kinds, args.width, args.max_slides, args.seed) for p in decks]
    rows: list[dict] = []
    if args.workers > 1:
        # app.visual.render_pdf keeps one LibreOffice profile per process, so workers never collide.
        with ProcessPoolExecutor(args.workers) as ex:
            results = ex.map(_safe_process, jobs)
            for i, (name, r, err) in enumerate(results, 1):
                rows += r
                log.info("[%d/%d] %s: %s", i, len(jobs), name, f"skip ({err})" if err else f"{len(r)} pairs")
    else:
        for i, job in enumerate(jobs, 1):
            name, r, err = _safe_process(job)
            rows += r
            log.info("[%d/%d] %s: %s", i, len(jobs), name, f"skip ({err})" if err else f"{len(r)} pairs")
    write_pairs(rows, args.out / "pairs.csv")
    log.info("%d pairs (%s) -> %s", len(rows), dict(Counter(r["degradation"] for r in rows)), args.out / "pairs.csv")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
