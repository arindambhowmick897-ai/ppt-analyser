"""Download a sample of Zenodo10K (Forceless/Zenodo10K) decks whose licence allows reuse for training.

    python -m training.taste.fetch_zenodo OUT_DIR --n 500 [--licences open|all] [--max-mb 40] [--seed 0]

--licences open (default) fetches only the licences in ALLOWED. --licences all also takes the
non-commercial and no-derivatives decks (training-only use on a non-commercial site, see DATA.md);
only "other-closed" is never fetched. Each deck's licence, title, DOI and source URL go to
OUT_DIR/attribution.csv so credit can be given.
"""

from __future__ import annotations

import argparse
import csv
import random
import shutil
import sys
from pathlib import Path

REPO = "Forceless/Zenodo10K"
# Permissive: allow derivatives and commercial use (attribution kept in attribution.csv).
ALLOWED = {
    "cc-by-4.0", "cc-by", "cc-by-3.0", "cc-by-3.0-us", "cc-by-3.0-at", "cc-by-2.0",
    "cc-by-sa-4.0", "cc-by-sa-3.0", "cc-by-sa-2.0", "cc-by-sa",
    "cc-zero", "cc-pddc", "other-pd", "mit-license", "apache2.0", "bsd-3-clause", "etalab-2.0", "ogl-uk-3.0",
}


NEVER = {"other-closed"}


def repo_path(row: dict) -> str:
    """Path of a deck inside the dataset repo (rule from the dataset card)."""
    base = f"{row['checksum'][4:]}-{row['filename']}"
    if len(base.encode("utf-8")) > 250:
        base = base[:240] + ".pptx"
    return f"pptx/{row['license']}/{row['created'][:4]}/{base}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--max-mb", type=float, default=40.0, help="skip very large decks")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--licences", choices=["open", "all"], default="open")
    args = ap.parse_args(argv)

    import pyarrow.parquet as pq
    from huggingface_hub import hf_hub_download

    meta = hf_hub_download(REPO, "data/pptx-00000-of-00001.parquet", repo_type="dataset")
    rows = [r for r in pq.read_table(meta).to_pylist()
            if (r["license"] in ALLOWED if args.licences == "open" else r["license"] not in NEVER) and r["filename"].lower().endswith(".pptx") and r["size"] <= args.max_mb * 1e6]
    random.Random(args.seed).shuffle(rows)
    args.out.mkdir(parents=True, exist_ok=True)
    got = []
    for r in rows:
        if len(got) >= args.n:
            break
        try:
            src = hf_hub_download(REPO, repo_path(r), repo_type="dataset")
        except Exception as exc:
            print("skip", r["filename"], exc)
            continue
        name = f"{r['checksum'][4:16]}.pptx"  # safe local name; the original is in attribution.csv
        shutil.copyfile(src, args.out / name)
        got.append({"file": name, "license": r["license"], "title": r["title"], "original_filename": r["filename"],
                    "doi": r["doi"], "url": r["url"]})
        print(f"[{len(got)}/{args.n}] {r['license']}: {r['filename']}")
    with open(args.out / "attribution.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["file", "license", "title", "original_filename", "doi", "url"])
        w.writeheader()
        w.writerows(got)
    return 0 if got else 1


if __name__ == "__main__":
    sys.exit(main())
