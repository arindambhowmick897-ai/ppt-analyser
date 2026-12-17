Held-out decks: 20. CPU threads: 2.

| Variant | Specific slides (own words, anywhere) | Slide lines | New titles / coached slide | Restated top-fix 4-grams | Answers with invented numbers | Invented numbers | Format problems | Words (mean) | CPU s (median / p90 / max) |
|---|---|---|---|---|---|---|---|---|---|
| old | 2% | 0% | 0.00 | 28% | 0/20 | 0 | 1/20 | 128 | 13.5 / 16.0 / 21.3 |
| base_newprompt | 75% | 95% | 0.54 | 16% | 1/20 | 1 | 5/20 | 174 | 40.7 / 59.6 / 71.7 |
| tuned | 91% | 100% | 0.77 | 8% | 0/20 | 0 | 3/20 | 173 | 21.9 / 25.3 / 32.7 |

Specific slides = coached slides whose advice uses at least 2 of the slide's own words that are not in the rule text. Slide lines = coached slides with their own '- Slide N:' line. Restated = share of the answer's 4-word phrases copied from the top fixes. Invented numbers = numbers not found in the facts.

Variants: `old` = base Qwen2.5-1.5B-Instruct Q4_K_M with the previous prompt; `base_newprompt` = same model with the
slide-level prompt in `app/critique.py`; `tuned` = `coach-qwen2.5-1.5b-q4_k_m.gguf` (LoRA, this folder) with that prompt.
Run on a laptop CPU with llama-cpp-python 0.3.19, 2 threads (Colab's llama.cpp wheel would not load on Python 3.13).

Decision (2026-12-17): `tuned` is the default. It is the most slide-specific (91% vs 75% / 2%) with no invented numbers,
and on the same CPU it is about twice as fast as the base model with the new prompt. It is slower than the old
coach (median 21.9 s vs 13.5 s, max 32.7 s), slightly above the ~20 s target. The deterministic report shows first,
so the coach text only streams in underneath it. The rule-based top fixes remain the fallback.
