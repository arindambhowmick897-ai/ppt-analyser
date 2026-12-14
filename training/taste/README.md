# Taste judge (learned "Visual polish" score)

The rule checks catch measurable problems such as contrast, font sizes and alignment. They cannot judge
taste, and they sometimes misjudge good design: a tidy card grid can look "cluttered" to them. The taste judge is a
small learned model that scores **how polished a rendered slide looks** (0–100). It sits **beside** the rules as
an optional `visual_polish` criterion (5% of the overall score) and never replaces them. v1 was kept out of the
score because it marked down modern dark-theme decks (its training decks were almost all white academic slides).
v2 fixed that: 93.8% held-out pair accuracy (96% on re-themed modern decks), 72% agreement with Slides-Align
human rankings (chance is 50%), and on the owner's decks a dark redesign now scores about level with its original
(79 vs 82; v1 gave 56 vs 72).

- **Model:** a frozen open image encoder (CLIP ViT-B/32 by default, MIT; or SigLIP base, Apache-2.0) feeds
  - a score head trained with a pairwise ranking loss ("this slide looks better than that one"), and
  - a multi-label flaw head that guesses which kind of problem a slide has.
- **Labels for free:** good slides are broken in controlled ways (`degrade.py`). The original is then the better
  slide of each pair. There is an optional step for teacher labels from Qwen2.5-VL-7B, run on Colab only.
- **Serving:** one ONNX int8 file (about 90 MB with CLIP), run with onnxruntime on CPU. The model is not shipped and nothing calls an API.
  If the file is absent, the app behaves exactly as before.

## Files

| File | What it does |
|---|---|
| `fetch_zenodo.py` | Downloads Zenodo10K decks (`--licences open` or `all`) and writes `attribution.csv` (see `DATA.md`) |
| `fetch_more.py` | v2: PPTArena decks (training) and Slides-Align slide images plus human rankings (testing only) |
| `reskin.py` | v2: re-lays real decks in 14 modern themes (dark, light, bold), giving "good" slides that are not white academic slides |
| `render.py` | Renders decks to slide PNGs (about 512 px wide) with the app's own LibreOffice → PyMuPDF path |
| `degrade.py` | Renders originals plus R degraded copies per deck and writes `pairs.csv` (original, degraded, better=original, degradation) |
| `taste_lib.py` | Encoder, heads, embedding, training loop, calibration (shared by the notebook and the CLI) |
| `train.py` | CLI training. `--encoder tiny` gives a CPU smoke run with no download |
| `train_head.ipynb` | **The real training run, on Google Colab** (GPU) |
| `export_onnx.py` | Exports encoder + heads to ONNX, quantises to int8 and embeds the calibration and flaw names |
| `eval.py`, `pairs_template.csv` | Human check: builds a judging kit (`judge.html`) and scores model agreement; `slides-align` scores against published human rankings |
| `DATA.md` | Dataset and encoder licences |

Degradations: `small_text`, `misaligned`, `palette_clash`, `clutter`, `stretched_image`, `low_contrast`.

## Train on Google Colab (Pro)

1. **Get the code to Colab**, in one of two ways:
   - *No GitHub needed:* make a zip with
     `git archive --format=zip -o ppt-analyzer-code.zip HEAD` and upload it to `MyDrive/ppt-taste/` in Google Drive.
     The notebook unzips it.
   - *From GitHub (private repo):* create a fine-grained personal access token with *Contents: read* on
     `ppt-analyzer` only. In Colab, click the key icon (Secrets), add `GITHUB_TOKEN`, and allow notebook access.
     The token never appears in the notebook. The zip is used first if both are present.
2. Open `training/taste/train_head.ipynb` in Colab (File → Upload notebook).
3. Run it in two stages, so the GPU isn't paid for while LibreOffice renders on the CPU:
   - **Render stage:** choose **Runtime → Change runtime type → CPU** with *High-RAM* (more CPUs), set
     `STAGE = "render"` in the first cell, and **Run all**. It saves each finished deck to `MyDrive/ppt-taste/pairs/` as it goes, then stops.
   - **Train stage:** switch to an **L4 GPU** (a T4 works), set `STAGE = "train"`, and **Run all** again. It reuses
     the pairs on Drive, so nothing is rendered twice. If the render stage is interrupted, just Run all again: decks already on Drive are skipped.

   (`STAGE = "all"` runs everything on one GPU runtime; the GPU then sits idle during rendering.)
   Together the two stages:
   - mounts Drive and keeps everything in `MyDrive/ppt-taste/`,
   - installs LibreOffice (`apt`) and the Python packages,
   - fetches the decks, then renders and degrades them on all CPUs (each finished deck is saved to Drive, so a
     disconnect does not cost the renders),
   - embeds every slide once on the GPU, trains the heads (seconds to minutes), and prints validation accuracy
     per degradation type on held-out decks,
   - exports `MyDrive/ppt-taste/model/taste_int8.onnx` and builds `judge_kit.zip`.
