"""Downloadable PDF audit report, built entirely in memory with PyMuPDF (Story + DocumentWriter).

The browser posts back the report JSON it already has (plus optional coaching text), so the
server stays stateless and never has to keep a copy of anyone's deck or results.
"""

from __future__ import annotations

import base64
import binascii
import io
from datetime import date
from html import escape

import pymupdf

from app.visual import annotate
from PIL import Image

MAX_THUMB_BYTES = 3 * 1024 * 1024
SEV_COLOR = {"high": "#C62828", "medium": "#E65100", "low": "#5D6D7E"}
STATUS_COLOR = {"covered": "#2E7D32", "weak": "#E65100", "missing": "#C62828"}

CSS = """
* { font-family: sans-serif; }
body { font-size: 10pt; color: #1F2933; }
h1 { font-size: 22pt; margin: 0 0 4pt 0; color: #102A43; }
h2 { font-size: 14pt; margin: 14pt 0 6pt 0; color: #102A43; }
h3 { font-size: 11.5pt; margin: 10pt 0 4pt 0; color: #102A43; }
p { margin: 0 0 4pt 0; }
.muted { color: #627D98; font-size: 9pt; }
.score { font-size: 34pt; font-weight: bold; color: #102A43; }
table { border-collapse: collapse; width: 100%; }
td, th { padding: 3pt 5pt; border-bottom: 1px solid #D9E2EC; text-align: left; vertical-align: top; }
th { background-color: #F0F4F8; font-size: 9pt; }
.flag { margin: 0 0 3pt 0; }
.coach { background-color: #F0F4F8; padding: 6pt; }
"""


def _score_color(v: int) -> str:
    return "#2E7D32" if v >= 75 else "#E65100" if v >= 50 else "#C62828"


def _thumb_bytes(data_url: str | None, flags: list | None = None) -> bytes | None:
    """Decode a client-supplied thumbnail and re-encode it (never embed untrusted bytes as-is)."""
    if not data_url or not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        return None
    try:
        raw = base64.b64decode(data_url.split(",", 1)[1], validate=True)
    except (binascii.Error, IndexError, ValueError):
        return None
    if len(raw) > MAX_THUMB_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert("RGB")
            im.thumbnail((900, 900))
            boxes = [f for f in (flags or []) if isinstance(f, dict) and _valid_bbox(f.get("bbox"))]
            if boxes:
                im = annotate(im, [dict(f) for f in boxes])
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=78)
            return out.getvalue()
    except Exception:
        return None


def _valid_bbox(b) -> bool:
    return (isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b)
            and all(-0.5 <= v <= 1.5 for v in b))


