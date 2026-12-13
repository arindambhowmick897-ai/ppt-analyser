"""Train the taste heads on frozen encoder embeddings (CLI twin of train_head.ipynb).

    # CPU smoke run (random tiny encoder, no download, seconds):
    uv run python -m training.taste.train PAIRS_DIR OUT_DIR --encoder tiny --epochs 5
    # Real run (do this on a Colab GPU):
    python -m training.taste.train PAIRS_DIR OUT_DIR --encoder clip --epochs 40 --device cuda

PAIRS_DIR is degrade.py's output (pairs.csv + img/). Optional --teacher JSON maps image path to
extra flaw labels: {"img/<deck>/orig/s003.png": ["clutter"], ...}.
Writes OUT_DIR/heads.pt, OUT_DIR/train_report.json and OUT_DIR/train_decks.txt.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from training.taste import taste_lib as tl


def run(pairs_dir: Path, out: Path, encoder: str = "tiny", epochs: int = 30, device: str = "cpu",
        teacher: Path | None = None, batch: int = 64, lr: float = 1e-3) -> dict:
    pairs = tl.read_pairs(pairs_dir / "pairs.csv")
    if not pairs:
        raise SystemExit("no pairs")
    enc = tl.Encoder(encoder)
    paths = [p["original"] for p in pairs] + [p["degraded"] for p in pairs]
    emb = tl.embed_images(enc, pairs_dir, paths, batch=batch, device=device)
    out.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out / f"emb_{encoder}.npz", paths=np.array(list(emb)), emb=np.stack(list(emb.values())))
    train, val = tl.split_by_deck(pairs)
    extra = json.loads(teacher.read_text()) if teacher else None
    res = tl.train_heads(train, val, emb, epochs=epochs, lr=lr, extra_flaws=extra, device=device)
    tl.save_heads(res, encoder, out / "heads.pt")
    report = {"encoder": encoder, "train_pairs": len(train), "val_pairs": len(val), "val": res.val,
              "calib_center": res.calib_center, "calib_scale": res.calib_scale, "final": res.history[-1]}
    (out / "train_report.json").write_text(json.dumps(report, indent=2))
    # Decks the heads were trained on: keep them out of the human-judged kit (eval.py --exclude-decks).
    (out / "train_decks.txt").write_text("\n".join(sorted({p["deck_id"] for p in train})) + "\n")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pairs_dir", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--encoder", choices=list(tl.ENCODERS), default="tiny")
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--teacher", type=Path, help="JSON {image path: [flaw, ...]} from the teacher model")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    report = run(args.pairs_dir, args.out, args.encoder, args.epochs, args.device, args.teacher, lr=args.lr)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
