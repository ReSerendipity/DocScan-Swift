from __future__ import annotations

import json
import socket
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from docscan_swift.adapters.base import Block, OCRResult
from docscan_swift.adapters.lighton import LightOnAdapter
from docscan_swift.errors import AdapterError, TaskStateError
from docscan_swift.tasks import TERMINAL_STATUSES, TaskManager
from tests.fakes import FakeAdapter
from tests.helpers import make_png, make_settings


@pytest.fixture
def manager_factory(tmp_path: Path):
    managers = []

    def create(adapter: FakeAdapter, **overrides):
        manager = TaskManager(make_settings(tmp_path / f"run-{len(managers)}", **overrides), {
            "light": adapter,
            "complex": adapter,
        })
        managers.append(manager)
        return manager

    yield create
    for manager in managers:
        manager.shutdown()


def _disk_status(manager: TaskManager, task_id: str) -> str:
    path = manager.tasks_dir / task_id / "task.json"
    return json.loads(path.read_text(encoding="utf-8"))["status"]


def test_progress_persist_is_throttled_but_keeps_stage_and_terminal_frames():
    record = SimpleNamespace(_last_progress_phase="ocr", _last_progress_at=100.0)
    should = TaskManager._should_persist_progress
    assert should(record, "ocr", 1, 100, 100.2) is False
    assert should(record, "ocr", 2, 100, 101.1) is True
    assert should(record, "writing_results", 2, 100, 100.2) is True
    assert should(record, "ocr", 100, 100, 100.2) is True
    assert should(record, "ocr", 0, 100, 100.2) is True


