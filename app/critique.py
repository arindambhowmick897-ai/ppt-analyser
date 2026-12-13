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

DEFAULT_LLM = Path(__file__).resolve().parent.parent / "models" / "qwen2.5-1.5b-instruct-q4_k_m.gguf"
MAX_TOKENS = int(os.environ.get("CRITIQUE_MAX_TOKENS", "380"))
TIMEOUT_S = float(os.environ.get("CRITIQUE_TIMEOUT_S", "90"))
QUEUE_WAIT_S = float(os.environ.get("CRITIQUE_QUEUE_WAIT_S", "20"))

SYSTEM_PROMPT = (
    "You are a concise, encouraging presentation coach. Turn the audit into coaching for the presenter. "
    "Rules: keep the PRIORITY FIXES in the given order with exactly the given slide numbers; "
    "never invent numbers, slide titles, names or sections; plain text only; under 170 words. "
    "Format: one verdict sentence that states the score and the strongest and weakest areas; "
    "then 'Top priorities:' with one numbered line per priority fix, saying what to do and why it matters "
    "for the stated audience (refer to them only as the stated audience); "
    "then one line starting 'Tip:' with a delivery tip suited to that audience."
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
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": EXAMPLE_FACTS},
            {"role": "assistant", "content": EXAMPLE_ANSWER},
            {"role": "user", "content": build_facts(report)},
        ]
        stream = model.create_chat_completion(
            messages=messages, stream=True, max_tokens=MAX_TOKENS,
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
