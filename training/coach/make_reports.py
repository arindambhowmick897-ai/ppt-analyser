"""Run the real analyzer on many decks and save each audit report (the coach's input) as JSON.

    python -m training.coach.make_reports DECKS_DIR OUT_DIR [--workers 8] [--mirror DIR] [--visual]

Every deck gets one random purpose profile and time limit, so the coach sees all audiences. Thumbnails are
dropped (the coach never sees them). Resumable: a deck whose OUT_DIR/<id>.json exists is skipped, and with
--mirror each finished report is also copied there (e.g. Google Drive), so a Colab disconnect loses nothing.
Decks are read from disk on the training machine only; nothing here is part of the app.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

# Mostly academic decks (Zenodo), so academic purposes are likelier; a mismatched purpose is realistic too.
PROFILE_KEYS = ["research"] * 4 + ["college"] * 4 + ["viva"] * 2 + ["meeting", "client", "hackathon", "investor"]
TIME_LIMITS = [None, None, 3, 5, 7, 10, 15, 20]


def deck_id(path: Path) -> str:
    """Folder + file name, so the same file name from two sources never collides."""
    return f"{path.parent.name}_{path.stem}"[:120]


def report_for(path: Path, visual: bool) -> dict:
    from app.analyzer import analyze_pptx
    from app.profiles import get_profile

    rng = random.Random(int(hashlib.md5(deck_id(path).encode()).hexdigest()[:8], 16))
    key, limit = rng.choice(PROFILE_KEYS), rng.choice(TIME_LIMITS)
    rep = analyze_pptx(path.read_bytes(), get_profile(key), time_limit_min=limit, visual=visual)
    for s in rep.get("slides") or []:
        s["thumbnail"] = None
    rep["source_deck"] = deck_id(path)
    return rep


def _work(path: str, out: str, visual: bool) -> tuple[str, str | None]:
    p = Path(path)
    t0 = time.time()
    try:
        rep = report_for(p, visual)
    except Exception as exc:  # broken or exotic decks are skipped, not fatal
        return deck_id(p), f"{type(exc).__name__}: {exc}"[:200]
    rep.setdefault("meta", {})["make_reports_s"] = round(time.time() - t0, 1)
    (Path(out) / f"{deck_id(p)}.json").write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
    return deck_id(p), None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("decks", type=Path, help="folder searched recursively for .pptx")
    ap.add_argument("out", type=Path)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--mirror", type=Path)
    ap.add_argument("--visual", action="store_true", help="also render with LibreOffice (contrast, clutter, ...)")
    ap.add_argument("--limit", type=int, default=0, help="at most this many decks (0 = all)")
    args = ap.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    if args.mirror:
        args.mirror.mkdir(parents=True, exist_ok=True)
    decks = sorted(args.decks.rglob("*.pptx"))
    if args.limit:
        decks = decks[: args.limit]
    todo = []
    for p in decks:
        did = deck_id(p)
        if (args.out / f"{did}.json").exists():
            continue
        if args.mirror and (args.mirror / f"{did}.json").exists():
            shutil.copyfile(args.mirror / f"{did}.json", args.out / f"{did}.json")
            continue
        todo.append(p)
    print(f"{len(decks)} decks, {len(decks) - len(todo)} already done, {len(todo)} to analyze")

    ok = failed = 0
    with ProcessPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = [pool.submit(_work, str(p), str(args.out), args.visual) for p in todo]
        for i, fut in enumerate(as_completed(futs), 1):
            did, err = fut.result()
            if err:
                failed += 1
                print(f"[{i}/{len(todo)}] skip {did}: {err}")
                continue
            ok += 1
            if args.mirror:
                shutil.copyfile(args.out / f"{did}.json", args.mirror / f"{did}.json")
            if i % 25 == 0 or i == len(todo):
                print(f"[{i}/{len(todo)}] {ok} ok, {failed} skipped", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
