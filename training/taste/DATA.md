# Taste judge: data and licences

Checked on 2026-12-13.

## Decks: Zenodo10K (`Forceless/Zenodo10K` on Hugging Face)

- About 10,448 `.pptx` files crawled from Zenodo by the PPTAgent authors (Zheng et al., 2025, arXiv:2501.03936).
- **The dataset has no single licence.** Its card says every file is "distributed under a clear and compliant license", and each file keeps **its own Zenodo licence**. The licence is the first folder in the repo path (`pptx/<license>/<year>/...`) and the `license` column in `data/pptx-00000-of-00001.parquet`.
- Licence counts in the metadata parquet:

| Licence | Decks | Used? |
|---|---:|---|
| cc-by-4.0 | 9,758 | yes |
| cc-by-sa-4.0 | 222 | yes |
| cc-zero | 185 | yes |
| cc-by-nc-4.0, cc-by-nc-sa-*, cc-by-nc-*, cc-nc | ~95 | **no** (non-commercial) |
| cc-by-nc-nd-*, cc-by-nd-* | ~45 | **no** (no derivatives: our degraded copies are derivatives) |
| other-closed, notspecified, other-open, other-at, nlpl | ~34 | **no** (unclear terms) |
| cc-by (other versions), cc-pddc, other-pd, mit-license, apache2.0, bsd-3-clause, etalab-2.0, ogl-uk-3.0 | ~75 | yes |

- `fetch_zenodo.py` downloads only the allowed licences (the `ALLOWED` set). That is about 10,200 decks, nearly all CC BY 4.0.
- **Attribution:** CC BY and CC BY-SA require credit. `fetch_zenodo.py` writes `attribution.csv` (title, DOI, URL, licence) next to the decks. Keep it with any rendered or derived data. Credit "Zenodo10K / PPTAgent and the original Zenodo authors" in the README when the model ships.
- **ShareAlike:** CC BY-SA applies to adapted copies of the decks themselves. We never publish the slide images or degraded decks, only model weights. To be extra careful, drop `cc-by-sa*` from `ALLOWED`. You lose about 2% of the decks.
- Nothing from Zenodo10K is committed to this repo. `.pptx`, rendered PNGs and model files are all gitignored.

## Labels

- **Synthetic preference pairs** (`degrade.py`) come from breaking slides in controlled ways, so they need no human or proprietary data.
- **Teacher labels (optional):** `Qwen2.5-VL-7B-Instruct` (Apache-2.0) runs offline on Colab only. It is never deployed and never used through an API.
- **Human check:** about 300 pairs judged by the owner and friends (`eval.py`). These are their own judgements and are used only for evaluation.

## Encoders (frozen, served inside the ONNX file)

| Key | Model | Licence |
|---|---|---|
| `clip` (default) | `openai/clip-vit-base-patch32` | MIT |
| `siglip` | `google/siglip-base-patch16-224` | Apache-2.0 |

## Not used here

`SlideAudit`, `Devpost` (research-only) and `SlideVQA` are listed in CLAUDE.md, but this model does not use them. Check each one's licence before adding it.