4. **Optional teacher labels.** In the cell marked ⚠️ OPTIONAL, set `RUN_TEACHER = True`. Qwen2.5-VL-7B-Instruct labels
   the flaws on original slides, and the heads are retrained with those labels. It needs an L4 or A100; on a T4 it loads in 4-bit.

Rough timings: rendering takes about 5–20 s per deck per render, so 1,500 decks × 3 renders on 8 CPUs takes a few hours.
Start with `N_DECKS = 200` to check the whole flow first.

## Use the model in the app

```powershell
New-Item -ItemType Directory -Force models\taste
# copy taste_int8.onnx from Google Drive (MyDrive/ppt-taste/model/) into models\taste\
uv run uvicorn app.main:app --reload
```

The app looks for `models/taste/taste_int8.onnx`, or for the path in `TASTE_MODEL_PATH`. When the file is found, the report gains:
- `visual.visual_polish` (0–100, the deck mean) and a `visual_polish` value on each rendered slide.

It is not added to `scores.criteria`, so the overall score is the same with or without the model.

Without the file, these keys do not appear. A broken file is logged and ignored.
`models/` and `*.onnx` are gitignored. For Azure, copy the file into the image next to the other models, for example
`COPY models/taste/taste_int8.onnx /app/models/taste/` together with `ENV TASTE_MODEL_PATH=/app/models/taste/taste_int8.onnx`.

## Human check (about 300 pairs)

The notebook's last cell runs `eval.py make-kit`. It uses only decks the heads never trained on, mixes synthetic pairs with
about 30% "natural" pairs (two different real slides), and randomises the A/B order. To use the kit:
1. Unzip `judge_kit.zip` and send the `kit` folder to friends. Each person opens `kit/judge.html`, presses **A**, **B** or **S**
   (about the same), and clicks *Download my answers*, which saves `<name>_judgements.csv` in the `pairs_template.csv` format.
2. Score the model:

```powershell
uv run python -m training.taste.eval score kit kit\*_judgements.csv --model models\taste\taste_int8.onnx
```

The report includes:
- model agreement with the human majority, overall and per degradation type,
- agreement on natural pairs (the real test of taste),
- whether humans agree that the degraded slides are worse,
- inter-judge agreement,
- flaw-head accuracy per type.

## Local smoke run (CPU, no downloads)

```powershell
uv run python -m training.taste.degrade C:\path\to\decks out\pairs --rounds 2
uv run python -m training.taste.train out\pairs out\run --encoder tiny --epochs 5
uv run python -m training.taste.export_onnx out\run\heads.pt out\model\taste_int8.onnx
```

`uv run pytest tests/test_taste.py` runs the same chain on generated decks (it needs LibreOffice).

## v2: why and what changed

v1 scored 89.5% on held-out synthetic pairs but, on real decks, rated plain white academic slides far above
modern dark designs: almost every training deck was a white Zenodo deck, and two degradations add colour or darkness.
v2:
- **More and broader decks:** Zenodo10K under every licence except closed ones (training only), PPTArena's 100 real
  decks, and each deck re-laid in a modern theme (`reskin.py`), so dark and colourful slides appear on the "good" side too.
- **Grouped split:** a re-themed deck and its source share a `group`, so they are never split across train and validation.
  `pairs.csv` gains `source` and `group` columns, and validation reports accuracy per source.
- **Visible misalignment:** only shapes that lined up with another shape are moved, by 3–7% (v1 moved everything 1–3.5%,
  about 3 px at the model's 224 px input). Stretching is stronger (×1.75 or ×0.5).
- **Better human check:** the kit balances pairs across sources, half the natural pairs are plain vs modern, and
  `--own DIR` adds your own decks (the same slide from two versions of a deck). `eval.py slides-align` adds an automatic
  check against about 1,300 published human rankings of AI-made decks.
- **Faster GPU stage:** the render stage also saves `pairs.tar` on Drive, and the GPU stage unpacks that one file.

## Known limits (v1)

- Synthetic degradations teach "broken vs. intact", not fine taste between two decent slides. The natural pairs in
  the human check measure how far that carries. Teacher polish ratings (saved as `teacher_polish.json`) are the next source of
  ranking pairs between real slides.
- The 0–100 calibration is a sigmoid set halfway between typical original and degraded scores. It is relative, not absolute.
