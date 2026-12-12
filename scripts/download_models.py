"""Download the open-weight models used at runtime into ./models.

Run once locally (`uv run python scripts/download_models.py`) and during the
Docker build, so the container never fetches models on a cold start.
"""

from __future__ import annotations

import os
from pathlib import Path

EMBEDDER_REPO = "sentence-transformers/all-MiniLM-L6-v2"
MODELS_DIR = Path(os.environ.get("MODELS_DIR", Path(__file__).resolve().parent.parent / "models"))


def download_embedder() -> Path:
    from sentence_transformers import SentenceTransformer

    target = MODELS_DIR / "all-MiniLM-L6-v2"
    if (target / "config.json").exists():
        print(f"Embedder already present at {target}")
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    model = SentenceTransformer(EMBEDDER_REPO, device="cpu")
    model.save(str(target))
    print(f"Saved embedder to {target}")
    return target


if __name__ == "__main__":
    download_embedder()
