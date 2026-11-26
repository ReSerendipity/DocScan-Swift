"""CLI service layer：所有子命令只通过本模块访问业务能力。

本模块复用 `TaskManager`、`documents`、`models`、`adapters`，不绕过既有 service layer。
P0 先落 inspect / models / system，后续阶段在此扩展。
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from docscan_swift.adapters import LightOnAdapter, PaddleAdapter
from docscan_swift.config import Settings
from docscan_swift.documents import inspect_document, sniff_media_type
from docscan_swift.models import load_manifest

_SENSITIVE_PARTS = ("token", "password", "secret", "credential", "key", "url")


def get_settings() -> Settings:
    return Settings.from_env()


def require_path(raw: str, label: str) -> Path:
    """规避 abspath("") 把空参数当成当前目录的陷阱。"""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} 不能为空")
    path = Path(raw).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"{label} 不存在或不是文件：{raw}")
    return path.resolve()


def read_document(raw: str, settings: Settings) -> tuple[bytes, str, Path]:
    path = require_path(raw, "输入文件")
    data = path.read_bytes()
    if len(data) > settings.max_upload_bytes:
        raise ValueError(f"文件超过 {settings.max_upload_bytes} 字节上限：{path.name}")
    return data, sniff_media_type(data), path


def build_adapters(settings: Settings) -> dict[str, Any]:
    return {"light": LightOnAdapter(settings), "complex": PaddleAdapter(settings)}


def inspect_file(raw: str, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    data, _, path = read_document(raw, settings)
    payload = inspect_document(data, settings)
    payload.update({"source_name": path.name, "size_bytes": len(data), "path": str(path)})
    return payload


def models_list(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    manifest = load_manifest()
    adapters = build_adapters(settings)
    models = []
    for model in manifest["models"]:
        adapter = adapters.get(model["id"])
        status = adapter.status() if adapter is not None else None
        models.append(
            {
                **model,
                "readiness_status": status.status if status else "UNKNOWN",
                "readiness_detail": status.detail if status else "No adapter registered.",
            }
        )
    return {
        "default_model": manifest["default_model"],
        "weights_included": manifest["weights_included"],
        "models": models,
    }


def redact(value: Any, key: str = "") -> Any:
    """递归脱敏：任何敏感字段名与外部服务地址都不进入 JSON 输出。"""
    lowered = key.lower()
    if any(part in lowered for part in _SENSITIVE_PARTS):
        return "***REDACTED***"
    if isinstance(value, dict):
        return {item_key: redact(item_value, str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item, key) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def system_config(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    payload = redact(asdict(settings))
    payload["_source"] = "Settings.from_env()；敏感字段已递归脱敏"
    return payload
