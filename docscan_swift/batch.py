from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any, cast

from docscan_swift.adapters import LightOnAdapter, PaddleAdapter
from docscan_swift.adapters.base import OCRAdapter
from docscan_swift.config import Settings
from docscan_swift.documents import sniff_media_type
from docscan_swift.errors import DocScanError
from docscan_swift.models import get_model
from docscan_swift.outputs import utc_now
from docscan_swift.tasks import TaskManager

_SUPPORTED_SUFFIXES = {".png", ".jpg", ".jpeg", ".pdf"}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _expand_inputs(raw_paths: list[str]) -> list[Path]:
    paths: list[Path] = []
    for raw in raw_paths:
        path = Path(raw).expanduser().resolve()
        if path.is_dir():
            paths.extend(
                item.resolve()
                for item in sorted(path.iterdir())
                if item.is_file() and item.suffix.lower() in _SUPPORTED_SUFFIXES
            )
        else:
            paths.append(path)
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    if not unique:
        raise ValueError("批量输入中没有 PNG、JPEG 或 PDF 文件。")
    return unique


def _load_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": "1.0", "created_at": utc_now(), "entries": []}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema_version") != "1.0":
        raise ValueError("批量清单格式或版本不受支持。")
    if not isinstance(payload.get("entries"), list):
        raise ValueError("批量清单缺少 entries 数组。")
    return payload


def _export(source: Path, target: Path) -> dict[str, Any]:
    data = source.read_bytes()
    if target.exists():
        if target.read_bytes() != data:
            raise FileExistsError(f"产物已存在且内容不同：{target}")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(data)
    return {"path": str(target.resolve()), "bytes": len(data), "sha256": _digest(data)}


def _disk_task(settings: Settings, task_id: str | None) -> dict[str, Any] | None:
    if not task_id:
        return None
    path = settings.data_dir / "tasks" / task_id / "task.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def build_adapters(settings: Settings) -> dict[str, OCRAdapter]:
    return {"light": LightOnAdapter(settings), "complex": PaddleAdapter(settings)}


