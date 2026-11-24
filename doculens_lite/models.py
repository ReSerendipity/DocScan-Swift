from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

MANIFEST_PATH = Path(__file__).with_name("models.json")


@lru_cache(maxsize=1)
def load_manifest() -> dict[str, Any]:
    with MANIFEST_PATH.open("r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported model manifest schema")
    ids = [model["id"] for model in manifest["models"]]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate model id in manifest")
    if manifest.get("default_model") not in ids:
        raise ValueError("Default model is not present in manifest")
    return manifest


def get_model(model_id: str) -> dict[str, Any]:
    for model in load_manifest()["models"]:
        if model["id"] == model_id:
            return model
    raise KeyError(model_id)
