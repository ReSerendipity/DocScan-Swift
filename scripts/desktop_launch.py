"""桌面壳启动入口：接收 --host/--port，启动现有 FastAPI 服务。

与 Tauri 壳的双向契约：
- `--host` / `--port` 必填（端口由壳先绑定 127.0.0.1:0 抓空闲端口后传入，脚本不再探测）。
- 开头打印一行 `监听端口: N`，作为装后动态端口的唯一日志锚点。
- 不调用 `webbrowser.open`（WebView 即浏览器），也不做 pip 安装（runtime 已随包）。
- stdout/stderr 由壳重定向到 `logs/desktop_python_*.log`。

安装态模型目录：壳注入 `DOCSCAN_MODELS_DIR`，本脚本在用户未显式设置时映射为
`DOCSCAN_PADDLE_VLM_DIR=<models>/PaddleOCR-VL-1.6` 与
`DOCSCAN_PADDLE_LAYOUT_DIR=<models>/PP-DocLayoutV2`。
"""

from __future__ import annotations

import argparse
import atexit
import os
import sys
from dataclasses import replace
from pathlib import Path


def configure_model_dirs(app_root: Path) -> tuple[Path, Path]:
    """把 DOCSCAN_MODELS_DIR 映射为两个官方模型目录环境变量（外部显式设置优先）。"""
    models_root = Path(
        os.environ.get("DOCSCAN_MODELS_DIR", "").strip() or (app_root / "models")
    )
    vlm_dir = models_root / "PaddleOCR-VL-1.6"
    layout_dir = models_root / "PP-DocLayoutV2"
    os.environ.setdefault("DOCSCAN_PADDLE_VLM_DIR", str(vlm_dir))
    os.environ.setdefault("DOCSCAN_PADDLE_LAYOUT_DIR", str(layout_dir))
    return vlm_dir, layout_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DocScan-Swift 桌面壳后端启动器")
    parser.add_argument("--host", required=True, help="监听地址（壳固定传 127.0.0.1）")
    parser.add_argument("--port", required=True, type=int, help="监听端口（由壳预分配）")
    args = parser.parse_args(argv)

    app_root = Path(__file__).resolve().parent.parent
    if str(app_root) not in sys.path:
        sys.path.insert(0, str(app_root))

    os.environ.setdefault("PYTHONUNBUFFERED", "1")

    # 先打印端口锚点：即使后续导入/加载模型失败，壳也能在日志里定位本次端口。
    print(f"监听端口: {args.port}", flush=True)
    print(f"[DocScan-Swift] 应用目录：{app_root}", flush=True)
    data_dir = os.environ.get("DOCSCAN_DATA_DIR", "").strip() or str(app_root / "data")
    print(f"[DocScan-Swift] 数据目录：{data_dir}", flush=True)
    vlm_dir, layout_dir = configure_model_dirs(app_root)
    print(f"[DocScan-Swift] 模型目录：VLM={vlm_dir}；Layout={layout_dir}", flush=True)

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"[DocScan-Swift] 警告：正在监听 {args.host}，服务将对网络可达；桌面壳只会传 127.0.0.1。",
            file=sys.stderr,
            flush=True,
        )

    try:
        import uvicorn

        from docscan_swift.api import create_app
        from docscan_swift.config import Settings
    except Exception as exc:  # noqa: BLE001 - 打包 runtime 缺依赖时必须明确失败
        print(f"[DocScan-Swift] 启动失败：导入依赖异常（{exc}）", file=sys.stderr, flush=True)
        return 2

    settings = replace(Settings.from_env(), port=args.port)
    # 端口文件供 CLI 复用常驻服务；CLI 使用前仍会探测 /api/health，陈旧文件不会误用。
    from docscan_swift.portfile import clear_port, write_port

    write_port(settings.port, settings.data_dir)
    atexit.register(clear_port, settings.data_dir)
    app = create_app(settings)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
