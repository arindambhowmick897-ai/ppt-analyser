"""Shared helpers for the AI-coach fine-tune: teacher prompt, output checks and quality metrics.

Used by the Colab notebook (teacher filtering) and by evaluate.py (old vs new GGUF), so both judge
outputs the same way. Pure Python, no model imports.
"""

from __future__ import annotations

import re

from app.critique import EXAMPLE_ANSWER, EXAMPLE_FACTS, SYSTEM_PROMPT, build_facts, coach_slides

# Extra guidance for the teacher only. The student is trained on the plain serving prompt, so it learns
# to behave like this without being told (and without the extra prompt tokens on the CPU server).
TEACHER_GUIDE = """
How to coach well (follow strictly):
- Every line under 'Slide by slide:' must be specific to that slide: quote 2-4 short phrases from its Text and say
  which to keep, which to cut or move to speaker notes, and whether to merge it with a named neighbouring slide
  (use the OUTLINE) or split it into two slides with what goes on each.
- If a slide has no Text (an image or chart slide), give one concrete layout fix for its stated problems instead.
- The suggested title is a short claim (3-9 words) built only from that slide's own words: no new facts, no new numbers.
  Never reuse the deck's name or the current title unchanged.
- Under 'Deck-wide:' only cover fixes that the slide lines did not already cover. Do not repeat the PRIORITY FIXES
  word for word: say what to do and why it matters for the audience in your own words.
- Every number you write (scores, slide numbers, sizes, counts, limits) must appear in the facts. Do not invent
  statistics, product features, customers or results.
- Plain text, no markdown bold or headings, under 180 words: one or two sentences per slide line.
"""


def teacher_messages(report: dict) -> list[dict]:
    """Serving chat plus TEACHER_GUIDE appended to the system prompt."""
    return [
        {"role": "system", "content": SYSTEM_PROMPT + "\n" + TEACHER_GUIDE.strip()},
        {"role": "user", "content": EXAMPLE_FACTS},
        {"role": "assistant", "content": EXAMPLE_ANSWER},
        {"role": "user", "content": build_facts(report)},
    ]


# --------------------------------------------------------------------------- checks

_NUM_RE = re.compile(r"(?<![\w.])\$?(\d+(?:[.,]\d+)*)")
_LIST_MARK_RE = re.compile(r"^\s*(?:\d+[.)]|-)\s+", re.MULTILINE)
_SLIDE_REF_RE = re.compile(r"\bslides?\s+((?:\d+(?:\s*(?:,|and|to|-|–)\s*)?)+)", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]+")
_TITLE_RE = re.compile(r"Suggested title:\s*[\"“']([^\"”']{2,120})[\"”']", re.IGNORECASE)
STOP = set("""a an the and or of to in on for with by at from is are be as it its this that these those your you
we our not no into than then so if but up out over more most less very just only also each per about""".split())


def _norm_num(n: str) -> str:
    n = n.replace(",", "")
    return n.rstrip("0").rstrip(".") if "." in n else n.lstrip("0") or "0"


def numbers_in(text: str) -> set[str]:
    return {_norm_num(m.group(1)) for m in _NUM_RE.finditer(text)}


def invented_numbers(answer: str, facts: str) -> list[str]:
    """Numbers in the answer that never appear in the facts (list markers like '1.' are ignored)."""
    allowed = numbers_in(facts)
    body = _LIST_MARK_RE.sub("", answer)
    return sorted(n for n in numbers_in(body) if n not in allowed)


def slide_refs(answer: str) -> set[int]:
    out = set()
    for m in _SLIDE_REF_RE.finditer(answer):
        out |= {int(x) for x in re.findall(r"\d+", m.group(1))}
    return out


def content_words(text: str) -> set[str]:
    return {w.lower() for w in _WORD_RE.findall(text) if w.lower() not in STOP and len(w) > 2}


