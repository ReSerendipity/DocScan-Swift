from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    value = default if raw is None else int(raw)
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _path_env(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else None


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: ROOT / "data")
    port: int = 8765
    max_upload_bytes: int = 50 * 1024 * 1024
    max_pages: int = 100
    max_image_pixels: int = 40_000_000
    max_image_edge: int = 2400
    render_dpi: int = 160
    segment_height: int = 2200
    segment_overlap: int = 160
    task_timeout_seconds: int = 1800
    model_timeout_seconds: int = 300
    #: DOC-01：有界队列与解析线程数（避免批量目录无限排队、避免事件循环被解析阻塞）
    max_queued_tasks: int = 100
    inspect_workers: int = 2
    lighton_base_url: str = "http://127.0.0.1:8010/v1"
    lighton_model: str = "lightonai/LightOnOCR-3-0.8B"
    paddle_layout_dir: Path | None = None
    paddle_vlm_dir: Path | None = None
    paddle_device: str = "gpu"

    @classmethod
    def from_env(cls) -> "Settings":
        segment_height = _int_env("DOCSCAN_SEGMENT_HEIGHT", 2200, 512, 8000)
        segment_overlap = _int_env("DOCSCAN_SEGMENT_OVERLAP", 160, 0, segment_height // 2)
        paddle_device = os.environ.get("DOCSCAN_PADDLE_DEVICE", "gpu").strip().lower()
        if paddle_device not in {"gpu", "cpu"}:
            raise ValueError("DOCSCAN_PADDLE_DEVICE must be gpu or cpu")
        data_dir = _path_env("DOCSCAN_DATA_DIR") or ROOT / "data"
        return cls(
            data_dir=data_dir,
            port=_int_env("DOCSCAN_PORT", 8765, 1, 65535),
            max_upload_bytes=_int_env("DOCSCAN_MAX_UPLOAD_MB", 50, 1, 500) * 1024 * 1024,
            max_pages=_int_env("DOCSCAN_MAX_PAGES", 100, 1, 500),
            max_image_pixels=_int_env("DOCSCAN_MAX_IMAGE_PIXELS", 40_000_000, 1_000_000, 100_000_000),
            max_image_edge=_int_env("DOCSCAN_MAX_IMAGE_EDGE", 2400, 512, 8192),
            render_dpi=_int_env("DOCSCAN_RENDER_DPI", 160, 72, 300),
            segment_height=segment_height,
            segment_overlap=segment_overlap,
            task_timeout_seconds=_int_env("DOCSCAN_TASK_TIMEOUT_SECONDS", 1800, 60, 86400),
            model_timeout_seconds=_int_env("DOCSCAN_MODEL_TIMEOUT_SECONDS", 300, 5, 3600),
            lighton_base_url=os.environ.get("DOCSCAN_LIGHTON_BASE_URL", "http://127.0.0.1:8010/v1").strip(),
            lighton_model=os.environ.get("DOCSCAN_LIGHTON_MODEL", "lightonai/LightOnOCR-3-0.8B").strip(),
            paddle_layout_dir=_path_env("DOCSCAN_PADDLE_LAYOUT_DIR"),
            paddle_vlm_dir=_path_env("DOCSCAN_PADDLE_VLM_DIR"),
            paddle_device=paddle_device,
        )
