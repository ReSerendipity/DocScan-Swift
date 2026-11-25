from __future__ import annotations

import json
import socket
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from docscan_swift.adapters.base import Block, OCRResult
from docscan_swift.adapters.lighton import LightOnAdapter
from docscan_swift.errors import AdapterError, TaskStateError
from docscan_swift.tasks import TaskManager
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
