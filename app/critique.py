"""Self-hosted AI coaching layer (Phase 2).

The deterministic audit is compressed into short structured facts and given to a 4-bit GGUF
model (default: Qwen2.5-1.5B-Instruct Q4_K_M) running on the server CPU via llama.cpp.
Tokens are streamed to the browser. If the model is missing, busy, slow or fails, we fall
back to the rule-based top fixes, so the visitor always gets coaching.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

log = logging.getLogger(__name__)

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
# Fine-tuned coach (LoRA on Qwen2.5-1.5B-Instruct, see training/coach/): more slide-specific advice and no
# invented numbers on the 20-deck eval. Falls back to the base model when the tuned file is not present.
TUNED_LLM = MODELS_DIR / "coach-qwen2.5-1.5b-q4_k_m.gguf"
BASE_LLM = MODELS_DIR / "qwen2.5-1.5b-instruct-q4_k_m.gguf"
DEFAULT_LLM = TUNED_LLM if TUNED_LLM.exists() else BASE_LLM
MAX_TOKENS = int(os.environ.get("CRITIQUE_MAX_TOKENS", "420"))
TIMEOUT_S = float(os.environ.get("CRITIQUE_TIMEOUT_S", "90"))
QUEUE_WAIT_S = float(os.environ.get("CRITIQUE_QUEUE_WAIT_S", "20"))

SYSTEM_PROMPT = (
    "You are a concise, encouraging presentation coach. Turn the audit facts into specific coaching for the presenter. "
    "Rules: use only the facts given; never invent numbers, results, names or sections (every number you write must "
    "appear in the facts); plain text only; under 190 words. "
    "Format: one verdict sentence that states the score and the strongest and weakest areas. "
    "Then 'Slide by slide:' with one line per slide listed under SLIDES TO COACH, in the given order, starting "
    "'- Slide N:'. Say exactly what to cut, keep, merge or split, quoting a few of the slide's own words, and end the "
    "line with a suggested title in quotes that states the slide's point using only its own content. "
    "Then 'Deck-wide:' with numbered lines for the PRIORITY FIXES not already covered slide by slide (missing "
    "sections, timing, fonts, colours), saying where and why it matters for the stated audience. "
    "Then one line starting 'Tip:' with a delivery tip suited to that audience."
)

AUDIENCE = {
    "meeting": "your colleagues and decision-makers", "client": "the client",
    "hackathon": "hackathon judges", "college": "your professor and classmates", "viva": "the examiners",
    "investor": "investors", "research": "researchers and reviewers", "custom": "your audience",
}
# Friendly names: a small model misreads e.g. "content density 100" as "the content is dense".
CRITERIA_LABELS = {
    "content_density": "concise text", "typography": "font sizes", "structure": "structure",
    "readability": "readability", "images": "image quality", "pacing": "pacing",
    "contrast": "text contrast", "design": "layout and design", "visual_polish": "visual polish",
}

EXAMPLE_FACTS = """Purpose: Investor pitch. Audience: investors.
Score: 48/100. Strongest: structure (80). Weakest: font sizes (30).
PRIORITY FIXES:
1. Increase small font sizes: Raise all body text to at least 28 pt; cut words if it no longer fits. (slides 2, 5)
2. Add the 'Traction' section: No slide covers Traction. Add it after slide 4.
3. Fix low-contrast text: Use dark text on light backgrounds (slide 3)
SLIDES TO COACH:
Slide 2 "Market" (64 words, 7 lines). Problems: 64 words (limit 30 for Investor pitch); Text as small as 14 pt (minimum 28 pt).
Text: "Global freight spend is $9T" | "SMEs ship 40% of freight" | "Most brokers still use phone and email" | "Fragmented carriers" | "Opportunity in Asia"
Slide 3 "Our approach" (22 words, 3 lines). Problems: Text contrast 2.1:1 (needs 4.5:1).
Text: "Instant quotes from 300 carriers" | "Live tracking" | "Pay on delivery"
OUTLINE: 1 FreightLink | 2 Market | 3 Our approach | 4 Product demo | 5 Team | 6 The ask
Context: limits: 30 words per slide, 28 pt minimum font."""

EXAMPLE_ANSWER = """Your deck scores 48/100: the story is well structured, but small font sizes are holding it back.

