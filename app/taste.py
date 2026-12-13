"""Optional learned "Visual polish" score (the taste judge).

A small ONNX model (frozen open image encoder + MLP head, int8) scores how polished each rendered
slide looks. It sits beside the rule checks and never replaces them. If the model file is absent
(env TASTE_MODEL_PATH, default models/taste/taste_int8.onnx), everything here is a no-op and no
existing score changes.

The model is trained offline (training/taste/); preprocessing lives here so that training and
serving resize and normalise slides in exactly the same way.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

DEFAULT_MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "taste" / "taste_int8.onnx"
IMAGE_SIZE = 224
# Defaults (CLIP); the exported model's metadata overrides them.
DEFAULT_MEAN = (0.48145466, 0.4578275, 0.40821073)
DEFAULT_STD = (0.26862954, 0.26130258, 0.27577711)


def model_path() -> Path:
    return Path(os.environ.get("TASTE_MODEL_PATH") or DEFAULT_MODEL_PATH)


def preprocess(img: Image.Image, size: int = IMAGE_SIZE, mean=DEFAULT_MEAN, std=DEFAULT_STD) -> np.ndarray:
    """Whole slide, squashed to size x size (no crop: the edges matter for layout), CHW float32."""
    arr = np.asarray(img.convert("RGB").resize((size, size), Image.BICUBIC), dtype=np.float32) / 255.0
    arr = (arr - np.asarray(mean, dtype=np.float32)) / np.asarray(std, dtype=np.float32)
    return arr.transpose(2, 0, 1)


class TasteModel:
    """Loads the ONNX taste model lazily; `available` is False when the file is missing or broken."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else model_path()
        self._session = None
        self._meta: dict = {}
        self._lock = threading.Lock()
        self._failed = False

    @property
    def available(self) -> bool:
        return self._load() is not None

    def _load(self):
        if self._session is not None or self._failed:
            return self._session
        with self._lock:
            if self._session is not None or self._failed:
                return self._session
            if not self.path.is_file():
                self._failed = True
                return None
            try:
                import onnxruntime as ort

                opts = ort.SessionOptions()
                opts.intra_op_num_threads = int(os.environ.get("TASTE_THREADS", "2"))
                sess = ort.InferenceSession(str(self.path), opts, providers=["CPUExecutionProvider"])
                raw = sess.get_modelmeta().custom_metadata_map or {}
                self._meta = json.loads(raw.get("taste", "{}"))
                self._session = sess
                log.info("Taste model loaded from %s", self.path)
            except Exception as exc:  # a broken model must never break the audit
                log.warning("Taste model could not be loaded (%s); visual polish disabled.", exc)
                self._failed = True
        return self._session

    @property
    def meta(self) -> dict:
        self._load()
        return self._meta

    @property
    def flaw_names(self) -> list[str]:
        return list(self.meta.get("flaws", []))

    def raw_scores(self, images: list[Image.Image]) -> tuple[np.ndarray, np.ndarray]:
        """(ranking scores [N], flaw probabilities [N, K]) for a batch of slide images."""
        sess = self._load()
        if sess is None:
            raise RuntimeError("Taste model not available")
        m = self._meta
        size = int(m.get("image_size", IMAGE_SIZE))
        mean, std = m.get("mean", DEFAULT_MEAN), m.get("std", DEFAULT_STD)
        batch = np.stack([preprocess(im, size, mean, std) for im in images]).astype(np.float32)
        score, flaws = sess.run(["score", "flaw_probs"], {"pixel_values": batch})
        return score.reshape(-1), flaws

    def polish(self, images: list[Image.Image]) -> list[int]:
        """0-100 'Visual polish' per slide: the ranking score through a sigmoid calibrated at export
        (centre = midpoint between typical good and degraded slides)."""
        if not images:
            return []
        score, _ = self.raw_scores(images)
        center = float(self._meta.get("calib_center", 0.0))
        scale = float(self._meta.get("calib_scale", 1.0)) or 1.0
        pct = 100.0 / (1.0 + np.exp(-(score - center) / scale))
        return [int(round(v)) for v in np.clip(pct, 0, 100)]


_MODEL: TasteModel | None = None


def get_model() -> TasteModel:
    """Process-wide model, re-created if TASTE_MODEL_PATH changes (tests switch it)."""
    global _MODEL
    if _MODEL is None or _MODEL.path != model_path():
        _MODEL = TasteModel()
    return _MODEL


def score_slides(images: dict[int, Image.Image], batch: int = 8) -> dict[int, int] | None:
    """Visual polish per slide index, or None when no model is installed or scoring fails."""
    model = get_model()
    if not images or not model.available:
        return None
    try:
        keys = sorted(images)
        out: dict[int, int] = {}
        for i in range(0, len(keys), batch):
            chunk = keys[i:i + batch]
            out.update(zip(chunk, model.polish([images[k] for k in chunk])))
        return out
    except Exception as exc:
        log.warning("Taste scoring failed (%s); visual polish skipped.", exc)
        return None
