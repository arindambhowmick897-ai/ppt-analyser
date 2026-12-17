"""Phase 1 smoke tests: build decks in memory with python-pptx, then audit them."""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation
from pptx.util import Inches, Pt

from app import analyzer
from app.analyzer import InvalidDeckError, analyze_pptx
from app.main import MAX_UPLOAD_BYTES, MultiPartParser, app
from app.profiles import get_profile, parse_rubric
from app.prompt_builder import build_prompt

LONG_TEXT = " ".join(["Our platform ingests messy spreadsheets and produces clean dashboards automatically"] * 10)


def _png(w: int, h: int) -> io.BytesIO:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 30, 30)).save(buf, format="PNG")
    buf.seek(0)
    return buf


def _title_content(prs, title: str, bullets: list[str]):
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = title
    tf = slide.placeholders[1].text_frame
    tf.text = bullets[0]
    for b in bullets[1:]:
        tf.add_paragraph().text = b
    return slide


def make_deck() -> bytes:
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[0])
    s1.shapes.title.text = "DataPilot"
    s1.placeholders[1].text = "Team Rocket - Hackathon 2026"

    _title_content(prs, "The Problem", ["Small shops waste hours cleaning sales data", "Errors cost revenue"])  # slide 2
    _title_content(prs, "Our Solution", ["DataPilot cleans spreadsheets automatically", "One-click dashboards"])  # 3

    s4 = prs.slides.add_slide(prs.slide_layouts[5])  # title only  -> slide 4: wall of tiny text
    s4.shapes.title.text = "How it works"
    box = s4.shapes.add_textbox(Inches(0.5), Inches(1.5), Inches(9), Inches(5))
    box.text_frame.text = LONG_TEXT
    box.text_frame.paragraphs[0].runs[0].font.size = Pt(12)

    s5 = prs.slides.add_slide(prs.slide_layouts[5])  # slide 5: bad images
    s5.shapes.title.text = "Screenshots"
    s5.shapes.add_picture(_png(50, 50), Inches(1), Inches(2), Inches(4), Inches(4))  # ~12 DPI
    s5.shapes.add_picture(_png(400, 400), Inches(5.5), Inches(2), Inches(4), Inches(2))  # stretched 2:1

    _title_content(prs, "Tech Stack", ["Python, FastAPI and pandas", "Deployed on Azure Container Apps"])  # 6
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


@pytest.fixture(scope="module")
def deck_bytes() -> bytes:
    return make_deck()


@pytest.fixture(scope="module")
def report(deck_bytes) -> dict:
    return analyze_pptx(deck_bytes, get_profile("hackathon"), time_limit_min=3)


def _codes(report: dict, slide: int) -> set[str]:
    return {f["code"] for f in report["slides"][slide - 1]["flags"]}


def test_report_shape(report):
    assert report["deck"]["slide_count"] == 6
    assert 0 <= report["scores"]["overall"] <= 100
    assert {"content_density", "typography", "structure", "images", "pacing"} <= set(report["scores"]["criteria"])
    assert 1 <= len(report["top_fixes"]) <= 5


def test_content_and_font_flags(report):
    codes = _codes(report, 4)
    assert "TOO_MANY_WORDS" in codes
    assert "SMALL_FONT" in codes
    flag = next(f for f in report["slides"][3]["flags"] if f["code"] == "SMALL_FONT")
    assert flag["bbox"] and all(0 <= v <= 1.01 for v in flag["bbox"])


def test_inherited_font_size_is_resolved(report):
    # Body placeholders in the default template inherit 32 pt (level 1) from the master.
    assert report["slides"][1]["min_font_pt"] == 32
    assert "SMALL_FONT" not in _codes(report, 2)


def test_image_flags(report):
    codes = _codes(report, 5)
    assert {"LOW_RES_IMAGE", "STRETCHED_IMAGE"} <= codes


def test_pacing_flag(report):
    assert any(f["code"] == "TOO_MANY_SLIDES" for f in report["deck_flags"])