Slide by slide:
- Slide 2: keep "Global freight spend is $9T" and "SMEs ship 40% of freight", cut "Fragmented carriers" and "Opportunity in Asia" or move them to your notes, and set what is left in large type. Suggested title: "SMEs ship 40% of a $9T freight market".
- Slide 3: the three points are clear; put them in dark text on a light background so they read from the back row. Suggested title: "Instant quotes from 300 carriers".

Deck-wide:
1. Raise the body text on slide 5 to at least 28 pt too; investors often read decks on a laptop or phone.
2. Add a Traction slide after slide 4; investors want proof that customers already want this.

Tip: Rehearse until you can state each slide's point in one sentence."""

class _LLM:
    def __init__(self):
        self._load_lock = threading.Lock()
        self.gen_lock = threading.Lock()  # llama.cpp contexts are not thread-safe
        self._model = None
        self._tried = False

    @property
    def path(self) -> Path:
        return Path(os.environ.get("LLM_PATH", DEFAULT_LLM))

    def get(self):
        if self._tried:
            return self._model
        with self._load_lock:
            if not self._tried:
                if os.environ.get("DISABLE_LLM") == "1":
                    log.info("LLM disabled by DISABLE_LLM=1")
                elif not self.path.exists():
                    log.warning("LLM not found at %s; coaching will use rule-based fallback", self.path)
                else:
                    try:
                        from llama_cpp import Llama

                        threads = int(os.environ.get("LLM_THREADS", "0")) or max(1, min(8, os.cpu_count() or 2))
                        self._model = Llama(
                            model_path=str(self.path), n_ctx=4096, n_threads=threads,
                            n_batch=256, verbose=False,
                        )
                    except Exception:
                        log.exception("Failed to load LLM; using rule-based fallback")
                self._tried = True
        return self._model


LLM = _LLM()


SEVERITY_WEIGHT = {"high": 3.0, "medium": 2.0, "low": 1.0}
MAX_COACH_SLIDES = 3
MAX_TEXT_LINES = 4
MAX_OUTLINE = 24


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text).split()).replace('"', "'")
    if len(text) <= n:
        return text
    cut = text[:n].rsplit(" ", 1)[0]
    return (cut or text[:n]) + "..."


def coach_slides(report: dict, limit: int = MAX_COACH_SLIDES) -> list[dict]:
    """The slides with the heaviest slide-level flags, most severe first (ties: earlier slide first)."""
    weighted = []
    for s in report.get("slides") or []:
        flags = s.get("flags") or []
        if flags:
            w = sum(SEVERITY_WEIGHT.get(f.get("severity"), 1.0) for f in flags)
            weighted.append((-w, s.get("index", 0), s))
    weighted.sort(key=lambda t: (t[0], t[1]))
    return [s for _, _, s in weighted[:limit]]


def _slide_facts(s: dict) -> list[str]:
    title = f'"{_clip(s["title"], 60)}"' if s.get("title") else "(no title)"
    bits = [f"{s.get('word_count', 0)} words", f"{len(s.get('text') or [])} lines"]
    for key, word in (("image_count", "image"), ("chart_count", "chart"), ("table_count", "table")):
        if s.get(key):
            bits.append(f"{s[key]} {word}{'s' if s[key] > 1 else ''}")
    seen, problems = set(), []
    for f in s.get("flags") or []:
        msg = _clip(f.get("message", ""), 90).rstrip(".")
        if msg and msg not in seen and len(problems) < 4:
            seen.add(msg)
            problems.append(msg)
    out = [f"Slide {s.get('index')} {title} ({', '.join(bits)}). Problems: {'; '.join(problems)}."]
    lines = [_clip(t, 70) for t in (s.get("text") or []) if str(t).strip()][:MAX_TEXT_LINES]
    if lines:
        out.append("Text: " + " | ".join(f'"{t}"' for t in lines))
    return out


