from __future__ import annotations

from pathlib import Path

from PIL import Image

from docscan_swift.config import Settings


def make_png(path: Path, size: tuple[int, int] = (120, 80), color=(20, 30, 40)) -> bytes:
    Image.new("RGB", size, color).save(path, format="PNG")
    return path.read_bytes()


def make_pdf(path: Path, pages: list[tuple[int, int, tuple[int, int, int]]]) -> bytes:
    images = [Image.new("RGB", (width, height), color) for width, height, color in pages]
    images[0].save(path, format="PDF", save_all=True, append_images=images[1:])
    return path.read_bytes()


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "data_dir": tmp_path / "data",
        "segment_height": 2200,
        "segment_overlap": 160,
        "render_dpi": 160,
    }
    values.update(overrides)
    return Settings(**values)
