"""DOC-04：页级 checkpoint 与重试只补未完成页。"""

from __future__ import annotations

from pathlib import Path

from docscan_swift.adapters.base import OCRResult
from docscan_swift.tasks import TaskManager
from tests.fakes import FakeAdapter
from tests.helpers import make_pdf, make_settings


def _wait(manager: TaskManager, task_id: str, timeout: float = 15.0) -> dict:
    view = manager.wait(task_id, timeout=timeout)
    if view["status"] in {"QUEUED", "RUNNING", "CANCEL_REQUESTED"}:
        raise TimeoutError(task_id)
    return view


def test_retry_reuses_completed_pages_and_reports_page_eta(tmp_path: Path):
    settings = make_settings(tmp_path)
    pdf = make_pdf(
        tmp_path / "three-pages.pdf",
        [(120, 80, (10, 20, 30)), (120, 80, (40, 50, 60)), (120, 80, (70, 80, 90))],
    )
    adapter = FakeAdapter(result=OCRResult(markdown="recognized"))
    def fail_on_second_call() -> None:
        if adapter.calls == 2:
            adapter.error = RuntimeError("simulated page failure")
    adapter.on_call = fail_on_second_call
    manager = TaskManager(settings, {"light": adapter, "complex": adapter})
    try:
        task = manager.create(pdf, "three-pages.pdf", "application/pdf", "complex")
        failed = _wait(manager, task["id"])
        assert failed["status"] == "FAILED"
        assert failed["progress"]["total_pages"] == 3
        assert failed["progress"]["completed_pages"] == 1

        adapter.error = None
        calls_before_retry = adapter.calls
        child = manager.retry(task["id"])
        result = _wait(manager, child["id"])
        assert result["status"] == "SUCCEEDED"
        assert result["retry_of"] == task["id"]
        # 第一页从 checkpoint 复用，重试只对第 2、3 页发起 OCR。
        assert adapter.calls - calls_before_retry == 2
        assert result["progress"]["completed_pages"] == 3
        assert result["progress"]["total_pages"] == 3
        assert result["progress"]["eta_seconds"] == 0
        assert result["pages"][0]["markdown"] == "recognized"
    finally:
        manager.shutdown()
