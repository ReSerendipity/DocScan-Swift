"""DOC-05：1000 条任务下分页/筛选仍应快速返回。"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from docscan_swift.api import create_app
from docscan_swift.task_store import TaskStore
from docscan_swift.tasks import TaskManager
from tests.fakes import FakeAdapter
from tests.helpers import make_settings


def test_task_list_pages_and_filters_at_1000_records(tmp_path):
    settings = make_settings(tmp_path)
    store = TaskStore(settings.data_dir / "tasks.sqlite3")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(1000):
        store.upsert(
            {
                "id": f"doc-{index:04d}",
                "status": "FAILED" if index % 2 else "SUCCEEDED",
                "source_name": f"document-{index:04d}.pdf",
                "model": "light",
                "model_label": "Light",
                "created_at": (base + timedelta(seconds=index)).isoformat(),
                "progress": {"phase": "done", "completed_segments": 1, "total_segments": 1, "percent": 100},
                "pages": [],
            }
        )
    store.close()

    manager = TaskManager(settings, {"light": FakeAdapter(), "complex": FakeAdapter()})
    client = TestClient(create_app(settings, manager), base_url="http://127.0.0.1")

    started = time.perf_counter()
    response = client.get("/api/tasks?offset=0&limit=50")
    elapsed = time.perf_counter() - started
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 1000
    assert len(payload["tasks"]) == 50
    assert elapsed < 1.0

    filtered = client.get("/api/tasks?status=FAILED&limit=20").json()
    assert filtered["total"] == 500
    assert all(item["status"] == "FAILED" for item in filtered["tasks"])

    searched = client.get("/api/tasks?q=document-0999&limit=20").json()
    assert searched["total"] == 1
    assert searched["tasks"][0]["id"] == "doc-0999"