def test_sections_semantic(report):
    status = {s["name"]: s["status"] for s in report["sections"]}
    assert status["Problem"] == "covered"
    assert status["Solution"] == "covered"
    assert status["Tech stack & architecture"] == "covered"
    assert status["Future scope"] == "missing"


def test_sections_keyword_fallback(deck_bytes, monkeypatch):
    monkeypatch.setattr(analyzer.EMBEDDER, "get", lambda: None)
    rep = analyze_pptx(deck_bytes, get_profile("hackathon"))
    assert rep["meta"]["section_matching"] == "keyword"
    status = {s["name"]: s["status"] for s in rep["sections"]}
    assert status["Problem"] == "covered" and status["Team"] != "covered"


def test_prompt_has_five_parts(report):
    prompt = build_prompt(report)
    for heading in ("## 1.", "## 2.", "## 3.", "## 4.", "## 5."):
        assert heading in prompt
    assert "Slide 4: How it works" in prompt
    assert "Future scope" in prompt


def test_custom_rubric():
    crits = parse_rubric("1. Problem clarity (10 marks)\n- Innovation: novelty of idea\n* Feasibility; Presentation skills")
    assert [c.name for c in crits] == ["Problem clarity", "Innovation", "Feasibility", "Presentation skills"]
    prof = get_profile("custom", custom_purpose="Final-year capstone", rubric="Problem clarity\nInnovation")
    assert [s.name for s in prof.expected_sections] == ["Problem clarity", "Innovation"]


def test_invalid_files():
    with pytest.raises(InvalidDeckError):
        analyze_pptx(b"not a pptx", get_profile("college"))
    with pytest.raises(KeyError):
        get_profile("nope")


def test_uploads_stay_in_memory():
    assert MultiPartParser.spool_max_size > MAX_UPLOAD_BYTES


def test_api_end_to_end(deck_bytes):
    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"
        assert len(client.get("/profiles").json()) == 8
        files = {"file": ("deck.pptx", deck_bytes, "application/vnd.openxmlformats-officedocument.presentationml.presentation")}
        resp = client.post("/analyze", files=files, data={"profile": "investor", "time_limit_min": "10"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["profile"]["key"] == "investor"
        assert body["ai_prompt"].startswith("You are an expert")

        bad = client.post("/analyze", files={"file": ("deck.pdf", b"%PDF", "application/pdf")})
        assert bad.status_code == 415
        junk = client.post("/analyze", files={"file": ("deck.pptx", b"hello", "application/octet-stream")})
        assert junk.status_code == 400
        wrong = client.post("/analyze", files=files, data={"profile": "nope"})
        assert wrong.status_code == 422


def test_web_ui_served():
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200 and "Check my deck" in page.text
        assert client.get("/app.js").status_code == 200
        assert client.get("/health").json()["status"] == "ok"  # API routes still win over the static mount


def test_nested_group_shapes_are_read():
    """A group inside a group (common in infographics) used to crash extraction with
    "'tuple' object has no attribute 'has_text_frame'"."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "Monthly scoreboard"
    outer = slide.shapes.add_group_shape()
    inner = outer.shapes.add_group_shape()
    box = inner.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1))
    box.text_frame.text = "Revenue grew twelve percent"
    innermost = inner.shapes.add_group_shape()
    innermost.shapes.add_textbox(Inches(1), Inches(3.5), Inches(4), Inches(1)).text_frame.text = "Churn fell"
    outer.shapes.add_textbox(Inches(6), Inches(2), Inches(3), Inches(1)).text_frame.text = "Team of five"
    buf = io.BytesIO()
    prs.save(buf)

    deck = analyzer.extract_deck(buf.getvalue())
    body = deck.slides[0].body_paragraphs
    assert {"Revenue grew twelve percent", "Churn fell", "Team of five"} <= set(body)
    analyze_pptx(buf.getvalue(), get_profile("college"), visual=False)