def run_batch(
    raw_paths: list[str],
    *,
    manifest_path: str,
    output_dir: str,
    model: str,
    settings: Settings | None = None,
    adapters: dict[str, OCRAdapter] | None = None,
    language_hint: str = "",
    render_dpi: int | None = None,
    segment_long_pages: bool = True,
    timeout: float = 1800.0,
) -> dict[str, Any]:
    settings = settings or Settings.from_env()
    get_model(model)
    if adapters is None:
        adapters = build_adapters(settings)
    if model not in adapters:
        raise ValueError(f"模型 {model!r} 没有注册适配器")
    if timeout <= 0:
        raise ValueError("批量等待超时必须大于 0 秒。")

    sources = _expand_inputs(raw_paths)
    manifest_file = Path(manifest_path).expanduser().resolve()
    if manifest_file in sources:
        raise ValueError("批量清单不能覆盖输入文件。")
    output_root = Path(output_dir).expanduser().resolve()
    options = {
        "model": model,
        "language_hint": language_hint.strip()[:64],
        "render_dpi": render_dpi or settings.render_dpi,
        "segment_long_pages": bool(segment_long_pages),
    }
    manifest = _load_manifest(manifest_file)
    if "options" in manifest and manifest["options"] != options:
        raise ValueError("批量清单已绑定不同的引擎或处理参数，请新建清单。")
    manifest["options"] = options
    manifest.setdefault("created_at", utc_now())
    entries: list[dict[str, Any]] = manifest["entries"]
    by_identity = {str(item.get("identity")): item for item in entries if isinstance(item, dict)}
    counts = {"succeeded": 0, "skipped": 0, "failed": 0, "cancelled": 0, "not_ready": 0}
    stop_status: str | None = None
    manager = TaskManager(settings, adapters)

    try:
        for source in sources:
            try:
                data = source.read_bytes()
                if len(data) > settings.max_upload_bytes:
                    raise ValueError(f"文件超过 {settings.max_upload_bytes} 字节上限：{source.name}")
                media_type = sniff_media_type(data)
                source_error = None
            except (OSError, ValueError, DocScanError) as exc:
                data = b""
                media_type = None
                source_error = {
                    "code": getattr(exc, "code", "INVALID_FILE"),
                    "message": str(exc),
                }

            identity = _digest(
                json.dumps(options, sort_keys=True, ensure_ascii=False).encode("utf-8")
                + b"\0"
                + _digest(data).encode("ascii")
            )
            entry = by_identity.get(identity)
            if entry is None:
                entry = {
                    "identity": identity,
                    "source": str(source),
                    "source_name": source.name,
                    "source_sha256": _digest(data),
                    "size_bytes": len(data),
                    "media_type": media_type,
                    "status": "PENDING",
                    "attempts": 0,
                }
                entries.append(entry)
                by_identity[identity] = entry

            entry["source"] = str(source)
            entry["source_name"] = source.name
            entry["media_type"] = media_type
            entry["size_bytes"] = len(data)
            entry["source_sha256"] = _digest(data)
            entry["updated_at"] = utc_now()

            if source_error is not None:
                entry.update({"status": "FAILED", "error": source_error, "task_id": None})
                counts["failed"] += 1
                manifest["updated_at"] = utc_now()
                _atomic_write_json(manifest_file, manifest)
                continue

            if entry.get("status") in {"SUCCEEDED", "SKIPPED"} and all(
                Path(artifact.get("path", "")).is_file()
                for artifact in (entry.get("artifacts") or {}).values()
            ):
                entry["status"] = "SKIPPED"
                counts["skipped"] += 1
                manifest["updated_at"] = utc_now()
                _atomic_write_json(manifest_file, manifest)
                continue

            if entry.get("status") == "RUNNING":
                previous = _disk_task(settings, str(entry.get("task_id") or ""))
                if previous and previous.get("status") == "SUCCEEDED":
                    task_dir = settings.data_dir / "tasks" / str(entry["task_id"])
                    try:
                        artifacts = {
                            "markdown": _export(task_dir / "result.md", output_root / f"{entry['task_id']}.md"),
                            "json": _export(
                                task_dir / "result.json",
                                output_root / f"{entry['task_id']}.docscan.json",
                            ),
                        }
                    except OSError as exc:
                        entry.update({"status": "FAILED", "error": {"code": "ARTIFACT_ERROR", "message": str(exc)}})
                        counts["failed"] += 1
                        manifest["updated_at"] = utc_now()
                        _atomic_write_json(manifest_file, manifest)
                        continue
                    entry.update({"status": "SKIPPED", "artifacts": artifacts, "error": None})
                    counts["skipped"] += 1
                    manifest["updated_at"] = utc_now()
                    _atomic_write_json(manifest_file, manifest)
                    continue

            if media_type is None:
                raise AssertionError("Validated input must have a media type")
            entry["attempts"] = int(entry.get("attempts", 0)) + 1
            entry.pop("artifacts", None)
            entry.pop("error", None)
            try:
                task = manager.create(
                    data,
                    source.name,
                    media_type,
                    model,
                    language_hint=str(options["language_hint"]),
                    render_dpi=cast(int, options["render_dpi"]),
                    segment_long_pages=bool(options["segment_long_pages"]),
                )
            except Exception as exc:
                entry.update({
                    "status": "FAILED",
                    "task_id": None,
                    "error": {"code": getattr(exc, "code", "INTERNAL_ERROR"), "message": str(exc)},
                })
                counts["failed"] += 1
                manifest["updated_at"] = utc_now()
                _atomic_write_json(manifest_file, manifest)
                continue

            entry.update({"status": "RUNNING", "task_id": task["id"]})
            manifest["updated_at"] = utc_now()
            _atomic_write_json(manifest_file, manifest)
            done = manager.wait(task["id"], timeout)
            if done["status"] not in {"SUCCEEDED", "FAILED", "CANCELLED", "NOT_READY"}:
                raise TimeoutError(f"文档 {source.name} 等待超时；清单保留 RUNNING，可稍后续跑。")

            status = done["status"]
            entry.update({"status": status, "error": done.get("error"), "updated_at": utc_now()})
            if status == "SUCCEEDED":
                task_dir = settings.data_dir / "tasks" / task["id"]
                artifacts = {
                    "markdown": _export(task_dir / "result.md", output_root / f"{task['id']}.md"),
                    "json": _export(
                        task_dir / "result.json",
                        output_root / f"{task['id']}.docscan.json",
                    ),
                }
                entry["artifacts"] = artifacts
                counts["succeeded"] += 1
            elif status == "NOT_READY":
                counts["not_ready"] += 1
                stop_status = "NOT_READY"
            elif status == "CANCELLED":
                counts["cancelled"] += 1
                stop_status = "CANCELLED"
            else:
                counts["failed"] += 1
            manifest["updated_at"] = utc_now()
            _atomic_write_json(manifest_file, manifest)
            if stop_status is not None:
                break
    finally:
        manager.shutdown()

    if stop_status is not None:
        status = stop_status
    elif counts["failed"]:
        status = "FAILED"
    else:
        status = "SUCCEEDED"
    return {
        "status": status,
        "manifest": str(manifest_file),
        "output_dir": str(output_root),
        "options": options,
        "counts": counts,
        "total_entries": len(entries),
    }
