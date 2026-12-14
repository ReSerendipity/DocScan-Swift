"""DOC-01/02 回归：有界队列、流式上传、重启恢复与分页。"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docscan_swift.api import create_app
from docscan_swift.errors import QueueFullError
from docscan_swift.tasks import TaskManager
from tests.fakes import FakeAdapter
from tests.helpers import make_png, make_settings


def _wait(manager: TaskManager, task_id: str, timeout: float = 10.0) -> dict:
    """等 done_event（终态落盘后才置位），避免读到尚未持久化的内存终态。"""
    view = manager.wait(task_id, timeout=timeout)
    if view["status"] in {"QUEUED", "RUNNING", "CANCEL_REQUESTED"}:
        raise TimeoutError(task_id)
    return view


def test_tasks_survive_restart_with_sqlite_index(tmp_path: Path):
    settings = make_settings(tmp_path)
    data = make_png(tmp_path / "sample.png")
    manager = TaskManager(settings, {"light": FakeAdapter(), "complex": FakeAdapter()})
    task = manager.create(data, "sample.png", "image/png", "complex")
    assert _wait(manager, task["id"])["status"] == "SUCCEEDED"
    manager.shutdown()

    revived = TaskManager(settings, {"light": FakeAdapter(), "complex": FakeAdapter()})
    try:
        page = revived.list_page()
        assert page["total"] == 1
        assert page["tasks"][0]["id"] == task["id"]
        detail = revived.get(task["id"])
        assert detail["status"] == "SUCCEEDED"
        assert detail["pages"] and detail["result_urls"]
    finally:
        revived.shutdown()


def test_interrupted_task_is_marked_failed_on_restart(tmp_path: Path):
    settings = make_settings(tmp_path)
    manager = TaskManager(settings, {"light": FakeAdapter(), "complex": FakeAdapter()})
    manager.store.upsert(
        {
            "id": "crashed01",
            "status": "RUNNING",
            "progress": {"phase": "ocr", "completed_segments": 1, "total_segments": 4, "percent": 25},
            "source_name": "crashed.png",
            "model": "complex",
            "model_label": "Complex",
            "language_hint": "",
            "render_dpi": 160,
            "segment_long_pages": True,
            "created_at": "2026-12-05T00:00:00Z",
            "started_at": "2026-12-05T00:00:01Z",
            "finished_at": None,
            "pages": [],
            "error": None,
            "result_urls": None,
            "cancel_requested": False,
        }
    )
    manager.shutdown()

    revived = TaskManager(settings, {"light": FakeAdapter(), "complex": FakeAdapter()})
    try:
        detail = revived.get("crashed01")
        assert detail["status"] == "FAILED"
        assert detail["error"]["code"] == "TASK_INTERRUPTED"
    finally:
        revived.shutdown()


def test_queue_is_bounded_and_reports_position(tmp_path: Path):
    entered = threading.Event()
    release = threading.Event()

    def on_call():
        entered.set()
        release.wait(timeout=5)

    settings = make_settings(tmp_path, max_queued_tasks=1)
    manager = TaskManager(
        settings,
        {"light": FakeAdapter(on_call=on_call), "complex": FakeAdapter(on_call=on_call)},
    )
    data = make_png(tmp_path / "sample.png")
    try:
        first = manager.create(data, "one.png", "image/png", "complex")
        assert entered.wait(timeout=5), "第一个任务应进入推理"
        second = manager.create(data, "two.png", "image/png", "complex")
        assert second["queue_position"] == 1
        with pytest.raises(QueueFullError):
            manager.create(data, "three.png", "image/png", "complex")
        release.set()
        assert _wait(manager, first["id"])["status"] == "SUCCEEDED"
        assert _wait(manager, second["id"])["status"] == "SUCCEEDED"
    finally:
        release.set()
        manager.shutdown()


def test_list_page_filters_by_status_and_name(tmp_path: Path):
    settings = make_settings(tmp_path)
    manager = TaskManager(settings, {"light": FakeAdapter(), "complex": FakeAdapter()})
    data = make_png(tmp_path / "sample.png")
    try:
        ids = []
        for name in ("alpha.png", "beta.png", "gamma.png"):
            task = manager.create(data, name, "image/png", "complex")
            ids.append(task["id"])
            _wait(manager, task["id"])

        page = manager.list_page(offset=0, limit=2)
        assert page["total"] == 3 and len(page["tasks"]) == 2
        assert page["next_offset"] == 2

        filtered = manager.list_page(query="beta")
        assert filtered["total"] == 1 and filtered["tasks"][0]["source_name"] == "beta.png"

        assert manager.list_page(status="FAILED")["total"] == 0
        assert manager.list_page(status="SUCCEEDED")["total"] == 3
    finally:
        manager.shutdown()


def test_api_upload_is_spooled_and_cleaned(tmp_path: Path):
    settings = make_settings(tmp_path)
    manager = TaskManager(settings, {"light": FakeAdapter(), "complex": FakeAdapter()})
    app = create_app(settings, manager)
    client = TestClient(app, base_url="http://127.0.0.1")
    data = make_png(tmp_path / "sample.png")
    try:
        response = client.post("/api/inspect", files={"file": ("sample.png", data, "image/png")})
        assert response.status_code == 200
        spool = settings.data_dir / "spool"
        assert list(spool.glob("upload-*.bin")) == [], "预检结束后临时文件必须清理"

        created = client.post(
            "/api/tasks", files={"file": ("sample.png", data, "image/png")}, data={"model": "complex"}
        )
        assert created.status_code == 202, created.text
        assert _wait(manager, created.json()["id"])["status"] == "SUCCEEDED"

        page = client.get("/api/tasks", params={"limit": 1}).json()
        assert page["total"] == 1 and page["limit"] == 1
    finally:
        manager.shutdown()


def test_api_oversize_upload_rejected_without_residue(tmp_path: Path):
    settings = make_settings(tmp_path, max_upload_bytes=32)
    manager = TaskManager(settings, {"light": FakeAdapter(), "complex": FakeAdapter()})
    app = create_app(settings, manager)
    client = TestClient(app, base_url="http://127.0.0.1")
    try:
        response = client.post(
            "/api/tasks",
            files={"file": ("big.png", b"\x89PNG\r\n\x1a\n" + b"x" * 1024, "image/png")},
            data={"model": "complex"},
        )
        assert response.status_code == 413, response.text
        assert list((settings.data_dir / "spool").glob("upload-*.bin")) == []
    finally:
        manager.shutdown()
