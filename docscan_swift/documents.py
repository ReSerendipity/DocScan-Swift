from __future__ import annotations

import io
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pypdfium2
from PIL import Image, ImageOps

from docscan_swift.config import Settings
from docscan_swift.errors import DocumentTooLargeError, InvalidFileError, PDFRenderError


@dataclass(frozen=True)
class Segment:
    index: int
    image_path: Path
    y0: int
    y1: int
    width: int
    height: int
    is_blank: bool


@dataclass(frozen=True)
class PreparedPage:
    index: int
    image_path: Path
    width: int
    height: int
    source_width: float
    source_height: float
    effective_dpi: float | None
    is_blank: bool
    segments: list[Segment]


@dataclass(frozen=True)
class PreparedDocument:
    media_type: str
    pages: list[PreparedPage]


def sniff_media_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if b"%PDF-" in data[:1024]:
        return "application/pdf"
    raise InvalidFileError()


def sniff_media_type_path(path: Path) -> str:
    """只读文件头判断类型，避免为嗅探把整份上传读进内存。"""
    with open(path, "rb") as handle:
        head = handle.read(1024 + 8)
    return sniff_media_type(head)


def inspect_document(data: bytes, settings: Settings) -> dict[str, Any]:
    return _inspect_document(sniff_media_type(data), data, settings)


def inspect_document_path(
    path: Path, settings: Settings, media_type: str | None = None
) -> dict[str, Any]:
    """DOC-01：基于磁盘文件做预检，PDF/图片都不需要常驻 bytes。"""
    return _inspect_document(media_type or sniff_media_type_path(path), path, settings)


def _inspect_document(media_type: str, source: Any, settings: Settings) -> dict[str, Any]:
    if media_type == "application/pdf":
        pdf_source = str(source) if isinstance(source, Path) else source
        try:
            document = pypdfium2.PdfDocument(pdf_source)
        except Exception as exc:
            raise InvalidFileError("The PDF could not be opened.") from exc
        try:
            if getattr(document, "needs_pass", False):
                raise InvalidFileError("Password-protected PDF files are not supported.")
            page_count = len(document)
            if page_count == 0:
                raise InvalidFileError("The PDF has no pages.")
            pages: list[dict[str, Any]] = []
            for index in range(min(page_count, 8)):
                page = None
                try:
                    page = document[index]
                    width, height = page.get_size()
                finally:
                    if page is not None:
                        try:
                            page.close()
                        except Exception:
                            pass
                pages.append(
                    {
                        "page_index": index,
                        "page_number": index + 1,
                        "width": round(float(width), 2),
                        "height": round(float(height), 2),
                    }
                )
            return {
                "media_type": media_type,
                "page_count": page_count,
                "pages": pages,
                "pages_truncated": page_count > len(pages),
                "max_pages": settings.max_pages,
                "within_page_limit": page_count <= settings.max_pages,
            }
        finally:
            document.close()
    image_source = source if isinstance(source, Path) else io.BytesIO(source)
    try:
        with Image.open(image_source) as probe:
            expected = "PNG" if media_type == "image/png" else "JPEG"
            if probe.format != expected:
                raise InvalidFileError("The file signature does not match a supported image.")
            width, height = probe.size
            if width < 1 or height < 1 or width * height > settings.max_image_pixels:
                raise DocumentTooLargeError("The image exceeds the configured pixel limit.")
            probe.verify()
    except (InvalidFileError, DocumentTooLargeError):
        raise
    except Exception as exc:
        raise InvalidFileError("The image could not be decoded.") from exc
    return {
        "media_type": media_type,
        "page_count": 1,
        "pages": [
            {
                "page_index": 0,
                "page_number": 1,
                "width": width,
                "height": height,
            }
        ],
        "pages_truncated": False,
        "max_pages": settings.max_pages,
        "within_page_limit": True,
    }


def _normalize_image(image: Image.Image, settings: Settings) -> Image.Image:
    width, height = image.size
    if width < 1 or height < 1 or width * height > settings.max_image_pixels:
        raise DocumentTooLargeError("The image exceeds the configured pixel limit.")
    image = ImageOps.exif_transpose(image).convert("RGB")
    if max(image.size) > settings.max_image_edge:
        image.thumbnail((settings.max_image_edge, settings.max_image_edge), Image.Resampling.LANCZOS)
    return image


def _is_blank(image: Image.Image) -> bool:
    return ImageOps.grayscale(image).getextrema() == (255, 255)


def _make_segments(
    page: PreparedPage,
    page_dir: Path,
    options: dict[str, Any],
    settings: Settings,
) -> list[Segment]:
    if not options["segment_long_pages"] or page.height <= settings.segment_height:
        return [
            Segment(
                index=0,
                image_path=page.image_path,
                y0=0,
                y1=page.height,
                width=page.width,
                height=page.height,
                is_blank=page.is_blank,
            )
        ]
    with Image.open(page.image_path) as source:
        image = source.convert("RGB")
    segments: list[Segment] = []
    y0 = 0
    while y0 < page.height:
        y1 = min(page.height, y0 + settings.segment_height)
        path = page_dir / f"page-{page.index + 1:04d}-segment-{len(segments) + 1:04d}.png"
        image.crop((0, y0, page.width, y1)).save(path, format="PNG")
        segments.append(
            Segment(
                index=len(segments),
                image_path=path,
                y0=y0,
                y1=y1,
                width=page.width,
                height=y1 - y0,
                is_blank=False,
            )
        )
        if y1 == page.height:
            break
        next_y0 = y1 - settings.segment_overlap
        if next_y0 <= y0:
            raise ValueError("Segment overlap must be smaller than segment height")
        y0 = next_y0
    return segments