def check(answer: str, report: dict) -> list[str]:
    """Problems that disqualify a teacher answer (empty list = keep). Also used as eval counters."""
    facts = build_facts(report)
    problems = []
    if bad := invented_numbers(answer, facts):
        problems.append("invented_numbers:" + ",".join(bad[:5]))
    n_slides = len(report.get("slides") or [])
    if any(r < 1 or r > max(n_slides, 1) for r in slide_refs(answer)):
        problems.append("bad_slide_ref")
    words = len(answer.split())
    if words > 210:
        problems.append("too_long")
    if words < 40:
        problems.append("too_short")
    if "**" in answer or answer.lstrip().startswith("#"):
        problems.append("markdown")
    if not re.search(r"^Tip:", answer, re.MULTILINE):
        problems.append("no_tip")
    weak = coach_slides(report)
    if weak:
        if "Slide by slide:" not in answer:
            problems.append("no_slide_section")
        missing = [s["index"] for s in weak if not re.search(rf"^- Slide {s['index']}\b", answer, re.MULTILINE)]
        if missing:
            problems.append("missing_slides:" + ",".join(map(str, missing)))
        # Each slide line ends with one short suggested title (not a pasted list of the slide's lines).
        for line in re.findall(r"^- Slide \d+\b.*$", answer, re.MULTILINE):
            titles = _TITLE_RE.findall(line)
            if len(titles) != 1 or "|" in line or len(titles[0].split()) > 12:
                problems.append("bad_title")
                break
    return problems


# --------------------------------------------------------------------------- metrics

def _ngrams(words: list[str], n: int) -> set[tuple]:
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def metrics(answer: str, report: dict) -> dict:
    """Specificity and grounding numbers for one answer (higher specificity, lower restating = better)."""
    facts = build_facts(report)
    weak = coach_slides(report)
    fixes_text = " ".join(f"{f['title']} {f['detail']}" for f in report.get("top_fixes") or [])
    covered = [s for s in weak if re.search(rf"^- Slide {s['index']}\b", answer, re.MULTILINE)]
    # How many of the coached slides get advice that uses that slide's own words.
    grounded = 0
    for s in covered:
        m = re.search(rf"^- Slide {s['index']}\b(.*)$", answer, re.MULTILINE)
        line_words = content_words(m.group(1) if m else "")
        slide_words = content_words(" ".join(s.get("text") or []) + " " + (s.get("title") or ""))
        fix_words = content_words(" ".join(f.get("fix", "") + " " + f.get("message", "") for f in s.get("flags") or []))
        if len(line_words & (slide_words - fix_words)) >= 2:
            grounded += 1
    # Format-free version (fair to the old prompt, which has no per-slide lines): coached slides whose own
    # words appear anywhere in the answer.
    answer_words = content_words(answer)
    anywhere = 0
    for s in weak:
        slide_words = content_words(" ".join(s.get("text") or []) + " " + (s.get("title") or ""))
        fix_words = content_words(" ".join(f.get("fix", "") + " " + f.get("message", "") for f in s.get("flags") or []))
        anywhere += len(answer_words & (slide_words - fix_words - content_words(fixes_text))) >= 2
    titles = _TITLE_RE.findall(answer)
    current = {(s.get("title") or "").strip().lower() for s in report.get("slides") or []}
    fresh_titles = [t for t in titles if t.strip().lower() not in current]
    # Share of the answer's 4-grams copied from the PRIORITY FIXES text (the old model's habit).
    a4 = _ngrams([w.lower() for w in _WORD_RE.findall(answer)], 4)
    f4 = _ngrams([w.lower() for w in _WORD_RE.findall(fixes_text)], 4)
    return {
        "words": len(answer.split()),
        "invented_numbers": len(invented_numbers(answer, facts)),
        "slides_to_coach": len(weak),
        "slides_covered": len(covered),
        "slides_grounded": grounded,
        "slides_grounded_anywhere": anywhere,
        "new_titles": len(fresh_titles),
        "restated_fixes": round(len(a4 & f4) / max(len(a4), 1), 3),
        "problems": check(answer, report),
    }