class _PersistGate:
    """把 TaskManager._persist 换成可阻塞的版本，用来控制终态落盘与 done_event 的先后。"""

    def __init__(self, manager: TaskManager, matches) -> None:
        self.matches = matches
        self.hits = 0
        self.released = threading.Event()
        self._original = manager._persist
        manager._persist = self._persist

    def _persist(self, record) -> None:
        if not self.released.is_set() and self.matches(record):
            self.hits += 1
            self.released.wait(timeout=5)
        self._original(record)

    def wait_for_hits(self, count: int, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while self.hits < count and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.hits >= count


def test_two_page_pdf_task_writes_page_annotations_and_json_pages(
    two_page_pdf, tmp_path: Path, manager_factory
):
    adapter = FakeAdapter(results=[
        OCRResult(markdown="Page one content"),
        OCRResult(markdown="Page two content"),
    ])
    manager = manager_factory(adapter)
    task = manager.create(
        two_page_pdf["data"], "two-page-scan.pdf", "application/pdf", "complex"
    )
    done = manager.wait(task["id"])
    assert done["status"] == "SUCCEEDED"
    assert len(done["pages"]) == 2
    assert adapter.calls == 2
    assert [page["page_number"] for page in done["pages"]] == [1, 2]
    assert all(page["status"] == "SUCCEEDED" for page in done["pages"])
    assert manager.page_path(task["id"], 0).is_file()
    assert manager.page_path(task["id"], 1).is_file()

    markdown = manager.result_path(task["id"], "markdown").read_text(encoding="utf-8")
    assert "<!-- Page 1 -->" in markdown and "<!-- Page 2 -->" in markdown
    assert markdown.index("<!-- Page 1 -->") < markdown.index("<!-- Page 2 -->")
    assert "Page one content" in markdown and "Page two content" in markdown

    payload = json.loads(manager.result_path(task["id"], "json").read_text(encoding="utf-8"))
    assert payload["document"]["page_count"] == 2
    for index, page in enumerate(payload["document"]["pages"]):
        assert page["page_index"] == index
        assert page["page_number"] == index + 1
        assert page["image_url"] == f"/api/tasks/{task['id']}/pages/{index}/image"
        assert (page["source_width"], page["source_height"]) == two_page_pdf["sizes"][index]


def test_light_task_without_vllm_stays_not_ready(tmp_path: Path):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    settings = replace(
        make_settings(tmp_path), lighton_base_url=f"http://127.0.0.1:{port}/v1"
    )
    manager = TaskManager(
        settings, {"light": LightOnAdapter(settings), "complex": FakeAdapter()}
    )
    try:
        task = manager.create(
            make_png(tmp_path / "sample.png"), "sample.png", "image/png", "light"
        )
        done = manager.wait(task["id"])
        assert done["status"] == "NOT_READY"
        assert done["error"]["code"] == "MODEL_NOT_READY"
        assert done["pages"][0]["status"] == "NOT_READY"
        assert done["pages"][0]["markdown"] == ""
        assert manager.page_path(task["id"], 0).is_file()
        assert not (manager.tasks_dir / task["id"] / "result.md").exists()
    finally:
        manager.shutdown()


def test_success_writes_markdown_json_and_structured_table(tmp_path: Path, manager_factory):
    adapter = FakeAdapter(result=OCRResult(
        markdown="# Invoice\n\n| A | B |\n| --- | --- |\n| 1 | 2 |",
        blocks=[Block(
            label="table",
            content="<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>",
            bbox=[0, 0, 100, 80],
            order=0,
        )],
    ))
    manager = manager_factory(adapter)
    data = make_png(tmp_path / "sample.png")
    task = manager.create(data, "sample.png", "image/png", "complex", language_hint="中文")
    done = manager.wait(task["id"])
    assert done["status"] == "SUCCEEDED"
    assert done["progress"]["percent"] == 100
    assert done["pages"][0]["tables"][0]["grid"] == [[0, 1], [2, 3]]
    payload = json.loads(manager.result_path(task["id"], "json").read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.0"
    assert payload["task"]["language_hint"] == "中文"
    assert payload["document"]["page_count"] == 1
    assert "Invoice" in manager.result_path(task["id"], "markdown").read_text(encoding="utf-8")


def test_not_ready_keeps_preview_without_fake_text(tmp_path: Path, manager_factory):
    adapter = FakeAdapter(ready=False, detail="No local weights configured.")
    manager = manager_factory(adapter)
    data = make_png(tmp_path / "sample.png")
    task = manager.create(data, "sample.png", "image/png", "complex")
    done = manager.wait(task["id"])
    assert done["status"] == "NOT_READY"
    assert done["pages"][0]["status"] == "NOT_READY"
    assert done["pages"][0]["markdown"] == ""
    assert manager.page_path(task["id"], 0).is_file()
    assert not (manager.tasks_dir / task["id"] / "result.md").exists()
    assert adapter.calls == 0


def test_empty_result_is_successful_and_honest(tmp_path: Path, manager_factory):
    manager = manager_factory(FakeAdapter(result=OCRResult()))
    data = make_png(tmp_path / "blank.png", color=(255, 255, 255))
    task = manager.create(data, "blank.png", "image/png", "light")
    done = manager.wait(task["id"])
    assert done["status"] == "SUCCEEDED"
    assert done["pages"][0]["status"] == "EMPTY"
    assert manager.result_path(task["id"], "markdown").read_text(encoding="utf-8") == ""


def test_adapter_exception_marks_task_failed(tmp_path: Path, manager_factory):
    manager = manager_factory(FakeAdapter(error=AdapterError("model crashed")))
    data = make_png(tmp_path / "sample.png")
    task = manager.create(data, "sample.png", "image/png", "complex")
    done = manager.wait(task["id"])
    assert done["status"] == "FAILED"
    assert done["error"] == {"code": "MODEL_INFERENCE_FAILED", "message": "model crashed"}


def test_cancel_during_inference_takes_effect_at_next_boundary(tmp_path: Path, manager_factory):
    entered = threading.Event()
    release = threading.Event()

    def on_call():
        entered.set()
        release.wait(timeout=5)

    adapter = FakeAdapter(result=OCRResult(markdown="late"), on_call=on_call)
    manager = manager_factory(adapter)
    data = make_png(tmp_path / "sample.png")
    task = manager.create(data, "sample.png", "image/png", "complex")
    assert entered.wait(timeout=2)
    cancelling = manager.cancel(task["id"])
    assert cancelling["status"] == "CANCEL_REQUESTED"
    release.set()
    done = manager.wait(task["id"])
    assert done["status"] == "CANCELLED"
    assert adapter.calls == 1
    assert not (manager.tasks_dir / task["id"] / "result.md").exists()


def test_retry_creates_new_attempt_from_original_input(tmp_path: Path, manager_factory):
    adapter = FakeAdapter(error=AdapterError("temporary"))
    manager = manager_factory(adapter)
    data = make_png(tmp_path / "sample.png")
    first = manager.create(data, "sample.png", "image/png", "complex")
    assert manager.wait(first["id"])["status"] == "FAILED"
    adapter.error = None
    adapter.result = OCRResult(markdown="recovered")
    second = manager.retry(first["id"])
    done = manager.wait(second["id"])
    assert done["status"] == "SUCCEEDED"
    assert done["attempt"] == 2 and done["retry_of"] == first["id"]
    assert done["pages"][0]["markdown"] == "recovered"
    with pytest.raises(TaskStateError):
        manager.retry(first["id"])
    assert len(manager.list()) == 2


def test_timeout_marks_task_failed(tmp_path: Path, manager_factory):
    manager = manager_factory(FakeAdapter(result=OCRResult(markdown="too late")), task_timeout_seconds=0)
    data = make_png(tmp_path / "sample.png")
    task = manager.create(data, "sample.png", "image/png", "complex")
    done = manager.wait(task["id"])
    assert done["status"] == "FAILED"
    assert done["error"]["code"] == "TASK_TIMEOUT"


def test_pdf_render_failure_is_a_task_failure(tmp_path: Path, manager_factory):
    manager = manager_factory(FakeAdapter())
    source = tmp_path / "broken.pdf"
    source.write_bytes(b"%PDF-1.7\nbroken")
    task = manager.create(source.read_bytes(), "broken.pdf", "application/pdf", "complex")
    done = manager.wait(task["id"])
    assert done["status"] == "FAILED"
    assert done["error"]["code"] == "INVALID_FILE"


def test_failed_task_sets_done_event_only_after_terminal_persist(
    tmp_path: Path, manager_factory
):
    manager = manager_factory(FakeAdapter(error=AdapterError("model crashed")))
    gate = _PersistGate(manager, lambda record: record.status == "FAILED")
    data = make_png(tmp_path / "sample.png")
    task = manager.create(data, "sample.png", "image/png", "complex")
    assert gate.wait_for_hits(1)

    results: list[dict] = []
    waiter = threading.Thread(
        target=lambda: results.append(manager.wait(task["id"], timeout=10.0))
    )
    waiter.start()
    # 终态还没写进 task.json，wait() 不能返回，否则调用方会读到上一次 RUNNING 快照。
    waiter.join(0.2)
    assert waiter.is_alive()
    assert _disk_status(manager, task["id"]) == "RUNNING"

    gate.released.set()
    waiter.join(5.0)
    assert not waiter.is_alive()
    assert results[0]["status"] == "FAILED"
    assert _disk_status(manager, task["id"]) == "FAILED"


def test_cancel_queued_task_sets_done_event_only_after_terminal_persist(
    tmp_path: Path, manager_factory
):
    entered_call = threading.Event()
    release_call = threading.Event()

    def on_call() -> None:
        entered_call.set()
        release_call.wait(timeout=5)

    manager = manager_factory(FakeAdapter(on_call=on_call))
    data = make_png(tmp_path / "sample.png")
    running = manager.create(data, "sample.png", "image/png", "complex")
    assert entered_call.wait(timeout=5)

    queued = manager.create(data, "sample.png", "image/png", "complex")
    assert manager.get(queued["id"])["status"] == "QUEUED"
    gate = _PersistGate(
        manager, lambda record: record.id == queued["id"] and record.status == "CANCELLED"
    )

    cancelled: list[dict] = []
    canceller = threading.Thread(
        target=lambda: cancelled.append(manager.cancel(queued["id"]))
    )
    canceller.start()
    assert gate.wait_for_hits(1)

    results: list[dict] = []
    waiter = threading.Thread(
        target=lambda: results.append(manager.wait(queued["id"], timeout=10.0))
    )
    waiter.start()
    waiter.join(0.2)
    assert waiter.is_alive()
    assert _disk_status(manager, queued["id"]) == "QUEUED"

    gate.released.set()
    canceller.join(5.0)
    waiter.join(5.0)
    assert cancelled[0]["status"] == "CANCELLED"
    assert results[0]["status"] == "CANCELLED"
    assert _disk_status(manager, queued["id"]) == "CANCELLED"

    release_call.set()
    manager.wait(running["id"], timeout=5.0)


def test_cancel_before_pickup_sets_done_event_only_after_terminal_persist(
    tmp_path: Path, manager_factory
):
    entered_call = threading.Event()
    release_call = threading.Event()

    def on_call() -> None:
        entered_call.set()
        release_call.wait(timeout=5)

    manager = manager_factory(FakeAdapter(on_call=on_call))
    data = make_png(tmp_path / "sample.png")
    running = manager.create(data, "sample.png", "image/png", "complex")
    assert entered_call.wait(timeout=5)

    queued = manager.create(data, "sample.png", "image/png", "complex")
    gate = _PersistGate(
        manager, lambda record: record.id == queued["id"] and record.status == "CANCELLED"
    )

    cancelled: list[dict] = []
    canceller = threading.Thread(
        target=lambda: cancelled.append(manager.cancel(queued["id"]))
    )
    canceller.start()
    assert gate.wait_for_hits(1)

    results: list[dict] = []
    waiter = threading.Thread(
        target=lambda: results.append(manager.wait(queued["id"], timeout=10.0))
    )
    waiter.start()

    # worker 空出来后取走这个已取消的任务，进入 _run 的提前取消分支。
    release_call.set()
    assert gate.wait_for_hits(2)
    waiter.join(0.2)
    assert waiter.is_alive()
    assert _disk_status(manager, queued["id"]) == "QUEUED"

    gate.released.set()
    canceller.join(5.0)
    waiter.join(5.0)
    assert not waiter.is_alive()
    assert cancelled[0]["status"] == "CANCELLED"
    assert results[0]["status"] == "CANCELLED"
    assert _disk_status(manager, queued["id"]) == "CANCELLED"
    manager.wait(running["id"], timeout=5.0)


def test_terminal_persist_failure_never_releases_waiters(tmp_path: Path, manager_factory):
    manager = manager_factory(FakeAdapter(error=AdapterError("model crashed")))
    finished = threading.Event()
    original_run = manager._run

    def run(record) -> None:
        try:
            original_run(record)
        finally:
            finished.set()

    manager._run = run

    original_persist = manager._persist

    def failing_persist(record) -> None:
        if record.status in TERMINAL_STATUSES:
            raise OSError("disk full")
        original_persist(record)

    manager._persist = failing_persist

    data = make_png(tmp_path / "sample.png")
    task = manager.create(data, "sample.png", "image/png", "complex")
    assert finished.wait(timeout=5)

    # 终态落盘失败：内存判定 FAILED，但不得置位 done_event，也不得让磁盘出现终态。
    record = manager._tasks[task["id"]]
    assert record.status == "FAILED"
    assert not record.done_event.is_set()
    disk = _disk_status(manager, task["id"])
    assert disk == "RUNNING"
    assert disk not in TERMINAL_STATUSES
