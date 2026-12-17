# AI coach fine-tune (slide-level coaching)

The `/critique` coach is Qwen2.5-1.5B-Instruct (Q4_K_M GGUF, llama.cpp on CPU). With the old prompt it mostly
restated the rule-based top fixes ("raise text on slides 1-8 to 24 pt"). Now it coaches **slide by slide**: what to cut,
keep, merge or split, quoting the slide's own words, and a suggested title. It uses only the audit facts.

## What changed in the app

- `app/critique.py` `build_facts` adds **SLIDES TO COACH**: the 3 slides with the heaviest flags, each with its title,
  word and line counts, its problems and its first 4 text lines. It also adds an **OUTLINE** of slide titles, so the
  model can suggest merges. The facts stay under 3,000 characters.
- New system prompt and one-shot example (Verdict, then `Slide by slide:`, `Deck-wide:`, `Tip:`). `chat_messages()` is
  the single source of the prompt, used for serving and for training, so a fine-tuned GGUF is a drop-in via `LLM_PATH`.
- The rule-based fallback is unchanged.

## Files

| File | What it does |
|---|---|
| `make_reports.py` | Runs the real analyzer (with LibreOffice rendering) on many decks; one random purpose and time limit per deck; resumable, mirrors to Drive |
| `coach_lib.py` | Teacher prompt (serving prompt + `TEACHER_GUIDE`), output checks (invented numbers, bad slide references, format, titles) and quality metrics |
| `coach_finetune.ipynb` | **The Colab run**: reports (CPU) → teacher drafts with vLLM (GPU) → Unsloth LoRA + Q4_K_M GGUF (GPU) → eval |
| `evaluate.py` | Old vs new on held-out reports on CPU, with metrics and latency. Writes `eval_table.md` and `answers.jsonl` |
| `legacy_prompt.py` | The prompt before this work (commit 91ec060), used only as the `old` baseline |

## Data and models (all open, Colab only)

- Decks: Zenodo10K (all licences except `other-closed`, per the owner's non-commercial decision) and PPTArena (MIT).
  Licences are in `training/taste/DATA.md`. `attribution.csv` is saved to Drive. Decks and reports never go into git.
- Teacher: `Qwen/Qwen2.5-14B-Instruct-AWQ` on an L4 or `Qwen/Qwen2.5-32B-Instruct-AWQ` on a ≥40 GB GPU (both
  Apache-2.0). It runs offline with vLLM on Colab and is never deployed or called as an API.
- A teacher draft is dropped if it cites a number that is not in the facts, refers to a slide that does not exist,
  skips a coached slide, has no `Tip:`, uses markdown, gives a title list instead of one short title, or runs over
  210 words. The best of 3 drafts that pass is kept.
- Student: `unsloth/Qwen2.5-1.5B-Instruct` (Apache-2.0) with LoRA r=16 on all linear layers, 2 epochs, loss on
  the final answer only. It is exported as Q4_K_M GGUF.

## Run it

1. `git archive --format=zip -o ppt-analyzer-code.zip HEAD`, then upload the zip to `MyDrive/ppt-coach/`.
2. Open `coach_finetune.ipynb` in Colab and run the stages in order (`STAGE` in the first cell):
   `reports` (CPU High-RAM) → `teacher` (L4/A100) → restart the runtime → `train` (GPU) → `eval`.
3. Copy `MyDrive/ppt-coach/model/coach-qwen2.5-1.5b-q4_k_m.gguf` to `models/` and `eval_reports.jsonl` anywhere, then
   check latency on the laptop:

```powershell
uv run python -m training.coach.evaluate eval_reports.jsonl coach_eval --threads 2 --variant "old=models/qwen2.5-1.5b-instruct-q4_k_m.gguf:legacy" --variant "tuned=models/coach-qwen2.5-1.5b-q4_k_m.gguf:new"
```

4. Swap the model only if `tuned` wins on specificity, has no more invented numbers, and stays under about 20 s:
   the app now prefers `models/coach-qwen2.5-1.5b-q4_k_m.gguf` when present (see `eval_table.md`); in Docker pass `--build-arg COACH_REPO=<hf repo>`.
