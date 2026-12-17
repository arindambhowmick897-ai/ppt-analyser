"""Compare coach variants on held-out audit reports, on CPU, exactly as the server runs them.

    python -m training.coach.evaluate REPORTS OUT_DIR --variant old=models/base.gguf:legacy \
        --variant base_newprompt=models/base.gguf:new --variant tuned=models/coach.gguf:new [--threads 4]

REPORTS is a folder of report JSONs (make_reports.py) or a .jsonl with one report per line. Each variant is
NAME=GGUF:PROMPT, where PROMPT is `legacy` (the prompt before this fine-tune) or `new` (app.critique today).
Writes OUT_DIR/answers.jsonl (every answer + its metrics) and OUT_DIR/eval_table.md.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

from app import critique
from training.coach import legacy_prompt
from training.coach.coach_lib import metrics


def load_reports(src: Path) -> list[dict]:
    if src.is_dir():
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(src.glob("*.json"))]
    return [json.loads(line) for line in src.read_text(encoding="utf-8").splitlines() if line.strip()]


def generate(model, messages: list[dict]) -> tuple[str, float]:
    t0 = time.monotonic()
    out = []
    for chunk in model.create_chat_completion(messages=messages, stream=True, max_tokens=critique.MAX_TOKENS,
                                              temperature=0.2, top_p=0.9, repeat_penalty=1.05, seed=0):
        if text := chunk["choices"][0].get("delta", {}).get("content"):
            out.append(text)
    return "".join(out).strip(), time.monotonic() - t0


def run_variant(name: str, gguf: str, prompt: str, reports: list[dict], threads: int) -> list[dict]:
    from llama_cpp import Llama

    build = legacy_prompt.chat_messages if prompt == "legacy" else critique.chat_messages
    model = Llama(model_path=gguf, n_ctx=4096, n_threads=threads, n_batch=256, verbose=False, seed=0)
    generate(model, build(reports[0]))  # warm-up: the server keeps the model loaded and the shared prefix cached
    rows = []
    for i, rep in enumerate(reports, 1):
        answer, secs = generate(model, build(rep))
        m = metrics(answer, rep)
        rows.append({"variant": name, "deck": rep.get("source_deck", str(i)), "seconds": round(secs, 2),
                     "answer": answer, **m})
        print(f"[{name} {i}/{len(reports)}] {secs:.1f}s {m['words']}w covered {m['slides_covered']}/"
              f"{m['slides_to_coach']} invented {m['invented_numbers']} {m['problems']}", flush=True)
    del model
    return rows


def table(rows: list[dict]) -> str:
    head = ("| Variant | Specific slides (own words, anywhere) | Slide lines | New titles / coached slide | "
            "Restated top-fix 4-grams | Answers with invented numbers | Invented numbers | Format problems | "
            "Words (mean) | CPU s (median / p90 / max) |")
    lines = [head, "|" + "---|" * 10]
    for name in dict.fromkeys(r["variant"] for r in rows):
        rs = [r for r in rows if r["variant"] == name]
        coached = sum(r["slides_to_coach"] for r in rs) or 1
        secs = sorted(r["seconds"] for r in rs)
        p90 = secs[min(len(secs) - 1, int(round(0.9 * (len(secs) - 1))))]
        fmt = sum(1 for r in rs if any(not p.startswith(("invented", "no_slide_section", "missing_slides")) for p in r["problems"]))
        lines.append(
            f"| {name} | {sum(r['slides_grounded_anywhere'] for r in rs) / coached:.0%} | "
            f"{sum(r['slides_covered'] for r in rs) / coached:.0%} | {sum(r['new_titles'] for r in rs) / coached:.2f} | "
            f"{statistics.mean(r['restated_fixes'] for r in rs):.0%} | "
            f"{sum(1 for r in rs if r['invented_numbers'])}/{len(rs)} | {sum(r['invented_numbers'] for r in rs)} | "
            f"{fmt}/{len(rs)} | {statistics.mean(r['words'] for r in rs):.0f} | "
            f"{statistics.median(secs):.1f} / {p90:.1f} / {secs[-1]:.1f} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("reports", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--variant", action="append", required=True, help="NAME=GGUF:legacy|new")
    ap.add_argument("--threads", type=int, default=4, help="CPU threads (the Azure container has 2 vCPU)")
    ap.add_argument("--limit", type=int, default=20)
    args = ap.parse_args(argv)

    reports = load_reports(args.reports)[: args.limit]
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for spec in args.variant:
        name, rest = spec.split("=", 1)
        gguf, prompt = rest.rsplit(":", 1)
        assert prompt in ("legacy", "new"), spec
        rows += run_variant(name, gguf, prompt, reports, args.threads)
        with open(args.out / "answers.jsonl", "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    md = (f"Held-out decks: {len(reports)}. CPU threads: {args.threads}.\n\n" + table(rows) + "\n\n"
          "Specific slides = coached slides whose advice uses at least 2 of the slide's own words that are not in "
          "the rule text. Slide lines = coached slides with their own '- Slide N:' line. Restated = share of the "
          "answer's 4-word phrases copied from the top fixes. Invented numbers = numbers not found in the facts.\n")
    (args.out / "eval_table.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
