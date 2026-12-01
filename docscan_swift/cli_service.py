"""CLI service layer：所有子命令只通过本模块访问业务能力。

本模块复用 `TaskManager`、`documents`、`models`、`adapters`，不绕过既有 service layer。
P0 先落 inspect / models / system，后续阶段在此扩展。
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Callable
from urllib.error import URLError
from urllib.request import urlopen

import uvicorn

from docscan_swift.adapters import LightOnAdapter, PaddleAdapter
from docscan_swift.config import Settings
from docscan_swift.documents import inspect_document, sniff_media_type
from docscan_swift.errors import ModelNotReadyError, TaskNotFoundError, TaskStateError
from docscan_swift.models import get_model, load_manifest
from docscan_swift.portfile import clear_port, read_port, write_port

TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED", "NOT_READY"}
_MEDIA_EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "application/pdf": ".pdf"}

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


# ---------------------------------------------------------------- P1：任务状态机 ----


def _tasks_root(settings: Settings) -> Path:
    return settings.data_dir / "tasks"


def _validate_task_id(task_id: str) -> str:
    if not isinstance(task_id, str) or not re.fullmatch(r"[0-9a-f]{32}", task_id):
        raise ValueError("任务 id 必须是 32 位十六进制字符串")
    return task_id


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    for _ in range(20):
        try:
            temp.replace(path)
            return
        except PermissionError:
            # Windows 上目标文件可能被另一个进程/工作线程短暂占用。
            time.sleep(0.05)
    temp.replace(path)


def load_task_view(task_id: str, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    task_id = _validate_task_id(task_id)
    path = _tasks_root(settings) / task_id / "task.json"
    if not path.is_file():
        raise TaskNotFoundError(f"未见任务 {task_id} 的元数据：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def tasks_list(limit: int = 20, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    root = _tasks_root(settings)
    views: list[dict[str, Any]] = []
    if root.is_dir():
        for path in root.glob("*/task.json"):
            for _attempt in range(5):
                try:
                    views.append(json.loads(path.read_text(encoding="utf-8")))
                    break
                except PermissionError:
                    time.sleep(0.05)
                except (OSError, json.JSONDecodeError):
                    break
    views.sort(key=lambda item: str(item.get("created_at", "")), reverse=True)
    return {"tasks": views[: max(1, limit)], "total": len(views)}


def tasks_cancel(task_id: str, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    view = load_task_view(task_id, settings)
    if view.get("status") in TERMINAL_STATUSES:
        raise TaskStateError("只有活动任务可以取消。")
    marker = _tasks_root(settings) / task_id / "cancel.flag"
    marker.write_text("cancelled by docscan cli\n", encoding="utf-8")
    view["cancel_requested"] = True
    view["status"] = "CANCELLED" if view.get("status") == "QUEUED" else "CANCEL_REQUESTED"
    view["progress"] = {**view.get("progress", {}), "phase": "cancelling"}
    _atomic_write_json(marker.with_name("task.json"), view)
    return view


def tasks_retry(task_id: str, settings: Settings | None = None) -> dict[str, Any]:
    from docscan_swift.tasks import TaskManager

    settings = settings or get_settings()
    view = load_task_view(task_id, settings)
    if view.get("status") not in {"FAILED", "CANCELLED", "NOT_READY"}:
        raise TaskStateError("只有失败、取消或未就绪的任务可以重试。")
    existing = [
        item
        for item in tasks_list(limit=10000, settings=settings)["tasks"]
        if item.get("retry_of") == task_id
    ]
    if existing:
        raise TaskStateError("该任务已经派生过一次重试。")
    media_type = view.get("media_type", "")
    extension = _MEDIA_EXTENSIONS.get(media_type)
    source = _tasks_root(settings) / task_id / f"input{extension or ''}"
    if extension is None or not source.is_file():
        raise TaskNotFoundError("原任务输入文件不可用，无法重试。")
    manager = TaskManager(settings, build_adapters(settings))
    try:
        child = manager.create(
            source.read_bytes(),
            str(view.get("source_name") or "document"),
            media_type,
            str(view.get("model") or ""),
            language_hint=str(view.get("language_hint") or ""),
            render_dpi=view.get("render_dpi"),
            segment_long_pages=bool(view.get("segment_long_pages", True)),
            retry_of=task_id,
            attempt=int(view.get("attempt", 1)) + 1,
        )
    finally:
        manager.shutdown()
    return child


def export_artifact(
    task_id: str,
    kind: str,
    settings: Settings | None = None,
    *,
    page_index: int | None = None,
    output_dir: str = "output",
) -> dict[str, Any]:
    settings = settings or get_settings()
    task_id = _validate_task_id(task_id)
    task_dir = _tasks_root(settings) / task_id
    if kind == "page":
        if page_index is None or page_index < 0:
            raise ValueError("page_index 必须是不小于 0 的整数")
        source = task_dir / "pages" / f"page-{page_index + 1:04d}.png"
        filename = f"{task_id}-page-{page_index + 1:04d}.png"
    elif kind in {"markdown", "json"}:
        source = task_dir / ("result.md" if kind == "markdown" else "result.json")
        filename = f"{task_id}.{'md' if kind == 'markdown' else 'docscan.json'}"
    else:
        raise ValueError(f"未知产物类型：{kind}")
    if not source.is_file():
        raise TaskNotFoundError(f"产物尚未生成：{source}")
    if not output_dir or not output_dir.strip():
        raise ValueError("output_dir 不能为空")
    target_dir = Path(output_dir).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / filename
    shutil.copy2(source, target)
    return {"kind": kind, "task_id": task_id, "source": str(source), "path": str(target.resolve())}


# ---------------------------------------------------------------- P1：提交与后台 worker ----


def _check_model_ready(model: str, settings: Settings) -> tuple[str, Any]:
    try:
        get_model(model)
    except KeyError as exc:
        raise ValueError(
            f"未知模型 {model!r}；可选：complex、light（默认 complex）"
        ) from exc
    adapters = build_adapters(settings)
    if model not in adapters:
        raise ValueError(f"模型 {model!r} 没有注册适配器")
    status = adapters[model].status()
    if status.status != "READY":
        raise ModelNotReadyError(
            f"模型 {model} 未就绪：{status.detail}；可用 --model complex 显式切换引擎。"
        )
    return model, adapters[model]


def _validate_submit_params(params: dict[str, Any]) -> None:
    if not str(params.get("file", "")).strip():
        raise ValueError("输入文件不能为空")
    dpi = params.get("dpi")
    if dpi is not None and not 72 <= int(dpi) <= 300:
        raise ValueError("--dpi 必须在 72 到 300 之间")
    if len(str(params.get("language") or "")) > 64:
        raise ValueError("--language 最多 64 个字符")


def submit_task_sync(
    params: dict[str, Any],
    settings: Settings | None = None,
    *,
    on_created: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    from docscan_swift.tasks import TaskManager

    settings = settings or get_settings()
    _validate_submit_params(params)
    model = str(params.get("model") or load_manifest()["default_model"])
    try:
        model, _ = _check_model_ready(model, settings)
    except ModelNotReadyError:
        if bool(params.get("allow_fallback")) and model == "light":
            model, _ = _check_model_ready("complex", settings)
        else:
            raise
    data, media_type, path = read_document(str(params["file"]), settings)
    manager = TaskManager(settings, build_adapters(settings))
    try:
        view = manager.create(
            data,
            path.name,
            media_type,
            model,
            language_hint=str(params.get("language") or ""),
            render_dpi=params.get("dpi"),
            segment_long_pages=not bool(params.get("no_segment")),
        )
        if on_created is not None:
            on_created(view["id"])
        if bool(params.get("wait", True)):
            view = manager.wait(view["id"], float(params.get("timeout") or 1800.0))
            if view.get("status") not in TERMINAL_STATUSES:
                view["wait_timed_out"] = True
            if view.get("status") == "SUCCEEDED" and params.get("output_dir"):
                artifacts = []
                for kind in ("json", "markdown"):
                    artifacts.append(
                        export_artifact(
                            view["id"],
                            kind,
                            settings,
                            output_dir=str(params["output_dir"]),
                        )
                    )
                view["artifacts"] = artifacts
        if model != params.get("model"):
            view["engine_fallback"] = {"from": params.get("model"), "to": model}
        return view
    finally:
        manager.shutdown()


def submit_task_async(params: dict[str, Any], settings: Settings | None = None) -> dict[str, Any]:
    """派生独立 worker 进程，保证 CLI 立即返回（ThreadPoolExecutor 会在退出时 join）。"""
    settings = settings or get_settings()
    _validate_submit_params(params)
    submission_id = uuid.uuid4().hex
    root = settings.data_dir / "submissions"
    root.mkdir(parents=True, exist_ok=True)
    request_path = root / f"{submission_id}.json"
    result_path = root / f"{submission_id}.result.json"
    env_snapshot = {
        name: os.environ[name]
        for name in ("DOCSCAN_DATA_DIR", "DOCSCAN_MODELS_DIR", "DOCSCAN_PADDLE_DEVICE")
        if name in os.environ
    }
    env_snapshot["DOCSCAN_DATA_DIR"] = str(settings.data_dir)
    _atomic_write_json(
        request_path,
        {
            "submission_id": submission_id,
            "params": {**params, "wait": True},
            "env": env_snapshot,
            "cwd": os.getcwd(),
        },
    )
    log_path = root / f"{submission_id}.log"
    args = [sys.executable, str(Path(__file__).resolve()), "tasks", "_worker", str(request_path)]
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "cwd": env_snapshot["DOCSCAN_DATA_DIR"]}
    if os.name == "nt":
        kwargs["creationflags"] = 0x0000_0008 | 0x0000_0200  # DETACHED | NEW_PROCESS_GROUP
    with log_path.open("ab") as log:
        kwargs["stdout"] = log
        kwargs["stderr"] = subprocess.STDOUT
        subprocess.Popen(args, **kwargs)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if result_path.is_file():
            payload = json.loads(result_path.read_text(encoding="utf-8"))
            return {"submission_id": submission_id, "mode": "async", **payload}
        time.sleep(0.1)
    raise RuntimeError(f"后台 worker 未在 10 秒内建立任务，日志：{log_path}")


def worker_from_request(request_path: str) -> dict[str, Any]:
    path = require_path(request_path, "worker 请求文件")
    payload = json.loads(path.read_text(encoding="utf-8"))
    for key, value in payload.get("env", {}).items():
        os.environ[key] = value
    cwd = payload.get("cwd")
    if cwd and Path(cwd).is_dir():
        os.chdir(cwd)
    settings = get_settings()

    def _report(task_id: str) -> None:
        _atomic_write_json(
            path.with_name(path.stem + ".result.json"),
            {"task_id": task_id, "status": "SUBMITTED"},
        )

    view = submit_task_sync(payload["params"], settings, on_created=_report)
    return {"task_id": view["id"], "status": view["status"]}


def models_show(model_id: str, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    info = get_model(model_id)  # KeyError -> main 收口为 USAGE_ERROR
    adapters = build_adapters(settings)
    adapter = adapters.get(model_id)
    status = adapter.status() if adapter is not None else None
    return {
        **info,
        "readiness_status": status.status if status else "UNKNOWN",
        "readiness_detail": status.detail if status else "No adapter registered.",
    }


def model_status(settings: Settings | None = None) -> dict[str, Any]:
    payload = models_list(settings)
    return {
        "models": [
            {"id": item["id"], "status": item["readiness_status"], "detail": item["readiness_detail"]}
            for item in payload["models"]
        ]
    }


def model_load(model_id: str, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("模型 id 不能为空（例如 complex / light）")
    adapters = build_adapters(settings)
    if model_id not in adapters:
        raise ValueError(f"未知模型 {model_id!r}；可选：complex、light")
    adapter = adapters[model_id]
    status = adapter.status()
    if status.status != "READY":
        raise ModelNotReadyError(f"模型 {model_id} 未就绪：{status.detail}")
    warmup = getattr(adapter, "_get_pipeline", None)
    if callable(warmup):
        warmup()
    return {
        "model_id": model_id,
        "status": "LOADED",
        "note": "CLI 每条命令独立进程；模型不跨命令保持，复用请启动常驻服务。",
    }


def engines_list(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    manifest = load_manifest()
    adapters = build_adapters(settings)
    engines = []
    for model in manifest["models"]:
        adapter = adapters.get(model["id"])
        status = adapter.status() if adapter is not None else None
        engines.append(
            {
                "id": model["id"],
                "adapter": model.get("adapter"),
                "provider": model.get("provider"),
                "model_id": model.get("model_id"),
                "kind": "external-loopback-vllm" if model["id"] == "light" else "local-paddle",
                "readiness_status": status.status if status else "UNKNOWN",
                "readiness_detail": status.detail if status else "No adapter registered.",
                "environment_keys": sorted(model.get("environment", {}).keys()),
                "boundary": (
                    "应用不启动、不下载外部 vLLM；只连接字面回环地址。"
                    if model["id"] == "light"
                    else "权重不入包；由 DOCSCAN_MODELS_DIR 指向用户本地目录。"
                ),
            }
        )
    return {"count": len(engines), "engines": engines}


def batch_resume(limit: int = 10, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    resumed: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    children = {str(item.get("retry_of")) for item in tasks_list(10000, settings)["tasks"]}
    for view in tasks_list(10000, settings)["tasks"]:
        if len(resumed) >= max(1, limit):
            break
        task_id = str(view.get("id", ""))
        if view.get("status") not in {"FAILED", "CANCELLED", "NOT_READY"} or task_id in children:
            continue
        try:
            child = tasks_retry(task_id, settings)
            resumed.append({"from": task_id, "task_id": child["id"], "status": child["status"]})
        except Exception as exc:  # noqa: BLE001 - 批量操作逐项收口，不中断其它任务
            failures.append({"task_id": task_id, "error": f"{type(exc).__name__}: {exc}"})
    return {"resumed": resumed, "failures": failures, "count": len(resumed)}


# ---------------------------------------------------------------- S3：远端复用 ----


def save_remote_artifact(
    task_id: str,
    kind: str,
    content: bytes,
    output_dir: str,
    *,
    page_index: int | None = None,
) -> dict[str, Any]:
    task_id = _validate_task_id(task_id)
    if not output_dir or not output_dir.strip():
        raise ValueError("output_dir 不能为空")
    target_dir = Path(output_dir).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    if kind == "page":
        if page_index is None or page_index < 0:
            raise ValueError("page_index 必须是不小于 0 的整数")
        filename = f"{task_id}-page-{page_index + 1:04d}.png"
    elif kind in {"markdown", "json"}:
        filename = f"{task_id}.{'md' if kind == 'markdown' else 'docscan.json'}"
    else:
        raise ValueError(f"未知产物类型：{kind}")
    target = target_dir / filename
    target.write_bytes(content)
    return {"kind": kind, "task_id": task_id, "path": str(target.resolve())}


def remote_submit(base_url: str, params: dict[str, Any], settings: Settings | None = None) -> dict[str, Any]:
    """通过常驻服务提交任务；下载端点返回二进制，按固定 output/ 落盘。"""
    from docscan_swift import cli_remote

    settings = settings or get_settings()
    _validate_submit_params(params)
    model = str(params.get("model") or load_manifest()["default_model"])
    try:
        get_model(model)
    except KeyError as exc:
        raise ValueError(f"未知模型 {model!r}；可选：complex、light") from exc
    path = require_path(str(params["file"]), "输入文件")
    view = cli_remote.tasks_submit(
        base_url,
        path,
        model,
        language=str(params.get("language") or ""),
        dpi=params.get("dpi"),
        segment=not bool(params.get("no_segment")),
    )
    if not bool(params.get("wait", True)):
        return view
    task_id = str(view["id"])
    deadline = time.monotonic() + float(params.get("timeout") or 1800.0)
    while time.monotonic() < deadline:
        view = cli_remote.tasks_get(base_url, task_id)
        if view.get("status") in TERMINAL_STATUSES:
            break
        time.sleep(0.2)
    else:
        view["wait_timed_out"] = True
    if view.get("status") == "SUCCEEDED" and params.get("output_dir"):
        artifacts = []
        for kind in ("json", "markdown"):
            content, _ = cli_remote.download(base_url, task_id, kind)
            artifacts.append(
                save_remote_artifact(task_id, kind, content, str(params["output_dir"]))
            )
        view["artifacts"] = artifacts
    view["mode"] = "remote"
    return view


def remote_batch_resume(base_url: str, limit: int = 10) -> dict[str, Any]:
    from docscan_swift import cli_remote

    payload = cli_remote.tasks_list(base_url)
    views: list[dict[str, Any]] = payload.get("tasks", [])
    children = {str(item.get("retry_of")) for item in views}
    resumed: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for view in views:
        if len(resumed) >= max(1, limit):
            break
        task_id = str(view.get("id", ""))
        if view.get("status") not in {"FAILED", "CANCELLED", "NOT_READY"} or task_id in children:
            continue
        try:
            child = cli_remote.tasks_retry(base_url, task_id)
            resumed.append({"from": task_id, "task_id": child["id"], "status": child["status"]})
        except Exception as exc:  # noqa: BLE001 - 批量逐项收口
            failures.append({"task_id": task_id, "error": f"{type(exc).__name__}: {exc}"})
    return {"resumed": resumed, "failures": failures, "count": len(resumed), "mode": "remote"}


# ---------------------------------------------------------------- P4：服务与系统 ----


def discover_server_url(
    settings: Settings | None = None,
    explicit: str | None = None,
    *,
    no_remote: bool = False,
    timeout: float = 2.0,
) -> str | None:
    """显式 URL > 环境变量 > 端口文件；探测 /api/health，2 秒短超时。"""
    if no_remote:
        return None
    settings = settings or get_settings()
    candidates: list[str] = []
    raw = explicit or os.environ.get("DOCSCAN_CLI_SERVER", "").strip()
    if raw:
        candidates.append(raw.rstrip("/"))
    else:
        port = read_port(settings.data_dir)
        if port:
            candidates.append(f"http://127.0.0.1:{port}")
    for base in candidates:
        try:
            with urlopen(f"{base}/api/health", timeout=timeout) as response:
                if response.status != 200:
                    continue
                payload = json.loads(response.read(4096).decode("utf-8"))
            if isinstance(payload, dict) and payload.get("status") == "ok":
                return base
        except (OSError, URLError, ValueError, TimeoutError):
            continue
    return None


def system_health(
    settings: Settings | None = None,
    explicit: str | None = None,
    *,
    no_remote: bool = False,
) -> dict[str, Any]:
    settings = settings or get_settings()
    base = discover_server_url(settings, explicit, no_remote=no_remote)
    if base is None:
        return {"status": "unavailable", "server": None, "detail": "未发现可用的常驻服务"}
    with urlopen(f"{base}/api/health", timeout=2.0) as response:
        payload = json.loads(response.read(4096).decode("utf-8"))
    return {"status": "ok", "server": base, "payload": payload}


def system_gpu() -> dict[str, Any]:
    try:
        import paddle  # type: ignore[import-not-found]
    except Exception as exc:  # noqa: BLE001 - 环境探测失败必须显式报告
        return {"available": False, "detail": f"Paddle 不可用：{type(exc).__name__}: {exc}"}
    payload: dict[str, Any] = {
        "available": True,
        "version": getattr(paddle, "__version__", ""),
        "cuda_compiled": bool(paddle.is_compiled_with_cuda()),
    }
    try:
        payload["device_count"] = int(paddle.cuda.device_count())
    except Exception:  # noqa: BLE001 - 某些 CPU 构建没有该接口
        payload["device_count"] = 0
    return payload


def serve(
    host: str = "127.0.0.1",
    port: int | None = None,
    settings: Settings | None = None,
    *,
    write_port_file: bool = True,
) -> dict[str, Any]:
    from docscan_swift.api import create_app

    settings = settings or get_settings()
    if port is not None:
        if not 1 <= port <= 65535:
            raise ValueError("--port 必须在 1 到 65535 之间")
        settings = replace(settings, port=port)
    if write_port_file:
        write_port(settings.port, settings.data_dir)
        atexit.register(clear_port, settings.data_dir)
    uvicorn.run(
        create_app(settings), host=host, port=settings.port, log_level="info"
    )
    return {"host": host, "port": settings.port}
