"""Phase 2 tests: visual/design checks, red boxes, AI critique (with fallback) and PDF export."""

from __future__ import annotations

import io
import json

import numpy as np
import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

from app import critique, visual
from app.analyzer import analyze_pptx, extract_deck
from app.main import app
from app.profiles import get_profile
from app.report_pdf import build_pdf
from test_smoke import make_deck

HAS_SOFFICE = visual.find_soffice() is not None
HAS_LLM = critique.LLM.path.exists()


def make_design_deck() -> bytes:
    """Deck with deliberate design problems."""
    prs = Presentation()
    cover = prs.slides.add_slide(prs.slide_layouts[0])
    cover.shapes.title.text = "Design Problems"
    cover.placeholders[1].text = "A test deck"
    for i in range(1, 5):
        s = prs.slides.add_slide(prs.slide_layouts[5])
        s.shapes.title.text = f"Section {i}"
        if i == 3:  # move this title somewhere else
            s.shapes.title.top = Inches(4.5)
        if i == 1:  # near-miss alignment: text blocks whose left edges are 0.07 in apart
            s.shapes.add_textbox(Inches(1.0), Inches(2), Inches(5), Inches(1)).text_frame.text = "Point A\nDetail A"
            s.shapes.add_textbox(Inches(1.07), Inches(3.5), Inches(5), Inches(1)).text_frame.text = "Point B\nDetail B"
        if i == 2:  # low-contrast light-grey text on white
            tb = s.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(1.5))
            tb.text_frame.text = "This light grey sentence is hard to read"
            run = tb.text_frame.paragraphs[0].runs[0]
            run.font.size = Pt(28)
            run.font.color.rgb = RGBColor(0xD0, 0xD0, 0xD0)
        if i == 4:  # body text as large as the title + a box hanging off the right edge
            tb = s.shapes.add_textbox(Inches(7), Inches(2), Inches(5), Inches(1))
            tb.text_frame.text = "Huge body text"
            tb.text_frame.paragraphs[0].runs[0].font.size = Pt(48)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


@pytest.fixture(scope="module")
def design_bytes() -> bytes:
    return make_design_deck()


def _codes(report: dict, slide: int) -> set[str]:
    return {f["code"] for f in report["slides"][slide - 1]["flags"]}


# --------------------------------------------------------------------------- pure helpers


def test_contrast_ratio_matches_wcag():
    assert visual.contrast_ratio((0, 0, 0), (255, 255, 255)) == 21.0
    assert 4.4 < visual.contrast_ratio((119, 119, 119), (255, 255, 255)) < 4.6


def test_kmeans_separates_two_colours():
    px = np.vstack([np.tile([250, 250, 250], (500, 1)), np.tile([20, 40, 200], (300, 1))])
    centers, counts = visual.kmeans(px, 2)
    assert sorted(counts.tolist()) == [300, 500]
    assert any(np.allclose(c, [20, 40, 200], atol=2) for c in centers)


def test_contrast_check_on_synthetic_slide():
    img = np.full((100, 400, 3), 255, dtype=np.uint8)
    img[40:60, 20:200] = 215  # pale text glyph area
    spans = [{"text": "pale text", "size": 18, "bold": False, "rgb": (215, 215, 215), "bbox": (10, 30, 210, 70)}]
    flags, total, ok = visual._contrast_check(3, img, spans, (400, 100))
    assert flags and flags[0].code == "LOW_CONTRAST" and flags[0].severity == "high"
    assert ok == 0 and total == len("pale text")


def test_annotate_draws_red_boxes():
    img = Image.new("RGB", (960, 540), "white")
    flags = [{"code": "X", "bbox": [0.1, 0.2, 0.3, 0.3]}, {"code": "Y", "bbox": None}, {"code": "Z", "bbox": [0.1, 0.2, 0.3, 0.3]}]
    out = visual.annotate(img, flags)
    assert flags[0]["marker"] == 1 and "marker" not in flags[1] and flags[2]["marker"] == 2
    px = np.asarray(out)
    assert ((px[:, :, 0] > 200) & (px[:, :, 1] < 60)).sum() > 500  # red pixels present


# --------------------------------------------------------------------------- geometry checks


def test_geometry_checks(design_bytes):
    flags = visual.geometry_checks(extract_deck(design_bytes))
    by = {(f.code, f.slide) for f in flags}
    assert ("MISALIGNED", 2) not in by  # text alignment is judged on rendered text, not box edges
    assert ("TITLE_POSITION", 4) in by
    assert ("WEAK_HIERARCHY", 5) in by
    assert ("OFF_SLIDE", 5) in by


def test_title_inferred_from_text_box():
    """Blank-layout slides (Canva/Google Slides style) use a big text box as the title."""
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    t = s.shapes.add_textbox(Inches(0.5), Inches(0.4), Inches(9), Inches(1))
    t.text_frame.text = "Market size"
    t.text_frame.paragraphs[0].runs[0].font.size = Pt(40)
    b = s.shapes.add_textbox(Inches(0.5), Inches(2), Inches(9), Inches(3))
    b.text_frame.text = "TAM of $4B across 12 countries"
    b.text_frame.paragraphs[0].runs[0].font.size = Pt(24)
    buf = io.BytesIO()
    prs.save(buf)
    slide = extract_deck(buf.getvalue()).slides[0]
    assert slide.title == "Market size" and slide.title_bbox
    assert slide.body_paragraphs == ["TAM of $4B across 12 countries"]