def build_facts(report: dict) -> str:
    """Compact, model-friendly summary. Leads with the already-ranked fixes, then the weakest slides with their
    own words, so a small model can coach slide by slide using verified facts only."""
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

    weak = coach_slides(report)
    if weak:
        lines.append("SLIDES TO COACH:")
        for s in weak:
            lines.extend(_slide_facts(s))
    slides = report.get("slides") or []
    if slides:
        outline = " | ".join(f"{s.get('index')} {_clip(s.get('title') or '(no title)', 40)}" for s in slides[:MAX_OUTLINE])
        more = f" | ... ({len(slides) - MAX_OUTLINE} more)" if len(slides) > MAX_OUTLINE else ""
        lines.append(f"OUTLINE: {outline}{more}")

    extra = []
    if d.get("time_limit_min"):
        extra.append(f"{d.get('analyzed_slides')} slides for {d['time_limit_min']:g} minutes")
    extra.append(f"limits: {p.get('max_words_per_slide')} words per slide, {p.get('min_font_pt')} pt minimum font")
    lines.append("Context: " + "; ".join(extra) + ".")
    return "\n".join(lines)


def chat_messages(report: dict) -> list[dict]:
    """The exact chat sent to the model; the fine-tuned coach is trained on this same format."""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": EXAMPLE_FACTS},
        {"role": "assistant", "content": EXAMPLE_ANSWER},
        {"role": "user", "content": build_facts(report)},
    ]


def fallback_text(report: dict) -> str:
    fixes = report.get("top_fixes") or []
    score = report.get("scores", {}).get("overall")
    if not fixes:
        return f"Your deck scored {score}/100 and no major issues were found. Rehearse your timing and keep slides simple."
    out = [f"Your deck scored {score}/100. Top priorities:"]
    for i, f in enumerate(fixes, 1):
        out.append(f"{i}. {f['title']}: {f['detail']}")
    return "\n".join(out)


def stream_critique(report: dict) -> Iterator[dict]:
    """Yield events: {'type': 'token', 'text'}, then {'type': 'done', 'source': 'qwen'|'rules', ...}."""
    model = LLM.get()
    if model is None:
        yield {"type": "token", "text": fallback_text(report)}
        yield {"type": "done", "source": "rules", "reason": "model_unavailable"}
        return
    if not LLM.gen_lock.acquire(timeout=QUEUE_WAIT_S):
        yield {"type": "token", "text": fallback_text(report)}
        yield {"type": "done", "source": "rules", "reason": "busy"}
        return
    produced = False
    try:
        t0 = time.monotonic()
        stream = model.create_chat_completion(
            messages=chat_messages(report), stream=True, max_tokens=MAX_TOKENS,
            temperature=0.2, top_p=0.9, repeat_penalty=1.05,
        )
        for chunk in stream:
            text = chunk["choices"][0].get("delta", {}).get("content")
            if text:
                produced = True
                yield {"type": "token", "text": text}
            if time.monotonic() - t0 > TIMEOUT_S:
                yield {"type": "done", "source": "qwen", "reason": "timeout"}
                return
        if not produced:
            raise RuntimeError("empty generation")
        yield {"type": "done", "source": "qwen"}
    except GeneratorExit:  # client disconnected
        raise
    except Exception:
        log.exception("LLM generation failed")
        if not produced:
            yield {"type": "token", "text": fallback_text(report)}
        yield {"type": "done", "source": "rules", "reason": "error"}
    finally:
        LLM.gen_lock.release()
