"""CLI 远程层：复用已运行的常驻 FastAPI 服务（S3）。

实测契约（2026-11-27，真实 Uvicorn + httpx）：
- `/api/health` 200 application/json `{"status":"ok",...}`；
- `/api/inspect` 200 application/json；`/api/tasks` POST 202 application/json；
- `/api/tasks/{id}/pages/{i}/image` 200 **image/png 二进制流**（不是 base64）；
- `/api/tasks/{id}/download/{fmt}` 200 text/markdown 或 application/json 二进制文本；
- 写操作无 CSRF cookie 握手；带非法 Origin 时中间件返回 403 JSON。

设计纪律：只在 CLI 允许的命令族上使用；任何远端异常统一抛 `RemoteUnavailable`，
由调用方回落直调，行为不退化。仅用标准库，安装包 runtime 不需要 httpx。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from docscan_swift import __version__


class RemoteUnavailable(RuntimeError):
    """远端不可用或契约不符，调用方应回落直调。"""


def _request(
    base_url: str,
    method: str,
    path: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 5.0,
    expect_json: bool = True,
) -> Any:
    url = base_url.rstrip("/") + path
    request = Request(url, data=data, method=method, headers=headers or {})
    try:
        with urlopen(request, timeout=timeout) as response:
            status = int(response.status)
            content_type = response.headers.get("Content-Type", "")
            body = response.read()
    except HTTPError as exc:
        detail = exc.read(200).decode("utf-8", errors="replace")
        raise RemoteUnavailable(f"HTTP {exc.code}: {detail}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise RemoteUnavailable(f"无法连接常驻服务：{exc}") from exc
    if status >= 400:
        raise RemoteUnavailable(f"HTTP {status}: {body[:200]!r}")
    if not expect_json:
        return body, content_type
    if "json" not in content_type.lower():
        raise RemoteUnavailable(f"响应非 JSON（Content-Type={content_type}）")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RemoteUnavailable("响应不是合法 JSON") from exc
    if isinstance(payload, dict):
        error = payload.get("error")
        if error:
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise RemoteUnavailable(f"服务返回错误：{message}")
        version = payload.get("version")
        if version is not None and version != __version__:
            raise RemoteUnavailable(f"版本不符：{version} != {__version__}")
    return payload


def _multipart(
    fields: dict[str, str],
    file_field: str,
    file_path: Path,
) -> tuple[bytes, dict[str, str]]:
    boundary = uuid.uuid4().hex
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
            f"{value}\r\n".encode("utf-8")
        )
    filename = file_path.name[:255]
    chunks.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
        f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode("utf-8")
    )
    chunks.append(file_path.read_bytes())
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def inspect(base_url: str, file_path: Path) -> dict[str, Any]:
    body, headers = _multipart({}, "file", file_path)
    return _request(base_url, "POST", "/api/inspect", data=body, headers=headers)


def tasks_submit(
    base_url: str,
    file_path: Path,
    model: str,
    *,
    language: str = "",
    dpi: int | None = None,
    segment: bool = True,
) -> dict[str, Any]:
    fields = {
        "model": model,
        "language": language,
        "segment": "true" if segment else "false",
    }
    if dpi is not None:
        fields["dpi"] = str(dpi)
    body, headers = _multipart(fields, "file", file_path)
    return _request(base_url, "POST", "/api/tasks", data=body, headers=headers, timeout=15.0)


def tasks_get(base_url: str, task_id: str) -> dict[str, Any]:
    return _request(base_url, "GET", f"/api/tasks/{task_id}")


def tasks_list(base_url: str) -> dict[str, Any]:
    return _request(base_url, "GET", "/api/tasks")


def tasks_cancel(base_url: str, task_id: str) -> dict[str, Any]:
    return _request(base_url, "POST", f"/api/tasks/{task_id}/cancel")


def tasks_retry(base_url: str, task_id: str) -> dict[str, Any]:
    return _request(base_url, "POST", f"/api/tasks/{task_id}/retry")


def page_image(base_url: str, task_id: str, page_index: int) -> tuple[bytes, str]:
    return _request(
        base_url,
        "GET",
        f"/api/tasks/{task_id}/pages/{page_index}/image",
        expect_json=False,
    )


def download(base_url: str, task_id: str, output_format: str) -> tuple[bytes, str]:
    return _request(
        base_url,
        "GET",
        f"/api/tasks/{task_id}/download/{output_format}",
        expect_json=False,
    )


__all__ = [
    "RemoteUnavailable",
    "download",
    "inspect",
    "page_image",
    "tasks_cancel",
    "tasks_get",
    "tasks_list",
    "tasks_retry",
    "tasks_submit",
]
