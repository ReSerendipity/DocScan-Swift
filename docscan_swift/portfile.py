"""常驻服务端口文件：服务启动时写，退出时删；CLI 用它发现本地服务。

文件位置：``<data_dir>/.server_port``，内容为纯数字端口（可带换行）。
端口文件只作为发现线索，使用前必须探测 ``/api/health``，避免命中陈旧端口。
"""

from __future__ import annotations

from pathlib import Path


def port_path(data_dir: Path) -> Path:
    return Path(data_dir) / ".server_port"


def write_port(port: int, data_dir: Path) -> Path:
    if not 1 <= int(port) <= 65535:
        raise ValueError("端口必须在 1 到 65535 之间")
    path = port_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{int(port)}\n", encoding="ascii")
    return path


def read_port(data_dir: Path) -> int | None:
    path = port_path(data_dir)
    if not path.is_file():
        return None
    try:
        port = int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def clear_port(data_dir: Path) -> None:
    try:
        port_path(data_dir).unlink()
    except FileNotFoundError:
        pass
