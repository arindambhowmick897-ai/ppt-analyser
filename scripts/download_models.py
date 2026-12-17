"""Download the open-weight models used at runtime into ./models.

Run once locally (`uv run python scripts/download_models.py`) and during the
Docker build, so the container never fetches models on a cold start.

    --skip-llm   only fetch the embedder (fast CI / tests)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

EMBEDDER_REPO = "sentence-transformers/all-MiniLM-L6-v2"
# Coach LLM. Preferred: the fine-tuned coach (training/coach/), fetched from COACH_REPO when it is set
# (a Hugging Face repo holding COACH_FILE). Otherwise the base Qwen2.5-1.5B-Instruct Q4_K_M GGUF
# (Apache-2.0); the app uses the tuned file when present and the base one otherwise.
COACH_REPO = os.environ.get("COACH_REPO", "")
COACH_FILE = os.environ.get("COACH_FILE", "coach-qwen2.5-1.5b-q4_k_m.gguf")
LLM_REPO = os.environ.get("LLM_REPO", "Qwen/Qwen2.5-1.5B-Instruct-GGUF")
LLM_FILE = os.environ.get("LLM_FILE", "qwen2.5-1.5b-instruct-q4_k_m.gguf")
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


def _fetch(repo: str, filename: str) -> Path:
    from huggingface_hub import hf_hub_download

    target = MODELS_DIR / filename
    if target.exists() and target.stat().st_size > 100_000_000:
        print(f"LLM already present at {target}")
        return target
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    path = hf_hub_download(repo_id=repo, filename=filename, local_dir=str(MODELS_DIR))
    print(f"Saved LLM to {path}")
    return Path(path)


def download_llm() -> Path:
    tuned = MODELS_DIR / COACH_FILE
    if tuned.exists() and tuned.stat().st_size > 100_000_000:
        print(f"Fine-tuned coach already present at {tuned}")
        return tuned
    if COACH_REPO:
        return _fetch(COACH_REPO, COACH_FILE)
    print(f"No fine-tuned coach ({COACH_FILE}) and COACH_REPO unset: using the base model.")
    return _fetch(LLM_REPO, LLM_FILE)


if __name__ == "__main__":
    download_embedder()
    if "--skip-llm" not in sys.argv:
        download_llm()
