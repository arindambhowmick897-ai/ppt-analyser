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

## Candidate sources for v2 (web search on 2026-12-14, nothing downloaded yet)

v1 learned that white academic slides are good, because Zenodo10K is almost all white academic slides.
v2 needs modern, dark-theme and designed decks. Each licence below must be confirmed on the source page before
anything is downloaded.

**Usable (open licence, can be redistributed or adapted):**

| Source | What | Licence (as stated) | Why it helps |
|---|---|---|---|
| [libreoffice-impress-templates](https://github.com/dohliam/libreoffice-impress-templates) | ~250 Impress templates in packs (Apache OpenOffice, Fedora, KDE, LibreOffice CfT...) | CC BY-SA or open, per pack | Real designed themes, some dark. Fill them with Zenodo text to make modern-looking "good" slides |
| [SlidesCarnival](https://www.slidescarnival.com/?p=27) | Hundreds of modern free templates, many dark | CC BY 4.0, keep the credit. Only reselling unmodified templates is banned | The best fit for modern and dark designs. Download them one by one; no bulk API |
| [Marp community themes](https://github.com/rnd195/marp-community-themes), [revealjs-themes](https://github.com/dzello/revealjs-themes), reveal.js built-ins (Black, Night) | Markdown slide themes, CSS | MIT | Render Zenodo text in dozens of modern themes to get unlimited synthetic decks |
| [Datacluster multi-domain sample](https://huggingface.co/datasets/Dataclusterlabspvtltd/multi-domain-powerpoint-presentation-dataset) | Public sample of business, education and other decks | CC BY 4.0 (the full set is paid; don't use it) | Non-academic styles |
| [govdocs1](https://corpora.tika.apache.org/base/docs/govdocs1/) | ~1M US government files, including many .ppt/.pptx | US public domain (mostly) | Lots of real decks, though old styles (2000s) |
| Wikimedia Commons presentations | Talk slides as PDF | CC BY / CC BY-SA, per file | Small, varied real talks |

**Evaluation or research only (don't train on these without checking the terms):**

| Source | What | Notes |
|---|---|---|
| [SlidesGen-Bench / Slides-Align1.5k](https://github.com/YunqiaoYang/SlidesGen-Bench) (EMNLP 2026) | ~1,500 human preference judgements between AI-generated decks, 9 systems | Human taste labels on modern decks, the closest match to our task. Licence not confirmed: check the repo LICENSE. Ideal as a second human check |
| [PPTArena](https://huggingface.co/datasets/mofengenden/PPTArena) | 100 real decks, 2,125 slides (academia, business, design) | Card has a `license_note`. Not confirmed |
| [SlideTailor PSP](https://huggingface.co/datasets/yyyang/SlideTailor-PSP-dataset) | 50 paper-slide pairs plus 10 templates | Annotations CC BY 4.0, slides belong to their owners |
| InfoVis, LPM (lecture slides), SlideVQA | Slide images | Non-commercial or unclear: skip |

**Not allowed:** SlidesMania (bans putting templates into databases or redistributing them), PresentationGO (bans
republishing; credit required), Slidesgo (no statement on dataset or training use), SlideShare and other
scraped decks, and paid template stores.

**Suggested v2 mix:** Zenodo10K for content and variety, plus the same Zenodo text re-laid onto
SlidesCarnival, LibreOffice and Marp/reveal.js themes. This teaches the model that dark and colourful themes
can be good, and it is the theme-swapped versions, not the colours, that get degraded. Use Slides-Align1.5k
(if its licence allows) and the owner's own decks as the human check.

### Owner's decision (2026-12-14): non-commercial training data is allowed

The data is used only to train the model, and the app is a free, non-commercial portfolio site. So sources marked
non-commercial (NC) or research-only can be used as well. If the app is ever monetised, retrain without them.
Sites whose terms ban collecting or redistributing their files are still excluded: SlidesMania, PresentationGO,
Slidesgo and scraping SlideShare. Their terms don't depend on commercial use.

| Source | Licence (checked) | Plan |
|---|---|---|
| Zenodo10K NC decks (~95) | CC BY-NC* | Add. Non-commercial use only |
| Zenodo10K ND decks (~45) | CC BY-ND* / NC-ND | Add. ND only forbids sharing adapted copies, and the degraded copies are never shared |
| [PPTArena](https://huggingface.co/datasets/mofengenden/PPTArena) | MIT (dataset card) | Add: 100 real decks (academia, business, design), 587 MB, real .pptx |
| [Slides-Align1.5k](https://huggingface.co/datasets/Yqy6/Slides-Align) | Code MIT; data licence still to confirm on the HF card | Use as the second human check (~1,500 human rankings of modern AI-made decks), not for training |
| [InfoVis/Data](https://huggingface.co/datasets/InfoVis/Data) | Annotations CC BY-NC 4.0; images "non-commercial academic research" | Add a sample of its slide images (the full set is ~1.55 TB, too big). Download only a few image shards |
| SlideVQA | Repo LICENSE not checked; the decks are downloaded from SlideShare | Skip: it means scraping SlideShare |

**Retention:** All downloaded decks, rendered images and pairs are deleted from Colab, Drive and this
machine once v2 is trained and tested. Only the model file and the training notes are kept.
**Hand-picked templates:** The owner may download a few templates by hand, through each site's normal download
page, into a `manual/` folder. These are used for training only, never committed, and deleted with the rest.
Nothing is bulk-downloaded or scraped from sites whose terms forbid it.
