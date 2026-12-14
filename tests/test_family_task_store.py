from __future__ import annotations

from fastapi.testclient import TestClient

from docscan_swift.api import create_app
from docscan_swift.tasks import TaskManager
from tests.fakes import FakeAdapter
from tests.helpers import make_settings


def test_tasks_endpoint_exposes_common_items(tmp_path):
    settings = make_settings(tmp_path)
    manager = TaskManager(settings, {"light": FakeAdapter(), "complex": FakeAdapter()})
    client = TestClient(create_app(settings, manager), base_url="http://127.0.0.1")
    response = client.get("/api/tasks?offset=0&limit=1")
    assert response.status_code == 200
    payload = response.json()
    assert {"tasks", "items", "total", "offset", "limit"} <= set(payload)
    assert payload["offset"] == 0
    assert payload["limit"] == 1
