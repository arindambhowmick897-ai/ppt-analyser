"""The coach prompt as it was before the slide-level fine-tune (commit 91ec060), kept only so evaluate.py
can compare the old production setup (base model + this prompt) with the new one."""

from __future__ import annotations

from app.critique import AUDIENCE, CRITERIA_LABELS

SYSTEM_PROMPT = (
    "You are a concise, encouraging presentation coach. Turn the audit into coaching for the presenter. "
    "Rules: keep the PRIORITY FIXES in the given order with exactly the given slide numbers; "
    "never invent numbers, slide titles, names or sections; plain text only; under 170 words. "
    "Format: one verdict sentence that states the score and the strongest and weakest areas; "
    "then 'Top priorities:' with one numbered line per priority fix, saying what to do and why it matters "
    "for the stated audience (refer to them only as the stated audience); "
    "then one line starting 'Tip:' with a delivery tip suited to that audience."
)

EXAMPLE_FACTS = """Purpose: Investor pitch. Audience: investors.
Score: 48/100. Strongest: structure (80). Weakest: typography (30).
PRIORITY FIXES:
1. Increase small font sizes: Raise all body text to at least 28 pt (slides 2, 5)
2. Add the 'Traction' section: No slide covers Traction. Add it after slide 4.
3. Fix low-contrast text: Use dark text on light backgrounds (slide 3)"""

EXAMPLE_ANSWER = """Your deck scores 48/100: the story is well structured, but the typography is holding it back.

Top priorities:
1. Raise the body text on slides 2 and 5 to at least 28 pt, because investors often read decks on a laptop or phone.
2. Add a Traction slide after slide 4; investors want proof that customers already want this.
3. Fix the low-contrast text on slide 3 so it stays readable on any projector.

Tip: Rehearse until you can state each slide's point in one sentence."""


def build_facts(report: dict) -> str:
    """Compact, model-friendly summary. Leads with the already-ranked fixes so a small model
    rephrases verified facts instead of reasoning over raw data (much less hallucination)."""
    p, d, sc = report.get("profile", {}), report.get("deck", {}), report.get("scores", {})
    crit = sc.get("criteria") or {}
    audience = AUDIENCE.get(p.get("key"), "your audience")
    lines = [f"Purpose: {p.get('label', 'presentation')}. Audience: {audience}."]
    if p.get("purpose_note"):
        lines.append(f"Presenter's note: {p['purpose_note'][:200]}")
    score_line = f"Score: {sc.get('overall', '?')}/100."
    if crit:
        best = max(crit, key=crit.get)
        worst = min(crit, key=crit.get)
        label = lambda k: CRITERIA_LABELS.get(k, k.replace("_", " "))  # noqa: E731
        score_line += f" Strongest: {label(best)} ({crit[best]}). Weakest: {label(worst)} ({crit[worst]})."
    lines.append(score_line)

    lines.append("PRIORITY FIXES:")
    for i, f in enumerate(report.get("top_fixes") or [], 1):
        lines.append(f"{i}. {f['title']}: {f['detail']}")
    if not report.get("top_fixes"):
        lines.append("(none: the deck passed every check)")

    extra = []
    if d.get("time_limit_min"):
        extra.append(f"{d.get('analyzed_slides')} slides for {d['time_limit_min']:g} minutes")
    extra.append(f"limits: {p.get('max_words_per_slide')} words per slide, {p.get('min_font_pt')} pt minimum font")
    lines.append("Context: " + "; ".join(extra) + ".")
    return "\n".join(lines)


def chat_messages(report: dict) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": EXAMPLE_FACTS},
        {"role": "assistant", "content": EXAMPLE_ANSWER},
        {"role": "user", "content": build_facts(report)},
    ]
