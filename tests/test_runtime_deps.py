"""Every third-party module imported by app/ must be a runtime dependency, not only a dev one.

The Docker image installs `uv sync --no-dev`, so an import that is satisfied only by the dev group
(httpx once was) passes the tests but crashes the deployed container at startup.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Import name -> distribution name, where they differ.
DIST_FOR_MODULE = {
    "PIL": "pillow",
    "pptx": "python-pptx",
    "llama_cpp": "llama-cpp-python",
    "sentence_transformers": "sentence-transformers",
    "huggingface_hub": "huggingface-hub",
    "multipart": "python-multipart",
}
# Installed by a declared dependency (starlette comes with fastapi).
TRANSITIVE = {"starlette"}


def _imported_top_level_modules() -> set[str]:
    names: set[str] = set()
    for path in (ROOT / "app").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
    return names


def _runtime_dists() -> set[str]:
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    return {re.split(r"[\[<>=!~ ;]", d, maxsplit=1)[0].strip().lower() for d in deps}


def test_app_imports_are_runtime_dependencies():
    third_party = {
        m for m in _imported_top_level_modules()
        if m not in sys.stdlib_module_names and m not in {"app", "__future__"} and m not in TRANSITIVE
    }
    runtime = _runtime_dists()
    missing = sorted(m for m in third_party if DIST_FOR_MODULE.get(m, m).lower().replace("_", "-") not in runtime)
    assert not missing, f"imported by app/ but not in [project] dependencies: {missing}"
