from __future__ import annotations

from pathlib import Path

import pypdfium2
import pytest

from docscan_swift.documents import inspect_document, prepare_document, sniff_media_type
from docscan_swift.errors import DocumentTooLargeError, InvalidFileError, PDFRenderError
from tests.helpers import make_pdf, make_png, make_settings


def test_png_is_validated_by_signature_not_extension(tmp_path: Path):
    source = tmp_path / "misleading.pdf"
    data = make_png(source, (100, 50), (20, 30, 40))
    assert sniff_media_type(data) == "image/png"
    settings = make_settings(tmp_path)
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    prepared = prepare_document(source, task_dir, "image/png", {
        "language_hint": "",
        "render_dpi": 160,
        "segment_long_pages": True,
    }, settings)
    assert len(prepared.pages) == 1
    assert (prepared.pages[0].width, prepared.pages[0].height) == (100, 50)
    assert prepared.pages[0].segments[0].image_path.is_file()


def test_invalid_file_signature_is_rejected():
    with pytest.raises(InvalidFileError):
        sniff_media_type(b"not an image or pdf")


def test_image_pixel_limit_is_enforced_before_decode(tmp_path: Path):
    source = tmp_path / "large.png"
    make_png(source, (100, 100))
    settings = make_settings(tmp_path, max_image_pixels=1000)
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    with pytest.raises(DocumentTooLargeError):
        prepare_document(source, task_dir, "image/png", {
            "language_hint": "",
            "render_dpi": 160,
            "segment_long_pages": True,
        }, settings)


def test_two_page_pdf_renders_every_page_in_order(two_page_pdf, tmp_path: Path):
    source = two_page_pdf["path"]
    settings = make_settings(tmp_path)
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    prepared = prepare_document(source, task_dir, "application/pdf", {
        "language_hint": "",
        "render_dpi": 72,
        "segment_long_pages": True,
    }, settings)
    assert len(prepared.pages) == 2
    assert [page.index for page in prepared.pages] == [0, 1]
    assert [page.image_path.name for page in prepared.pages] == ["page-0001.png", "page-0002.png"]
    for page, size in zip(prepared.pages, two_page_pdf["sizes"]):
        assert (page.width, page.height) == size
        assert (round(page.source_width), round(page.source_height)) == size
        assert page.effective_dpi == pytest.approx(72.0)
        assert page.image_path.is_file()
        assert page.image_path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_inspect_reports_pdf_pages_without_rendering(two_page_pdf, tmp_path: Path):
    settings = make_settings(tmp_path)
    info = inspect_document(two_page_pdf["data"], settings)
    assert info["media_type"] == "application/pdf"
    assert info["page_count"] == 2
    assert info["pages_truncated"] is False
    assert info["within_page_limit"] is True
    assert [
        (page["page_number"], page["width"], page["height"]) for page in info["pages"]
    ] == [(1, 240.0, 160.0), (2, 160.0, 240.0)]
    assert not (tmp_path / "pages").exists()


def test_inspect_flags_page_limit_without_failing(two_page_pdf, tmp_path: Path):
    info = inspect_document(two_page_pdf["data"], make_settings(tmp_path, max_pages=1))
    assert info["page_count"] == 2
    assert info["max_pages"] == 1
    assert info["within_page_limit"] is False


def test_inspect_reports_single_image_dimensions(tmp_path: Path):
    data = make_png(tmp_path / "single.png", (120, 80))
    info = inspect_document(data, make_settings(tmp_path))
    assert info["media_type"] == "image/png"
    assert info["page_count"] == 1
    assert info["pages"] == [{"page_index": 0, "page_number": 1, "width": 120, "height": 80}]


def test_pdf_pages_render_and_blank_page_is_detected(tmp_path: Path):
    source = tmp_path / "scan.pdf"
    make_pdf(source, [(80, 60, (255, 255, 255)), (80, 60, (0, 0, 0))])
    settings = make_settings(tmp_path)
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    prepared = prepare_document(source, task_dir, "application/pdf", {
        "language_hint": "中文",
        "render_dpi": 120,
        "segment_long_pages": True,
    }, settings)
    assert [page.index for page in prepared.pages] == [0, 1]
    assert prepared.pages[0].is_blank is True
    assert prepared.pages[1].is_blank is False
    assert all(page.image_path.is_file() for page in prepared.pages)


def test_pdf_page_limit_is_enforced(tmp_path: Path):
    source = tmp_path / "two.pdf"
    make_pdf(source, [(40, 40, (255, 255, 255)), (40, 40, (255, 255, 255))])
    settings = make_settings(tmp_path, max_pages=1)
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    with pytest.raises(DocumentTooLargeError):
        prepare_document(source, task_dir, "application/pdf", {
            "language_hint": "",
            "render_dpi": 120,
            "segment_long_pages": True,
        }, settings)


def test_pdf_render_failure_reports_page_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    class BrokenPage:
        def get_size(self):
            return (100.0, 100.0)

        def render(self, **kwargs):
            raise RuntimeError("renderer failed")

        def close(self):
            pass

    class BrokenDocument:
        needs_pass = False

        def __len__(self):
            return 1

        def __getitem__(self, index):
            return BrokenPage()

        def close(self):
            pass

    monkeypatch.setattr(pypdfium2, "PdfDocument", lambda data: BrokenDocument())
    source = tmp_path / "broken.pdf"
    source.write_bytes(b"%PDF-1.7\n")
    settings = make_settings(tmp_path)
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    with pytest.raises(PDFRenderError) as captured:
        prepare_document(source, task_dir, "application/pdf", {
            "language_hint": "",
            "render_dpi": 120,
            "segment_long_pages": True,
        }, settings)
    assert captured.value.details == {"page_index": 0, "page_number": 1}


def test_long_page_segmentation_has_overlap_and_full_coverage(tmp_path: Path):
    source = tmp_path / "long.png"
    make_png(source, (100, 500), (255, 255, 255))
    settings = make_settings(tmp_path, segment_height=200, segment_overlap=50)
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    prepared = prepare_document(source, task_dir, "image/png", {
        "language_hint": "",
        "render_dpi": 160,
        "segment_long_pages": True,
    }, settings)
    segments = prepared.pages[0].segments
    assert [(segment.y0, segment.y1) for segment in segments] == [
        (0, 200), (150, 350), (300, 500)
    ]
    assert segments[0].y0 == 0 and segments[-1].y1 == 500
    assert segments[1].y0 < segments[0].y1
    assert segments[2].y0 < segments[1].y1
    assert all(segment.image_path.is_file() for segment in segments)


def test_disabling_segmentation_keeps_one_full_page(tmp_path: Path):
    source = tmp_path / "long.png"
    make_png(source, (100, 500))
    settings = make_settings(tmp_path, segment_height=200, segment_overlap=20)
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    prepared = prepare_document(source, task_dir, "image/png", {
        "language_hint": "",
        "render_dpi": 160,
        "segment_long_pages": False,
    }, settings)
    assert len(prepared.pages[0].segments) == 1
    assert prepared.pages[0].segments[0].height == 500
