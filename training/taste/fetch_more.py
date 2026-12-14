"""Download the other v2 sources (see DATA.md).

    python -m training.taste.fetch_more pptarena OUT_DIR
        100 real-world decks from PPTArena (mofengenden/PPTArena, MIT): academia, business, design.
        Only the Original/ decks; the edited GroundTruth/ copies would be near-duplicates.

    python -m training.taste.fetch_more slides-align OUT_DIR [--products Gamma NotebookLM ...]
        Slides-Align (Yqy6/Slides-Align, MIT, research use): AI-made decks ranked 1-9 by people.
        Fetches only Slides-Align.json and the per-slide PNGs (not the 58 GB of .pptx and detections).
        Used only to TEST the judge (eval.py slides-align), never to train it.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path


def pptarena(out: Path) -> int:
    from huggingface_hub import snapshot_download

    root = Path(snapshot_download("mofengenden/PPTArena", repo_type="dataset", allow_patterns=["Original/*.pptx"]))
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    for p in sorted((root / "Original").glob("*.pptx")):
        shutil.copyfile(p, out / f"pptarena_{p.name}")
        n += 1
    print(f"{n} PPTArena decks -> {out}")
    return 0 if n else 1


def slides_align(out: Path, products: list[str] | None) -> int:
    import os
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")  # per-file bars flood (and freeze) the Colab tab
    from huggingface_hub import snapshot_download

    # eval.py scores at most the first 12 slides of a deck, so fetch only those (19k files, not 29k)
    first12 = ["slide_000[1-9].*", "slide_001[0-2].*"]
    pats = ["Slides-Align.json"] + [f"{p}/*/*/slide_images/{n}" for p in (products or ["*"]) for n in first12]
    root = snapshot_download("Yqy6/Slides-Align", repo_type="dataset", allow_patterns=pats, local_dir=out,
                             max_workers=32)
    print(f"Slides-Align -> {root}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("pptarena")
    a.add_argument("out", type=Path)
    b = sub.add_parser("slides-align")
    b.add_argument("out", type=Path)
    b.add_argument("--products", nargs="+")
    args = ap.parse_args(argv)
    return pptarena(args.out) if args.cmd == "pptarena" else slides_align(args.out, args.products)


if __name__ == "__main__":
    sys.exit(main())