def _store_page(
    image: Image.Image,
    index: int,
    pages_dir: Path,
    source_width: float,
    source_height: float,
    effective_dpi: float | None,
    options: dict[str, Any],
    settings: Settings,
) -> PreparedPage:
    image = _normalize_image(image, settings)
    path = pages_dir / f"page-{index + 1:04d}.png"
    image.save(path, format="PNG")
    blank = _is_blank(image)
    page = PreparedPage(
        index=index,
        image_path=path,
        width=image.width,
        height=image.height,
        source_width=source_width,
        source_height=source_height,
        effective_dpi=effective_dpi,
        is_blank=blank,
        segments=[],
    )
    segments = _make_segments(page, pages_dir, options, settings)
    return PreparedPage(
        index=page.index,
        image_path=page.image_path,
        width=page.width,
        height=page.height,
        source_width=page.source_width,
        source_height=page.source_height,
        effective_dpi=page.effective_dpi,
        is_blank=page.is_blank,
        segments=segments,
    )


def _prepare_image(
    source_path: Path,
    media_type: str,
    pages_dir: Path,
    options: dict[str, Any],
    settings: Settings,
) -> PreparedDocument:
    try:
        with Image.open(source_path) as probe:
            expected = "PNG" if media_type == "image/png" else "JPEG"
            if probe.format != expected:
                raise InvalidFileError("The file signature does not match a supported image.")
            width, height = probe.size
            if width < 1 or height < 1 or width * height > settings.max_image_pixels:
                raise DocumentTooLargeError("The image exceeds the configured pixel limit.")
            probe.verify()
        with Image.open(source_path) as image:
            normalized = ImageOps.exif_transpose(image).convert("RGB")
    except (InvalidFileError, DocumentTooLargeError):
        raise
    except Exception as exc:
        raise InvalidFileError("The image could not be decoded.") from exc
    page = _store_page(
        normalized,
        0,
        pages_dir,
        float(normalized.width),
        float(normalized.height),
        None,
        options,
        settings,
    )
    return PreparedDocument(media_type=media_type, pages=[page])


def _prepare_pdf(
    source_path: Path,
    pages_dir: Path,
    options: dict[str, Any],
    settings: Settings,
) -> PreparedDocument:
    try:
        document = pypdfium2.PdfDocument(source_path.read_bytes())
    except Exception as exc:
        raise InvalidFileError("The PDF could not be opened.") from exc
    try:
        if getattr(document, "needs_pass", False):
            raise InvalidFileError("Password-protected PDF files are not supported.")
        page_count = len(document)
        if page_count == 0:
            raise InvalidFileError("The PDF has no pages.")
        if page_count > settings.max_pages:
            raise DocumentTooLargeError(
                f"The PDF has {page_count} pages; the configured limit is {settings.max_pages}."
            )
        pages: list[PreparedPage] = []
        requested_scale = options["render_dpi"] / 72.0
        for index in range(page_count):
            page = None
            try:
                page = document[index]
                source_width, source_height = page.get_size()
                if source_width <= 0 or source_height <= 0:
                    raise ValueError("Invalid PDF page dimensions")
                pixel_count = source_width * source_height * requested_scale * requested_scale
                scale = requested_scale
                if pixel_count > settings.max_image_pixels:
                    scale = math.sqrt(
                        settings.max_image_pixels / (source_width * source_height)
                    )
                if max(source_width, source_height) * scale > settings.max_image_edge:
                    scale = settings.max_image_edge / max(source_width, source_height)
                bitmap = page.render(scale=scale, fill_color=(255, 255, 255, 255))
                try:
                    image = bitmap.to_pil()
                finally:
                    bitmap.close()
            except Exception as exc:
                raise PDFRenderError(
                    f"PDF page {index + 1} could not be rendered.",
                    details={"page_index": index, "page_number": index + 1},
                ) from exc
            finally:
                if page is not None:
                    try:
                        page.close()
                    except Exception:
                        pass
            pages.append(
                _store_page(
                    image,
                    index,
                    pages_dir,
                    float(source_width),
                    float(source_height),
                    scale * 72.0,
                    options,
                    settings,
                )
            )
        return PreparedDocument(media_type="application/pdf", pages=pages)
    finally:
        document.close()


def prepare_document(
    source_path: Path,
    task_dir: Path,
    media_type: str,
    options: dict[str, Any],
    settings: Settings,
) -> PreparedDocument:
    pages_dir = task_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    if media_type == "application/pdf":
        return _prepare_pdf(source_path, pages_dir, options, settings)
    if media_type in {"image/png", "image/jpeg"}:
        return _prepare_image(source_path, media_type, pages_dir, options, settings)
    raise InvalidFileError()