def test_report_without_rendering(design_bytes):
    rep = analyze_pptx(design_bytes, get_profile("college"), visual=False)
    assert rep["visual"]["rendered"] is False
    assert "design" in rep["scores"]["criteria"]
    assert all(s["thumbnail"] is None for s in rep["slides"])


@pytest.mark.skipif(not HAS_SOFFICE, reason="LibreOffice not installed")
def test_rendered_visual_checks(design_bytes):
    rep = analyze_pptx(design_bytes, get_profile("college"))
    assert rep["visual"]["rendered"] is True, rep["visual"]
    assert "LOW_CONTRAST" in _codes(rep, 3)
    assert "MISALIGNED" in _codes(rep, 2)
    assert "contrast" in rep["scores"]["criteria"]
    assert rep["visual"]["palette"]
    thumb = rep["slides"][2]["thumbnail"]
    assert thumb.startswith("data:image/jpeg;base64,")
    flag = next(f for f in rep["slides"][2]["flags"] if f["code"] == "LOW_CONTRAST")
    assert flag["marker"] >= 1


@pytest.mark.skipif(not HAS_SOFFICE, reason="LibreOffice not installed")
def test_hidden_slides_stay_aligned_with_pages():
    prs = Presentation(io.BytesIO(make_deck()))
    prs.slides[1]._element.set("show", "0")  # hide slide 2
    buf = io.BytesIO()
    prs.save(buf)
    rep = analyze_pptx(buf.getvalue(), get_profile("hackathon"))
    assert rep["visual"]["rendered"] is True
    assert [s["index"] for s in rep["slides"]][:3] == [1, 3, 4]
    assert all(s["thumbnail"] for s in rep["slides"])


# --------------------------------------------------------------------------- critique


def test_critique_fallback(monkeypatch):
    rep = analyze_pptx(make_deck(), get_profile("hackathon"), visual=False)
    monkeypatch.setattr(critique.LLM, "get", lambda: None)
    events = list(critique.stream_critique(rep))
    assert events[-1] == {"type": "done", "source": "rules", "reason": "model_unavailable"}
    assert "Top priorities" in events[0]["text"]


def test_build_facts_is_compact():
    rep = analyze_pptx(make_deck(), get_profile("hackathon"), time_limit_min=3, visual=False)
    facts = critique.build_facts(rep)
    assert "Score: " in facts and "Audience: hackathon judges" in facts
    assert "PRIORITY FIXES:\n1. Add the 'Impact' section" in facts
    assert "(slide 4)" in facts and "concise text" not in facts.split("Weakest")[1][:5]
    assert len(facts) < 3000


@pytest.mark.skipif(not HAS_LLM, reason="GGUF model not downloaded")
def test_critique_with_qwen():
    rep = analyze_pptx(make_deck(), get_profile("hackathon"), visual=False)
    events = list(critique.stream_critique(rep))
    assert events[-1]["source"] == "qwen", events[-1]
    text = "".join(e["text"] for e in events if e["type"] == "token")
    assert len(text) > 80


# --------------------------------------------------------------------------- PDF


def test_pdf_report(design_bytes):
    rep = analyze_pptx(design_bytes, get_profile("college"), visual=False)
    img = Image.new("RGB", (320, 180), (40, 90, 160))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    import base64
    rep["slides"][0]["thumbnail"] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    rep["slides"][1]["thumbnail"] = "data:image/jpeg;base64,!!notbase64!!"  # ignored safely
    rep["slides"][1]["title"] = "<script>alert(1)</script>"  # escaped
    pdf = build_pdf(rep, coaching="1. Fix contrast on slide 3.")
    assert pdf.startswith(b"%PDF")
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        text = "".join(p.get_text() for p in doc)
        assert doc.page_count >= 2
        assert "Presentation Audit Report" in text and "<script>alert(1)</script>" in text
        assert "Fix contrast on slide 3" in text
        assert len(doc[0].get_images()) + sum(len(p.get_images()) for p in doc) >= 1


# --------------------------------------------------------------------------- API


def test_api_phase2_endpoints(monkeypatch):
    monkeypatch.setattr(critique.LLM, "get", lambda: None)
    with TestClient(app) as client:
        files = {"file": ("deck.pptx", make_deck(), "application/octet-stream")}
        rep = client.post("/analyze", files=files, data={"profile": "hackathon"}).json()
        assert "visual" in rep

        with client.stream("POST", "/critique", json={"report": rep}) as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            body = "".join(resp.iter_text())
        assert "event: token" in body and "event: done" in body
        done = json.loads(body.strip().split("data: ")[-1])
        assert done["source"] == "rules"

        pdf = client.post("/report.pdf", json={"report": rep, "coaching": "Keep it short."})
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        assert pdf.headers["content-type"] == "application/pdf"

        assert client.post("/critique", json={"nope": 1}).status_code == 422
        assert client.post("/report.pdf", content=b"not json", headers={"content-type": "application/json"}).status_code == 400
