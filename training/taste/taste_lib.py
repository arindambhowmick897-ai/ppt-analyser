"""Taste-judge model: frozen open image encoder + small MLP heads. Shared by the Colab notebook,
the CPU smoke run (train.py) and the ONNX export.

Encoders (all permissively licensed, loaded with Hugging Face transformers):
    clip    openai/clip-vit-base-patch32          MIT          512-d image embedding
    siglip  google/siglip-base-patch16-224        Apache-2.0   768-d pooled embedding
    tiny    random 2-layer ViT, no download       -            for smoke tests only

Heads, trained on frozen embeddings:
    score head  MLP -> 1 value; pairwise (Bradley-Terry / RankNet) loss: s(better) > s(worse)
    flaw head   MLP -> K logits; multi-label BCE (originals: no flaws; degraded: its type)
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from torch import nn

from app.taste import DEFAULT_MEAN, DEFAULT_STD, IMAGE_SIZE, preprocess
from training.taste.degrade import DEGRADATIONS

FLAWS = list(DEGRADATIONS)

ENCODERS = {
    "clip": {"hf": "openai/clip-vit-base-patch32", "mean": DEFAULT_MEAN, "std": DEFAULT_STD, "license": "MIT"},
    "siglip": {"hf": "google/siglip-base-patch16-224", "mean": (0.5, 0.5, 0.5), "std": (0.5, 0.5, 0.5), "license": "Apache-2.0"},
    "tiny": {"hf": None, "mean": DEFAULT_MEAN, "std": DEFAULT_STD, "license": "n/a (random)"},
}


class Encoder(nn.Module):
    """pixel_values [N,3,224,224] -> L2-normalised embedding [N,D]."""

    def __init__(self, name: str = "clip"):
        super().__init__()
        self.name = name
        if name == "clip":
            from transformers import CLIPVisionModelWithProjection

            self.model = CLIPVisionModelWithProjection.from_pretrained(ENCODERS[name]["hf"])
            self.dim = self.model.config.projection_dim
        elif name == "siglip":
            from transformers import SiglipVisionModel

            self.model = SiglipVisionModel.from_pretrained(ENCODERS[name]["hf"])
            self.dim = self.model.config.hidden_size
        elif name == "tiny":
            from transformers import CLIPVisionConfig, CLIPVisionModelWithProjection

            torch.manual_seed(0)
            cfg = CLIPVisionConfig(hidden_size=64, intermediate_size=128, num_hidden_layers=2, num_attention_heads=2,
                                   image_size=IMAGE_SIZE, patch_size=32, projection_dim=64)
            self.model = CLIPVisionModelWithProjection(cfg)
            self.dim = cfg.projection_dim
        else:
            raise ValueError(f"unknown encoder {name!r}; choose from {list(ENCODERS)}")
        self.model.eval()
        for p in self.model.parameters():
            p.requires_grad_(False)

    def forward(self, pixel_values: torch.Tensor) -> torch.Tensor:
        out = self.model(pixel_values=pixel_values)
        emb = out.image_embeds if hasattr(out, "image_embeds") else out.pooler_output
        return emb / emb.norm(dim=-1, keepdim=True).clamp_min(1e-6)


class Heads(nn.Module):
    def __init__(self, dim: int, n_flaws: int = len(FLAWS), hidden: int = 256, dropout: float = 0.1):
        super().__init__()
        self.score = nn.Sequential(nn.Linear(dim, hidden), nn.GELU(), nn.Dropout(dropout), nn.Linear(hidden, 1))
        self.flaws = nn.Sequential(nn.Linear(dim, hidden), nn.GELU(), nn.Dropout(dropout), nn.Linear(hidden, n_flaws))

    def forward(self, emb: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        return self.score(emb).squeeze(-1), self.flaws(emb)


class TasteNet(nn.Module):
    """What gets exported: pixels -> (score [N], flaw_probs [N,K])."""

    def __init__(self, encoder: Encoder, heads: Heads):
        super().__init__()
        self.encoder, self.heads = encoder, heads

    def forward(self, pixel_values: torch.Tensor):
        score, logits = self.heads(self.encoder(pixel_values))
        return score, torch.sigmoid(logits)


# --------------------------------------------------------------------------- data


def read_pairs(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@torch.no_grad()
def embed_images(encoder: Encoder, root: Path, rel_paths: list[str], batch: int = 64, device: str = "cpu",
                 log_every: int = 50) -> dict[str, np.ndarray]:
    """Embed each distinct image once (originals appear in many pairs)."""
    cfg = ENCODERS[encoder.name]
    encoder.to(device)
    uniq = sorted(set(rel_paths))
    out: dict[str, np.ndarray] = {}
    for i in range(0, len(uniq), batch):
        chunk = uniq[i:i + batch]
        x = np.stack([preprocess(Image.open(root / p), IMAGE_SIZE, cfg["mean"], cfg["std"]) for p in chunk])
        emb = encoder(torch.from_numpy(x).to(device)).float().cpu().numpy()
        out.update(zip(chunk, emb))
        if log_every and (i // batch) % log_every == 0:
            print(f"embedded {min(i + batch, len(uniq))}/{len(uniq)}")
    return out


def split_by_deck(pairs: list[dict], val_frac: float = 0.15, seed: int = 0) -> tuple[list[dict], list[dict]]:
    """Hold out whole decks, so validation never sees a slide whose twin was trained on.

    A re-themed deck and its source share a `group` (degrade.py), and are held out together."""
    def key(p: dict) -> str:
        return p.get("group") or p["deck_id"]

    groups = sorted({key(p) for p in pairs})
    rng = np.random.default_rng(seed)
    rng.shuffle(groups)
    n_val = max(1, int(round(len(groups) * val_frac))) if len(groups) > 1 else 0
    val = set(groups[:n_val])
    return [p for p in pairs if key(p) not in val], [p for p in pairs if key(p) in val]


def flaw_targets(pairs: list[dict], extra: dict[str, list[str]] | None = None) -> dict[str, np.ndarray]:
    """Multi-label flaw target per image: originals none, degraded their type, plus optional
    teacher labels {image path: [flaw, ...]} (e.g. from Qwen2.5-VL-7B on Colab)."""
    t: dict[str, np.ndarray] = {}
    for p in pairs:
        t.setdefault(p["original"], np.zeros(len(FLAWS), np.float32))
        v = t.setdefault(p["degraded"], np.zeros(len(FLAWS), np.float32))
        if p["degradation"] in FLAWS:
            v[FLAWS.index(p["degradation"])] = 1.0
    for path, flaws in (extra or {}).items():
        v = t.setdefault(path, np.zeros(len(FLAWS), np.float32))
        for f in flaws:
            if f in FLAWS:
                v[FLAWS.index(f)] = 1.0
    return t


# --------------------------------------------------------------------------- training


@dataclass
class TrainResult:
    heads: Heads
    history: list[dict]
    calib_center: float
    calib_scale: float
    val: dict


def _tensors(pairs, emb, better_key="original", worse_key="degraded"):
    a = torch.from_numpy(np.stack([emb[p[better_key]] for p in pairs]))
    b = torch.from_numpy(np.stack([emb[p[worse_key]] for p in pairs]))
    return a, b


def evaluate(heads: Heads, pairs: list[dict], emb: dict[str, np.ndarray]) -> dict:
    """Pairwise accuracy overall and per degradation type, plus flaw-head accuracy on degraded images."""
    if not pairs:
        return {}
    heads.eval()
    with torch.no_grad():
        a, b = _tensors(pairs, emb)
        sa, _ = heads(a)
        sb, lb = heads(b)
    correct = (sa > sb).numpy()
    pred_flaw = lb.argmax(-1).numpy()
    res = {"pairs": len(pairs), "pair_acc": float(correct.mean()), "per_type": {}}
    for kind in sorted({p["degradation"] for p in pairs}):
        idx = [i for i, p in enumerate(pairs) if p["degradation"] == kind]
        res["per_type"][kind] = {
            "n": len(idx),
            "pair_acc": float(correct[idx].mean()),
            "flaw_acc": float(np.mean([FLAWS[pred_flaw[i]] == kind for i in idx])) if kind in FLAWS else None,
        }
    sources = sorted({p.get("source") or "" for p in pairs})
    if sources != [""]:  # v2: e.g. zenodo / pptarena / reskin (modern themes, where v1 failed)
        res["per_source"] = {}
        for src in sources:
            idx = [i for i, p in enumerate(pairs) if (p.get("source") or "") == src]
            res["per_source"][src or "-"] = {"n": len(idx), "pair_acc": float(correct[idx].mean())}
    return res


def train_heads(train_pairs: list[dict], val_pairs: list[dict], emb: dict[str, np.ndarray], epochs: int = 30,
                lr: float = 1e-3, batch: int = 256, flaw_weight: float = 0.5, extra_flaws=None, seed: int = 0,
                device: str = "cpu", verbose: bool = True) -> TrainResult:
    torch.manual_seed(seed)
    dim = len(next(iter(emb.values())))
    heads = Heads(dim).to(device)
    opt = torch.optim.AdamW(heads.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, max(1, epochs))
    targets = flaw_targets(train_pairs, extra_flaws)
    a, b = _tensors(train_pairs, emb)
    ta = torch.from_numpy(np.stack([targets[p["original"]] for p in train_pairs]))
    tb = torch.from_numpy(np.stack([targets[p["degraded"]] for p in train_pairs]))
    bce = nn.BCEWithLogitsLoss()
    history = []
    for ep in range(epochs):
        heads.train()
        perm = torch.randperm(len(a))
        tot = 0.0
        for i in range(0, len(a), batch):
            idx = perm[i:i + batch]
            xa, xb = a[idx].to(device), b[idx].to(device)
            sa, la = heads(xa)
            sb, lb = heads(xb)
            rank = nn.functional.softplus(-(sa - sb)).mean()  # = -log sigmoid(s_better - s_worse)
            flaw = bce(torch.cat([la, lb]), torch.cat([ta[idx], tb[idx]]).to(device))
            loss = rank + flaw_weight * flaw
            opt.zero_grad()
            loss.backward()
            opt.step()
            tot += float(loss) * len(idx)
        sched.step()
        heads.cpu()
        row = {"epoch": ep + 1, "loss": tot / len(a), "val_pair_acc": evaluate(heads, val_pairs, emb).get("pair_acc")}
        heads.to(device)
        history.append(row)
        if verbose:
            print(row)
    heads.cpu().eval()
    center, scale = calibrate(heads, train_pairs + val_pairs, emb)
    return TrainResult(heads, history, center, scale, evaluate(heads, val_pairs, emb))


def calibrate(heads: Heads, pairs: list[dict], emb: dict[str, np.ndarray]) -> tuple[float, float]:
    """Sigmoid calibration for the 0-100 polish value: centre halfway between the median original and
    median degraded score, scale so a typical original lands around 80."""
    with torch.no_grad():
        a, b = _tensors(pairs, emb)
        sa = heads(a)[0].numpy()
        sb = heads(b)[0].numpy()
    hi, lo = float(np.median(sa)), float(np.median(sb))
    center = (hi + lo) / 2
    gap = max(hi - center, 1e-3)
    scale = gap / np.log(4.0)  # sigmoid(log 4) = 0.8
    return center, float(scale)


def save_heads(res: TrainResult, encoder: str, path: Path) -> None:
    torch.save({"encoder": encoder, "state_dict": res.heads.state_dict(), "dim": res.heads.score[0].in_features,
                "flaws": FLAWS, "calib_center": res.calib_center, "calib_scale": res.calib_scale,
                "val": res.val, "history": res.history}, path)


def load_heads(path: Path) -> tuple[Heads, dict]:
    ck = torch.load(path, map_location="cpu", weights_only=False)
    heads = Heads(ck["dim"], len(ck["flaws"]))
    heads.load_state_dict(ck["state_dict"])
    heads.eval()
    return heads, ck


def metadata(ck: dict) -> dict:
    cfg = ENCODERS[ck["encoder"]]
    return {"encoder": ck["encoder"], "encoder_hf": cfg["hf"], "encoder_license": cfg["license"],
            "image_size": IMAGE_SIZE, "mean": list(cfg["mean"]), "std": list(cfg["std"]), "flaws": ck["flaws"],
            "calib_center": ck["calib_center"], "calib_scale": ck["calib_scale"],
            "val_pair_acc": (ck.get("val") or {}).get("pair_acc")}


def dumps_meta(ck: dict) -> str:
    return json.dumps(metadata(ck))
