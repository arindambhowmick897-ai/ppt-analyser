"""Taste judge: degradations, the optional app hook, and an end-to-end smoke run
(render -> pairs -> tiny CPU training -> ONNX int8 export -> app loads it)."""

from __future__ import annotations

import io
import json
import time

import numpy as np
import pytest
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from app import taste, visual
from app.analyzer import analyze_pptx
from app.profiles import get_profile
from training.taste import degrade

HAS_SOFFICE = visual.find_soffice() is not None


def _png() -> io.BytesIO:
    buf = io.BytesIO()
    arr = np.zeros((120, 160, 3), np.uint8)
    arr[:, :80] = (30, 90, 200)
    arr[40:80, 100:140] = (240, 200, 40)
    Image.fromarray(arr).save(buf, format="PNG")
    buf.seek(0)
    return buf


def make_taste_deck(seed: int = 0) -> bytes:
    """Tidy deck: title slide, bullets, picture + caption, two cards."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    cover = prs.slides.add_slide(prs.slide_layouts[0])
    cover.shapes.title.text = f"Taste Deck {seed}"
    cover.placeholders[1].text = "A tidy test deck"
    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "Three points"
    tf = s.placeholders[1].text_frame
    tf.text = "First point is short"
    for t in ("Second point is short", "Third point is short"):
        tf.add_paragraph().text = t
    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "A picture"
    s.shapes.add_picture(_png(), Inches(1), Inches(2), Inches(5), Inches(3.75))
    tb = s.shapes.add_textbox(Inches(7), Inches(2.5), Inches(5), Inches(2))
    tb.text_frame.text = "Caption that explains the picture"
    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "Two cards"
    for i, x in enumerate((1, 7)):
        card = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(2), Inches(5), Inches(3))
        card.fill.solid()
        card.fill.fore_color.rgb = RGBColor(0xEE, 0xF2, 0xF7)
        card.text_frame.text = f"Card {i + 1}"
        card.text_frame.paragraphs[0].runs[0].font.size = Pt(24)
        card.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor(0x11, 0x22, 0x33)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------- degradations (no rendering)


def test_every_degradation_changes_the_deck():
    data = make_taste_deck()
    prs = Presentation(io.BytesIO(data))
    W, H = prs.slide_width, prs.slide_height
    kinds = {n: degrade.applicable(s, W, H) for n, s in enumerate(prs.slides, 1)}
    assert "stretched_image" in kinds[3] and "stretched_image" not in kinds[2]
    assert "small_text" in kinds[2] and "clutter" in kinds[1]
    covered = set()
    for kind in degrade.DEGRADATIONS:
        slide = next(n for n, k in kinds.items() if kind in k)
        new, done = degrade.degrade_deck(data, {slide: kind}, {slide: 1.0}, seed=1)
        assert done == {slide: kind}, kind
        assert new != data
        covered.add(kind)
    assert covered == set(degrade.DEGRADATIONS)


def test_plan_round_balances_types():
    import random
    from collections import Counter

    prs = Presentation(io.BytesIO(make_taste_deck()))
    used: Counter = Counter()
    for _ in range(6):
        degrade.plan_round(prs, random.Random(0), used, degrade.DEGRADATIONS)
    assert set(used) == set(degrade.DEGRADATIONS)
    assert max(used.values()) - min(used.values()) <= 6


def test_preprocess_shape():
    x = taste.preprocess(Image.new("RGB", (512, 288), "white"))
    assert x.shape == (3, 224, 224) and x.dtype == np.float32


# --------------------------------------------------------------------------- app hook when no model


def test_absent_model_changes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("TASTE_MODEL_PATH", str(tmp_path / "missing.onnx"))
    assert taste.score_slides({1: Image.new("RGB", (64, 36))}) is None
    rep = analyze_pptx(make_taste_deck(), get_profile("college"))
    assert "visual_polish" not in rep["scores"]["criteria"]
    assert "visual_polish" not in rep["visual"]
    assert all("visual_polish" not in s for s in rep["slides"])


def test_broken_model_file_is_ignored(monkeypatch, tmp_path):
    bad = tmp_path / "bad.onnx"
    bad.write_bytes(b"not a model")
    monkeypatch.setenv("TASTE_MODEL_PATH", str(bad))
    assert taste.score_slides({1: Image.new("RGB", (64, 36))}) is None


# --------------------------------------------------------------------------- end to end


@pytest.fixture(scope="module")
def smoke_model(tmp_path_factory):
    if not HAS_SOFFICE:
        pytest.skip("LibreOffice not installed")
    pytest.importorskip("onnx")
    from training.taste import train
    from training.taste.export_onnx import check, export

    root = tmp_path_factory.mktemp("taste")
    decks = root / "decks"
    decks.mkdir()
    for i in range(3):
        (decks / f"deck{i}.pptx").write_bytes(make_taste_deck(i))
    pairs_dir = root / "pairs"
    assert degrade.main([str(decks), str(pairs_dir), "--rounds", "2"]) == 0
    import csv

    rows = list(csv.DictReader(open(pairs_dir / "pairs.csv", encoding="utf-8")))
    assert len(rows) >= 12
    assert {r["better"] for r in rows} == {"original"}
    report = train.run(pairs_dir, root / "run", encoder="tiny", epochs=3)
    assert report["train_pairs"] > 0
    onnx_path = export(root / "run" / "heads.pt", root / "model" / "taste_int8.onnx")
    info = check(onnx_path, root / "run" / "heads.pt")
    assert info["abs_diff_vs_torch"] < 0.05
    return onnx_path, pairs_dir, rows


def _sorted(rows):
    return sorted((r["pair_id"], r["degraded"], r["degradation"]) for r in rows)


def test_finished_decks_are_saved_and_never_rendered_twice(smoke_model, tmp_path, monkeypatch):
    import csv
    import shutil

    _, pairs_dir, rows = smoke_model
    decks = pairs_dir.parent / "decks"
    work = tmp_path / "work"
    shutil.copytree(pairs_dir, work)

    def no_render(*a, **k):
        raise AssertionError("a finished deck was rendered again")

    monkeypatch.setattr(degrade, "render_deck", no_render)

    # Rerun on the same machine: every deck has rows.json, so nothing renders and the pairs are identical.
    assert degrade.main([str(decks), str(work)]) == 0
    again = list(csv.DictReader(open(work / "pairs.csv", encoding="utf-8")))
    assert _sorted(again) == _sorted(rows)

    # Fresh machine: an empty work dir is filled from the mirror (e.g. Google Drive) instead of rendering.
    fresh = tmp_path / "fresh"
    assert degrade.main([str(decks), str(fresh), "--mirror", str(work)]) == 0
    restored = list(csv.DictReader(open(fresh / "pairs.csv", encoding="utf-8")))
    assert _sorted(restored) == _sorted(rows)
    assert all((fresh / r["degraded"]).exists() and (fresh / r["original"]).exists() for r in restored)


def test_rebuild_recovers_rows_of_an_interrupted_run(smoke_model, tmp_path, monkeypatch):
    import shutil

    _, pairs_dir, rows = smoke_model
    decks = pairs_dir.parent / "decks"
    work = tmp_path / "work"
    shutil.copytree(pairs_dir, work)
    for f in work.glob("img/*/rows.json"):  # what a run that died before pairs.csv leaves behind
        f.unlink()
    (work / "pairs.csv").unlink()
    monkeypatch.setattr(degrade, "render_deck", lambda *a, **k: (_ for _ in ()).throw(AssertionError("rendered")))

    mirror = tmp_path / "drive"
    names = [p.name for p in sorted(decks.glob("*.pptx"))]
    assert degrade.main([str(decks), str(work), "--rebuild", *names, "--mirror", str(mirror)]) == 0
    rebuilt = [r for f in sorted(work.glob("img/*/rows.json")) for r in json.loads(f.read_text(encoding="utf-8"))]
    assert _sorted(rebuilt) == _sorted(rows)
    assert len(list(mirror.glob("img/*/rows.json"))) == len(names)


def test_app_loads_exported_model(smoke_model, monkeypatch):
    onnx_path, pairs_dir, rows = smoke_model
    monkeypatch.setenv("TASTE_MODEL_PATH", str(onnx_path))
    model = taste.get_model()
    assert model.available and model.flaw_names == degrade.DEGRADATIONS
    img = Image.open(pairs_dir / rows[0]["original"])
    model.polish([img])  # warm-up
    t0 = time.perf_counter()
    vals = model.polish([img])
    assert time.perf_counter() - t0 < 0.3
    assert 0 <= vals[0] <= 100


def test_visual_polish_criterion_in_report(smoke_model, monkeypatch):
    onnx_path, _, _ = smoke_model
    monkeypatch.setenv("TASTE_MODEL_PATH", str(onnx_path))
    data = make_taste_deck()
    rep = analyze_pptx(data, get_profile("college"))
    crit = rep["scores"]["criteria"]
    assert 0 <= crit["visual_polish"] <= 100
    assert rep["visual"]["visual_polish"] == crit["visual_polish"]
    assert all(0 <= s["visual_polish"] <= 100 for s in rep["slides"])
    # Every other criterion is identical to a run without the model.
    monkeypatch.setenv("TASTE_MODEL_PATH", str(onnx_path) + ".missing")
    base = analyze_pptx(data, get_profile("college"))["scores"]["criteria"]
    assert "visual_polish" not in base
    assert {k: v for k, v in crit.items() if k != "visual_polish"} == base


def test_eval_kit_and_scoring(smoke_model, tmp_path):
    import csv

    from training.taste import eval as taste_eval

    onnx_path, pairs_dir, _ = smoke_model
    kit = tmp_path / "kit"
    key = taste_eval.make_kit(pairs_dir, kit, n=12, natural=0.25)
    assert (kit / "judge.html").exists() and len(key) == 12
    blank = list(csv.DictReader(open(kit / "pairs.csv", encoding="utf-8")))
    with open(tmp_path / "j.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=taste_eval.FIELDS)
        w.writeheader()
        for r, k in zip(blank, key):
            w.writerow({**r, "judge": "me", "choice": k["synthetic_better"] or "A"})
    rep = taste_eval.score_kit(kit, [tmp_path / "j.csv"], onnx_path)
    assert rep["humans_agree_with_synthetic_label"] == 1.0
    assert 0 <= rep["model_agreement_with_humans"]["overall"]["agreement"] <= 1


# --------------------------------------------------------------------------- v2: modern themes, sources, new checks


def test_reskin_builds_tidy_themed_deck():
    from training.taste.reskin import THEME_BY_NAME, reskin

    theme = THEME_BY_NAME["midnight_teal"]
    out = Presentation(io.BytesIO(reskin(make_taste_deck(), theme)))
    assert len(out.slides) == 4
    for s in out.slides:
        assert str(s.background.fill.fore_color.rgb) == theme.bg
        for sh in degrade.iter_shapes(s.shapes):
            for _, r in degrade.text_runs(sh):
                assert r.font.size.pt >= 11  # footer numbers 11 pt, body >= 16 pt
    pics = [sh for s in out.slides for sh in s.shapes if degrade.is_picture(sh)]
    assert len(pics) == 1 and abs(pics[0].width / pics[0].height - 160 / 120) < 0.01  # never stretched


def test_misaligned_only_moves_shapes_that_lined_up():
    prs = Presentation(io.BytesIO(make_taste_deck()))
    W, H = prs.slide_width, prs.slide_height
    cards, picture = prs.slides[3], prs.slides[2]
    assert "misaligned" in degrade.applicable(cards, W, H)  # two cards share a top edge
    before = [(sh.left, sh.top) for sh in cards.shapes]
    assert degrade.misaligned(cards, __import__("random").Random(0), W, H, 1.0)
    moved = [b != (sh.left, sh.top) for b, sh in zip(before, cards.shapes)]
    assert any(moved)
    assert max(abs(sh.left - b[0]) for b, sh in zip(before, cards.shapes)) >= 0.03 * W


def test_reskinned_twin_shares_group_and_split():
    from pathlib import Path

    from training.taste import taste_lib as tl

    assert degrade.deck_group(Path("abc.pptx")) == degrade.deck_group(Path("abc__midnight_teal.pptx"))
    pairs = [{"deck_id": f"d{i}{t}", "group": f"g{i}"} for i in range(20) for t in "ab"]
    train, val = tl.split_by_deck(pairs, 0.2)
    assert {p["group"] for p in train}.isdisjoint({p["group"] for p in val}) and val


def test_kit_balances_sources_and_adds_own_decks(smoke_model, tmp_path):
    import csv

    from training.taste import eval as taste_eval

    _, pairs_dir, _ = smoke_model
    rows = list(csv.DictReader(open(pairs_dir / "pairs.csv", encoding="utf-8")))
    half = {r["deck_id"] for r in rows[: len(rows) // 2]}
    for r in rows:
        r["source"] = "reskin" if r["deck_id"] in half else "zenodo"
    pdir = tmp_path / "pairs"
    import shutil

    shutil.copytree(pairs_dir / "img", pdir / "img")
    degrade.write_pairs(rows, pdir / "pairs.csv")
    own = tmp_path / "own"
    own.mkdir()
    (own / "MyProjectDeck_PPT.pptx").write_bytes(make_taste_deck(1))
    (own / "MyProjectDeck_Redesigned.pptx").write_bytes(make_taste_deck(2))
    key = taste_eval.make_kit(pdir, tmp_path / "kit", n=20, natural=0.3, own=own, n_own=6)
    kinds = {k["degradation"] for k in key}
    assert "own_versions" in kinds and len(key) == 20
    srcs = {k["source"] for k in key}
    assert {"reskin", "zenodo", "own"} <= srcs
    assert not (tmp_path / "kit" / "_own").exists()


def test_slides_align_agreement(smoke_model, tmp_path):
    from training.taste import eval as taste_eval

    onnx_path, pairs_dir, rows = smoke_model
    root = tmp_path / "sa"
    recs = []
    origs = sorted({r["original"] for r in rows})
    for i, prod in enumerate(["Gamma", "Skyworks", "Quake"]):
        d = root / prod / "topic_introduction" / "Fin Tech" / "slide_images"
        d.mkdir(parents=True)
        for j in range(2):
            Image.open(pairs_dir / origs[(i + j) % len(origs)]).save(d / f"{j}.png")
        recs.append({"product": {"Skyworks": "Skywork", "Quake": "Quark"}.get(prod, prod),
                     "difficulty": "topic_introduction", "topic": "FinTech", "rank": i + 1})
    (root / "Slides-Align.json").write_text(json.dumps({"results": recs}), encoding="utf-8")
    rep = taste_eval.score_slides_align(root, onnx_path)
    assert rep["decks_scored"] == 3 and rep["records_without_images"] == 0
    assert rep["topics"] == 1 and 0 <= rep["pairwise_agreement"] <= 1


def test_evaluate_reports_per_source():
    import torch

    from training.taste import taste_lib as tl

    emb = {f"{k}{i}": np.random.default_rng(i).normal(size=8).astype(np.float32) for i in range(6) for k in "od"}
    pairs = [{"original": f"o{i}", "degraded": f"d{i}", "degradation": "clutter", "source": "reskin" if i % 2 else "zenodo"}
             for i in range(6)]
    torch.manual_seed(0)
    res = tl.evaluate(tl.Heads(8), pairs, emb)
    assert set(res["per_source"]) == {"reskin", "zenodo"} and res["per_source"]["reskin"]["n"] == 3
