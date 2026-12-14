"""Unit tests for the rule refinements: read-on-screen limits, labels, clutter groups, section phrasing."""

import pytest

from app.analyzer import ShapeGeom, _keyword_hit, font_credit, is_big_stat, is_label
from app.profiles import PROFILES, READ_MAX_WORDS, READ_MIN_FONT_PT, get_profile
from app.visual import visual_groups


def test_read_on_screen_relaxes_limits():
    present = get_profile("hackathon")
    read = get_profile("hackathon", delivery="read")
    assert present.delivery == "present" and read.delivery == "read"
    assert read.max_words_per_slide == READ_MAX_WORDS > present.max_words_per_slide
    assert read.min_font_pt == READ_MIN_FONT_PT < present.min_font_pt
    assert "read on screen" in read.label
    assert read.expected_sections == present.expected_sections


def test_unknown_delivery_is_refused():
    with pytest.raises(KeyError):
        get_profile("viva", delivery="sideways")


@pytest.mark.parametrize("text", ["01", "03 SCHEMATIC", "SAFETY TIER 1", "#4", "COVERAGE"])
def test_labels(text):
    assert is_label(text)


@pytest.mark.parametrize("text", ["Same-colour wires cross and hide", "Debugging a physical circuit", "ok then"])
def test_not_labels(text):
    assert not is_label(text)


def test_big_stats():
    assert is_big_stat("Hours") and is_big_stat("94%")
    assert not is_big_stat("lost by beginners tracing wires")


def _box(x, y, w, h):
    return ShapeGeom([x, y, w, h], "text", False)


def test_card_grid_counts_one_group_per_card():
    shapes = []
    for i in range(5):  # five cards, each a background with an icon, heading and text on it
        x = 0.05 + i * 0.18
        shapes += [_box(x, 0.25, 0.16, 0.6), _box(x + 0.02, 0.28, 0.04, 0.06),
                   _box(x + 0.02, 0.38, 0.12, 0.06), _box(x + 0.02, 0.46, 0.12, 0.2)]
    shapes.append(_box(0.05, 0.08, 0.6, 0.08))  # title
    assert len(shapes) == 21
    assert visual_groups(shapes) == 6


def test_scattered_shapes_count_separately():
    shapes = [_box(0.05 + (i % 4) * 0.24, 0.1 + (i // 4) * 0.3, 0.1, 0.1) for i in range(12)]
    assert visual_groups(shapes) == 12


def test_section_phrasings():
    sections = {s.name: s for s in PROFILES["hackathon"].expected_sections}
    assert _keyword_hit(sections["Solution"].keywords, "what circuitlens does")
    assert _keyword_hit(sections["Impact"].keywords, "hit-and-trial lab: whole-board accuracy")
    assert _keyword_hit(sections["Impact"].keywords, "backlit x-ray: 94% fault catch")
    assert not _keyword_hit(sections["Solution"].keywords, "agenda for the meeting")


def test_font_credit_is_graded_not_pass_fail():
    # 24 pt floor (hackathon): full credit at the floor, half at 18 pt, none at 12 pt or less.
    assert font_credit(28, 24) == 1.0
    assert font_credit(24, 24) == 1.0
    assert font_credit(18, 24) == pytest.approx(0.5)
    assert font_credit(12, 24) == 0.0
    assert font_credit(8, 24) == 0.0
    assert font_credit(16, 24) < font_credit(19, 24) < font_credit(22, 24)
