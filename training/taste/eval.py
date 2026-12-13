"""Held-out human check for the taste judge: does the model agree with people?

1. Build a judging kit (~300 pairs) from held-out decks that were NOT used for training:

    uv run python -m training.taste.eval make-kit PAIRS_DIR KIT_DIR --n 300 [--natural 0.3] [--exclude-decks RUN_DIR/train_decks.txt]

   Mixes synthetic pairs (original vs degraded, each type equally) with "natural" pairs (two different
   real slides, no known answer). Each pair's A/B order is random, and the degradation type is hidden
   from judges. KIT_DIR gets img/, pairs.csv (pairs_template.csv format, choice left blank),
   answers.csv (the hidden key) and judge.html: open it in a browser, press A / B / S(ame), and
   it downloads <name>_judgements.csv. Zip KIT_DIR and send it to friends.

2. Score the model against the collected judgements (any number of CSVs, any number of judges):

    uv run python -m training.taste.eval score KIT_DIR judgements/*.csv --model models/taste/taste_int8.onnx

   Reports: model agreement with the human majority (overall, per degradation type, natural pairs),
   how often humans agree with the synthetic label (are degradations really worse?), inter-judge
   agreement, and flaw-head accuracy per degradation type.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import random
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

FIELDS = ["pair_id", "image_a", "image_b", "degradation", "judge", "choice", "notes"]


def _read(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _write(path: Path, rows: list[dict], fields: list[str]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


# --------------------------------------------------------------------------- kit


def make_kit(pairs_dir: Path, kit: Path, n: int = 300, natural: float = 0.3, exclude_decks: set[str] | None = None,
             seed: int = 0) -> list[dict]:
    rng = random.Random(seed)
    pairs = [p for p in _read(pairs_dir / "pairs.csv") if p["deck_id"] not in (exclude_decks or set())]
    if not pairs:
        raise SystemExit("no pairs left after excluding training decks")
    n_nat = int(round(n * natural))
    by_type: dict[str, list[dict]] = defaultdict(list)
    for p in pairs:
        by_type[p["degradation"]].append(p)
    for v in by_type.values():
        rng.shuffle(v)
    chosen: list[tuple[str, str, str]] = []  # (better/known-or-first, other, type)
    while len(chosen) < n - n_nat and any(by_type.values()):
        for kind in sorted(by_type):
            if by_type[kind] and len(chosen) < n - n_nat:
                p = by_type[kind].pop()
                chosen.append((p["original"], p["degraded"], kind))
    originals = sorted({p["original"] for p in pairs})
    for _ in range(n_nat if len(originals) >= 2 else 0):
        a, b = rng.sample(originals, 2)
        chosen.append((a, b, "natural"))
    rng.shuffle(chosen)

    (kit / "img").mkdir(parents=True, exist_ok=True)
    rows, key = [], []
    for i, (x, y, kind) in enumerate(chosen, 1):
        pid = f"h{i:04d}"
        flip = rng.random() < 0.5
        a, b = (y, x) if flip else (x, y)
        ia, ib = f"img/{pid}_a.png", f"img/{pid}_b.png"
        shutil.copyfile(pairs_dir / a, kit / ia)
        shutil.copyfile(pairs_dir / b, kit / ib)
        rows.append({"pair_id": pid, "image_a": ia, "image_b": ib, "degradation": "", "judge": "", "choice": "", "notes": ""})
        known = "" if kind == "natural" else ("B" if flip else "A")  # which side is the undamaged original
        key.append({"pair_id": pid, "degradation": kind, "synthetic_better": known, "src_a": a, "src_b": b})
    _write(kit / "pairs.csv", rows, FIELDS)
    _write(kit / "answers.csv", key, ["pair_id", "degradation", "synthetic_better", "src_a", "src_b"])
    (kit / "judge.html").write_text(_judge_html(rows), encoding="utf-8")
    return key


def _judge_html(rows: list[dict]) -> str:
    data = json.dumps([{"id": r["pair_id"], "a": r["image_a"], "b": r["image_b"]} for r in rows])
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Which slide looks better?</title>
<style>body{{font-family:system-ui,sans-serif;margin:16px;background:#f4f4f4;color:#111}}
.row{{display:flex;gap:16px}}figure{{flex:1;margin:0;background:#fff;padding:8px;border-radius:8px}}
img{{width:100%;border:1px solid #ccc}}button{{font-size:16px;padding:8px 18px;margin:8px 6px 0 0}}
#bar{{margin:8px 0}}</style></head><body>
<h1>Which slide looks more polished?</h1>
<p>Judge only how it <b>looks</b> (layout, readability, colours), not the topic. Keys: <b>A</b>, <b>B</b>, <b>S</b> = about the same, <b>Backspace</b> = undo.</p>
<p>Your name: <input id="judge" placeholder="e.g. arindam"> <span id="bar"></span></p>
<div class="row"><figure><figcaption>A</figcaption><img id="ia" alt="slide A"></figure>
<figure><figcaption>B</figcaption><img id="ib" alt="slide B"></figure></div>
<button onclick="pick('A')">A looks better</button><button onclick="pick('same')">About the same</button>
<button onclick="pick('B')">B looks better</button><button onclick="save()">Download my answers</button>
<script>
const PAIRS={data};let i=0;const ans={{}};
const judge=document.getElementById('judge');judge.value=localStorage.getItem('judge')||'';
Object.assign(ans,JSON.parse(localStorage.getItem('ans')||'{{}}'));
while(i<PAIRS.length&&ans[PAIRS[i].id])i++;
function show(){{const bar=document.getElementById('bar');
 if(i>=PAIRS.length){{bar.textContent='Done! Click "Download my answers".';return;}}
 bar.textContent=`Pair ${{i+1}} of ${{PAIRS.length}}`;
 document.getElementById('ia').src=PAIRS[i].a;document.getElementById('ib').src=PAIRS[i].b;}}
function pick(c){{if(i>=PAIRS.length)return;ans[PAIRS[i].id]=c;localStorage.setItem('ans',JSON.stringify(ans));i++;show();}}
function save(){{const name=(judge.value||'anon').replace(/[^\\w-]/g,'');localStorage.setItem('judge',name);
 const lines=['{",".join(FIELDS)}'];
 for(const p of PAIRS)if(ans[p.id])lines.push([p.id,p.a,p.b,'',name,ans[p.id],''].join(','));
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([lines.join('\\n')],{{type:'text/csv'}}));
 a.download=name+'_judgements.csv';a.click();}}
document.addEventListener('keydown',e=>{{if(e.target===judge)return;const k=e.key.toLowerCase();
 if(k==='a')pick('A');else if(k==='b')pick('B');else if(k==='s')pick('same');
 else if(e.key==='Backspace'&&i>0){{i--;delete ans[PAIRS[i].id];localStorage.setItem('ans',JSON.stringify(ans));show();}}}});
show();
</script></body></html>"""


