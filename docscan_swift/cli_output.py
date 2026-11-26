"""CLI 输出契约：Result 信封、Human/JSON 双输出、语义退出码、stdout 隔离。

供 AI agent 调用时约定：
- `--json` 预提取，任意位置生效；stdout 只有一行 JSON，其他 import/日志一律走 stderr；
- JSON 结构固定为 ``{"success": bool, "data": ..., "error": ..., "command": ...}``；
- 退出码：0 成功 / 1 运行时或业务错误 / 2 用法错误 / 3 未就绪（NOT_READY）。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any, TextIO

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_USAGE_ERROR = 2
EXIT_NOT_READY = 3

_USAGE_CODES = {
    "USAGE_ERROR",
    "INVALID_REQUEST",
    "INVALID_FILE",
    "DOCUMENT_TOO_LARGE",
    "TASK_NOT_FOUND",
    "INVALID_TASK_STATE",
}
_NOT_READY_CODES = {"NOT_READY", "MODEL_NOT_READY"}

_JSON_STREAM: TextIO | None = None
_SAVED_STDOUT: TextIO | None = None


@dataclass
class Result:
    success: bool
    data: Any = None
    error: dict[str, Any] | None = None
    command: str | None = None

    @classmethod
    def success_result(cls, data: Any, command: str | None = None) -> "Result":
        return cls(success=True, data=data, command=command)

    @classmethod
    def failure(
        cls,
        message: str,
        code: str = "RUNTIME_ERROR",
        command: str | None = None,
        details: Any = None,
    ) -> "Result":
        error: dict[str, Any] = {"code": code, "message": message}
        if details is not None:
            error["details"] = details
        return cls(success=False, error=error, command=command)

    @property
    def exit_code(self) -> int:
        if self.success:
            return EXIT_OK
        code = (self.error or {}).get("code", "RUNTIME_ERROR")
        if code in _NOT_READY_CODES:
            return EXIT_NOT_READY
        if code in _USAGE_CODES:
            return EXIT_USAGE_ERROR
        return EXIT_RUNTIME_ERROR

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "data": self.data,
            "error": self.error,
            "command": self.command,
        }


def begin_json_mode() -> None:
    """在导入可能 print 的依赖之前调用：把 stdout 劫持到 stderr。"""
    global _JSON_STREAM, _SAVED_STDOUT
    if _JSON_STREAM is not None:
        return
    _SAVED_STDOUT = sys.stdout
    _JSON_STREAM = _SAVED_STDOUT
    sys.stdout = sys.stderr


def end_json_mode() -> None:
    global _JSON_STREAM, _SAVED_STDOUT
    if _SAVED_STDOUT is not None:
        sys.stdout = _SAVED_STDOUT
    _JSON_STREAM = None
    _SAVED_STDOUT = None


def _out(stream: TextIO | None) -> TextIO:
    return stream or _JSON_STREAM or sys.stdout


def emit(result: Result, as_json: bool, stream: TextIO | None = None) -> int:
    """渲染结果并返回进程退出码。"""
    target = _out(stream)
    if as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True), file=target, flush=True)
    else:
        if result.success:
            print(f"OK · {result.command or 'docscan'}", file=target)
            if result.data is not None:
                print(json.dumps(result.data, ensure_ascii=False, indent=2), file=target)
        else:
            error = result.error or {}
            print(f"ERROR [{error.get('code', 'RUNTIME_ERROR')}] {error.get('message', '')}", file=target)
            if error.get("details") is not None:
                print(json.dumps(error["details"], ensure_ascii=False, indent=2), file=target)
    return result.exit_code


__all__ = [
    "EXIT_NOT_READY",
    "EXIT_OK",
    "EXIT_RUNTIME_ERROR",
    "EXIT_USAGE_ERROR",
    "Result",
    "begin_json_mode",
    "emit",
    "end_json_mode",
]