def build_pdf(report: dict, coaching: str | None = None) -> bytes:
    archive = pymupdf.Archive()
    p, d, sc = report.get("profile", {}), report.get("deck", {}), report.get("scores", {})
    overall = int(sc.get("overall", 0))
    h: list[str] = []
    add = h.append

    # ---- Summary
    add("<h1>Presentation Audit Report</h1>")
    meta = f"{escape(str(p.get('label', '')))} · {d.get('analyzed_slides', '?')} slides"
    if d.get("time_limit_min"):
        meta += f" · {d['time_limit_min']:g} min"
    add(f"<p class='muted'>{meta} · generated {date.today().isoformat()} by PPT Analyzer</p>")
    add(f"<p><span class='score' style='color:{_score_color(overall)}'>{overall}</span><span class='muted'> / 100 overall</span></p>")
    for adj in sc.get("adjustments") or []:
        add(f"<p class='muted'>{adj['points']} points: {escape(adj['reason'])}.</p>")

    crit = sc.get("criteria") or {}
    if crit:
        add("<table><tr><th>Criterion</th><th>Score</th></tr>")
        for k, v in crit.items():
            add(f"<tr><td>{escape(k.replace('_', ' ').title())}</td>"
                f"<td><b style='color:{_score_color(int(v))}'>{int(v)}</b></td></tr>")
        add("</table>")

    # ---- Top fixes
    fixes = report.get("top_fixes") or []
    if fixes:
        add("<h2>Top fixes</h2>")
        for i, f in enumerate(fixes, 1):
            add(f"<p class='flag'><b>{i}. {escape(f.get('title', ''))}</b>: {escape(f.get('detail', ''))}</p>")

    # ---- Coaching
    if coaching and coaching.strip():
        add("<h2>AI coaching</h2><div class='coach'>")
        for para in coaching.strip()[:6000].split("\n"):
            if para.strip():
                add(f"<p>{escape(para.strip())}</p>")
        add("</div>")

    # ---- Sections
    sections = report.get("sections") or []
    if sections:
        add("<h2>Expected sections</h2><table><tr><th>Section</th><th>Status</th><th>Slide</th></tr>")
        for s in sections:
            st = s.get("status", "")
            slide = s.get("best_slide") or (f"add after {s['suggested_after_slide']}" if s.get("suggested_after_slide") else "-")
            add(f"<tr><td>{escape(str(s.get('name', '')))}</td>"
                f"<td><b style='color:{STATUS_COLOR.get(st, '#1F2933')}'>{escape(st)}</b></td><td>{escape(str(slide))}</td></tr>")
        add("</table>")

    # ---- Deck-wide issues
    deck_flags = [f for f in report.get("deck_flags") or [] if f.get("code") != "MISSING_SECTION"]
    if deck_flags:
        add("<h2>Deck-wide issues</h2>")
        for f in deck_flags:
            add(f"<p class='flag'><b style='color:{SEV_COLOR.get(f.get('severity'), '#1F2933')}'>"
                f"[{escape(str(f.get('severity', '')))}]</b> {escape(f.get('message', ''))} "
                f"<span class='muted'>{escape(f.get('fix', ''))}</span></p>")

    palette = (report.get("visual") or {}).get("palette") or []
    if palette:
        add("<p class='muted'>Palette: " + ", ".join(f"{escape(c['hex'])} ({c['share'] * 100:.0f}%)" for c in palette[:6]) + "</p>")

    # ---- Slide by slide
    add("<h2>Slide-by-slide</h2>")
    for s in report.get("slides") or []:
        idx = int(s.get("index", 0))
        add(f"<h3>Slide {idx}: {escape(str(s.get('title') or '(no title)'))}</h3>")
        img = _thumb_bytes(s.get("thumbnail"), s.get("flags"))
        if img:
            name = f"slide{idx}.jpg"
            archive.add(img, name)
            add(f"<p><img src='{name}' width='430'/></p>")
        info = f"{s.get('word_count', 0)} words"
        if s.get("min_font_pt"):
            info += f" · smallest font {s['min_font_pt']:g} pt"
        add(f"<p class='muted'>{info}</p>")
        flags = s.get("flags") or []
        if not flags:
            add("<p style='color:#2E7D32'>No issues found.</p>")
        for f in flags:
            marker = f"#{f['marker']} " if f.get("marker") else ""
            add(f"<p class='flag'><b style='color:{SEV_COLOR.get(f.get('severity'), '#1F2933')}'>{marker}"
                f"[{escape(str(f.get('severity', '')))}]</b> {escape(f.get('message', ''))} "
                f"<span class='muted'>→ {escape(f.get('fix', ''))}</span></p>")

    story = pymupdf.Story(html="<body>" + "".join(h) + "</body>", user_css=CSS, archive=archive)
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (40, 40, -40, -50)
    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()

    # Footer with page numbers.
    doc = pymupdf.open(stream=buf.getvalue(), filetype="pdf")
    total = doc.page_count
    for i, page in enumerate(doc, 1):
        page.insert_text((40, page.rect.height - 25), f"PPT Analyzer audit · page {i} of {total}",
                         fontsize=8, color=(0.4, 0.45, 0.5))
    doc.set_metadata({"title": "Presentation Audit Report", "creator": "PPT Analyzer"})
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out