# --------------------------------------------------------------------------- scoring


def majority(judgements: list[dict]) -> tuple[dict[str, str], float | None]:
    """Human majority per pair ('A', 'B' or 'same'/tie) and pairwise inter-judge agreement."""
    votes: dict[str, list[str]] = defaultdict(list)
    for j in judgements:
        c = (j.get("choice") or "").strip()
        c = {"a": "A", "b": "B", "s": "same"}.get(c.lower(), c)
        if c in ("A", "B", "same"):
            votes[j["pair_id"]].append(c)
    out, agree, total = {}, 0, 0
    for pid, vs in votes.items():
        top = Counter(vs).most_common()
        out[pid] = top[0][0] if len(top) == 1 or top[0][1] > top[1][1] else "same"
        for x in range(len(vs)):
            for y in range(x + 1, len(vs)):
                total += 1
                agree += vs[x] == vs[y]
    return out, (agree / total if total else None)


def score_kit(kit: Path, judgement_files: list[Path], model_path: Path | None = None) -> dict:
    from PIL import Image

    key = {r["pair_id"]: r for r in _read(kit / "answers.csv")}
    rows = [r for f in judgement_files for r in _read(f)]
    human, inter = majority(rows)
    decided = {p: c for p, c in human.items() if c in ("A", "B") and p in key}
    report: dict = {"judgements": len(rows), "judges": len({r.get("judge") for r in rows}), "pairs_judged": len(human),
                    "pairs_with_clear_majority": len(decided), "inter_judge_agreement": inter}

    # Do humans agree that the degraded slide is worse?
    syn = [(p, c) for p, c in decided.items() if key[p]["synthetic_better"]]
    report["humans_agree_with_synthetic_label"] = (sum(c == key[p]["synthetic_better"] for p, c in syn) / len(syn)) if syn else None

    if model_path:
        from app.taste import TasteModel

        model = TasteModel(model_path)
        if not model.available:
            raise SystemExit(f"cannot load model {model_path}")
        names = model.flaw_names
        per: dict[str, list[int]] = defaultdict(list)
        flaw_hits: dict[str, list[int]] = defaultdict(list)
        for pid, choice in decided.items():
            k = key[pid]
            ims = [Image.open(kit / "img" / f"{pid}_{s}.png") for s in ("a", "b")]
            score, probs = model.raw_scores(ims)
            model_choice = "A" if score[0] > score[1] else "B"
            ok = int(model_choice == choice)
            per["overall"].append(ok)
            per[k["degradation"]].append(ok)
            if k["synthetic_better"] and k["degradation"] in names:
                worse = 1 if k["synthetic_better"] == "A" else 0  # index of the degraded image
                flaw_hits[k["degradation"]].append(int(names[int(probs[worse].argmax())] == k["degradation"]))
        report["model_agreement_with_humans"] = {t: {"n": len(v), "agreement": sum(v) / len(v)} for t, v in sorted(per.items())}
        report["flaw_head_accuracy"] = {t: {"n": len(v), "accuracy": sum(v) / len(v)} for t, v in sorted(flaw_hits.items())}
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make-kit")
    mk.add_argument("pairs_dir", type=Path)
    mk.add_argument("kit", type=Path)
    mk.add_argument("--n", type=int, default=300)
    mk.add_argument("--natural", type=float, default=0.3, help="share of natural (real vs real) pairs")
    mk.add_argument("--exclude-decks", type=Path, help="text file with one training deck_id per line")
    mk.add_argument("--seed", type=int, default=0)
    sc = sub.add_parser("score")
    sc.add_argument("kit", type=Path)
    sc.add_argument("judgements", type=Path, nargs="+")
    sc.add_argument("--model", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "make-kit":
        exclude = set(args.exclude_decks.read_text().split()) if args.exclude_decks else None
        key = make_kit(args.pairs_dir, args.kit, args.n, args.natural, exclude, args.seed)
        print(f"{len(key)} pairs -> {args.kit} ({dict(Counter(k['degradation'] for k in key))}); open judge.html")
    else:
        print(json.dumps(score_kit(args.kit, args.judgements, args.model), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
