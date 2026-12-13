"""Deterministic "Generate Prompt for Your AI" builder.

Turns an audit report into a ready-to-paste, 5-part prompt for ChatGPT, Claude, Gemini,
Copilot or Gamma. Pure string formatting: no model calls, no extra compute.
"""

from __future__ import annotations

MAX_SLIDE_TEXT_CHARS = 700
MAX_PROMPT_SLIDES = 60


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_prompt(report: dict, custom_rubric: str | None = None) -> str:
    profile = report["profile"]
    deck = report["deck"]
    sections = report.get("sections", [])
    slides = report.get("slides", [])
    deck_flags = report.get("deck_flags", [])
    lines: list[str] = []
    add = lines.append

    # 1. Context & goal
    add("You are an expert presentation designer and editor. Improve my PowerPoint deck using the audit below.")
    add("")
    add("## 1. Deck context & goal")
    add(f"- Purpose: {profile['label']}")
    if profile.get("purpose_note"):
        add(f"- Details from me: {profile['purpose_note']}")
    if deck.get("time_limit_min"):
        ideal = deck.get("ideal_slides")
        add(f"- Time limit: {deck['time_limit_min']:g} minutes" + (f" (target about {ideal} slides)" if ideal else ""))
    add(f"- Current length: {deck.get('analyzed_slides', len(slides))} slides")
    add(f"- Audit score: {report['scores']['overall']}/100")
    if custom_rubric and custom_rubric.strip():
        add("- Grading rubric the deck must satisfy:")
        for row in custom_rubric.strip().splitlines():
            if row.strip():
                add(f"    {row.strip()}")
    add("")

    # 2. Missing / weak sections
    add("## 2. Sections to add or strengthen")
    gaps = [s for s in sections if s["status"] != "covered"]
    if not gaps:
        add("- All expected sections are present. Keep the current structure.")
    for s in gaps:
        if s["status"] == "missing":
            where = f" Place it after slide {s['suggested_after_slide']}." if s.get("suggested_after_slide") else ""
            add(f"- ADD a slide for '{s['name']}' (currently missing).{where}")
        else:
            add(f"- STRENGTHEN '{s['name']}' on slide {s['best_slide']}: make it explicit with a clear title and 3-5 key points.")
    add("")

    # 3. Deck-wide design rules
    add("## 3. Deck-wide rules to apply")
    add(f"- Maximum {profile['max_words_per_slide']} words per slide; move extra detail into speaker notes.")
    add(f"- Minimum font size {profile['min_font_pt']:g} pt for all body text.")
    add("- At most 2 font families (one for headings, one for body) and 3-6 bullets per slide.")
    add("- Every slide gets a short title that states its main point.")
    add("- Keep high text-to-background contrast and a consistent colour palette.")
    fonts = deck.get("fonts_used") or []
    if len(fonts) > 2:
        add(f"- Fonts currently in use ({', '.join(fonts)}): consolidate them.")
    palette = (report.get("visual") or {}).get("palette") or []
    if palette:
        add("- Current dominant colours: " + ", ".join(c["hex"] for c in palette[:6])
            + ". Keep one primary, one or two accents and neutrals; ensure WCAG contrast (4.5:1 body, 3:1 large text).")
    for f in deck_flags:
        if f["code"] not in {"MISSING_SECTION"}:
            add(f"- {f['message']} → {f['fix']}")
    add("")

    # 4. Slide-by-slide
    add("## 4. Slide-by-slide content and issues")
    for s in slides[:MAX_PROMPT_SLIDES]:
        add(f"### Slide {s['index']}: {s['title'] or '(no title)'}")
        body = " | ".join(s.get("text") or [])
        add(f"Current text: {_clip(body, MAX_SLIDE_TEXT_CHARS) if body else '(no body text)'}")
        extras = []
        if s.get("image_count"):
            extras.append(f"{s['image_count']} image(s)")
        if s.get("chart_count"):
            extras.append(f"{s['chart_count']} chart(s)")
        if s.get("table_count"):
            extras.append(f"{s['table_count']} table(s)")
        if extras:
            add(f"Visuals: {', '.join(extras)}")
        if s.get("flags"):
            add("Fix:")
            for f in s["flags"]:
                add(f"- {f['message']} → {f['fix']}")
        else:
            add("Fix: no issues found; keep it, only polish wording.")
        add("")
    if len(slides) > MAX_PROMPT_SLIDES:
        add(f"(Slides {MAX_PROMPT_SLIDES + 1}-{len(slides)} omitted for length; apply the same rules to them.)")
        add("")

    # 5. Output instructions
    add("## 5. What I want back")
    add("1. A revised slide-by-slide outline: for each slide give the new title, the rewritten on-slide text "
        "(within the word limit), speaker notes for any detail you removed, and a short layout/visual suggestion.")
    add("2. Insert the new or strengthened sections listed in part 2 at the positions given.")
    add("3. Keep my facts, numbers and names unchanged; do not invent data. Mark anything you need from me as [TODO].")
    add("4. If you can edit or generate .pptx files (for example Copilot in PowerPoint or Gamma), apply these changes "
        "directly to the deck instead of only describing them.")
    return "\n".join(lines).strip() + "\n"
