from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docscan_swift.adapters.base import Block, OCRResult
from docscan_swift.api import create_app
from docscan_swift.errors import AdapterError
from docscan_swift.tasks import TaskManager
from tests.fakes import FakeAdapter
from tests.helpers import make_png, make_settings


def make_client(tmp_path: Path, adapter: FakeAdapter):
    settings = make_settings(tmp_path)
    manager = TaskManager(settings, {"light": adapter, "complex": adapter})
    app = create_app(settings, manager)
    client = TestClient(app, base_url="http://127.0.0.1")
    return client, manager


def test_inspect_previews_pages_without_creating_task(tmp_path: Path, two_page_pdf):
    adapter = FakeAdapter()
    client, manager = make_client(tmp_path, adapter)
    try:
        data = make_png(tmp_path / "one.png")
        response = client.post("/api/inspect", files={"file": ("one.png", data, "image/png")})
        assert response.status_code == 200
        assert response.json()["media_type"] == "image/png"
        assert response.json()["page_count"] == 1
        response = client.post(
            "/api/inspect",
            files={"file": ("two.pdf", two_page_pdf["data"], "application/pdf")},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["page_count"] == 2
        assert [page["page_number"] for page in payload["pages"]] == [1, 2]
        assert payload["within_page_limit"] is True
        assert client.get("/api/tasks").json()["tasks"] == []
        assert adapter.calls == 0
        response = client.post("/api/inspect", files={"file": ("bad.pdf", b"broken", "application/pdf")})
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "INVALID_FILE"
    finally:
        manager.shutdown()


def test_cancel_running_task_via_api(tmp_path: Path):
    entered = threading.Event()
    release = threading.Event()

    def on_call():
        entered.set()
        release.wait(timeout=5)

    client, manager = make_client(tmp_path, FakeAdapter(on_call=on_call))
    try:
        data = make_png(tmp_path / "sample.png")
        task = client.post(
            "/api/tasks", files={"file": ("sample.png", data, "image/png")},
            data={"model": "complex"},
        ).json()
        assert entered.wait(timeout=2)
        assert client.get(f"/api/tasks/{task['id']}").json()["status"] == "RUNNING"
        cancelled = client.post(f"/api/tasks/{task['id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "CANCEL_REQUESTED"
        assert cancelled.json()["cancel_requested"] is True
        again = client.post(f"/api/tasks/{task['id']}/cancel")
        assert again.status_code == 200
        assert again.json()["status"] == "CANCEL_REQUESTED"
        release.set()
        done = manager.wait(task["id"])
        assert done["status"] == "CANCELLED"
        assert done["error"]["code"] == "TASK_CANCELLED"
        assert client.get(f"/api/tasks/{task['id']}").json()["status"] == "CANCELLED"
        assert client.get(f"/api/tasks/{task['id']}/download/markdown").status_code == 404
    finally:
        release.set()
        manager.shutdown()


def test_retry_failed_task_and_reject_duplicate_and_active(tmp_path: Path):
    adapter = FakeAdapter(error=AdapterError("temporary"))
    client, manager = make_client(tmp_path, adapter)
    try:
        data = make_png(tmp_path / "sample.png")
        first = client.post(
            "/api/tasks", files={"file": ("sample.png", data, "image/png")},
            data={"model": "complex"},
        ).json()
        assert manager.wait(first["id"])["status"] == "FAILED"
        adapter.error = None
        adapter.result = OCRResult(markdown="recovered")
        retry = client.post(f"/api/tasks/{first['id']}/retry")
        assert retry.status_code == 202
        child = retry.json()
        assert child["attempt"] == 2 and child["retry_of"] == first["id"]
        duplicate = client.post(f"/api/tasks/{first['id']}/retry")
        assert duplicate.status_code == 400
        assert duplicate.json()["error"]["code"] == "INVALID_TASK_STATE"
        assert manager.wait(child["id"])["status"] == "SUCCEEDED"
        tasks = client.get("/api/tasks").json()["tasks"]
        assert len(tasks) == 2
    finally:
        manager.shutdown()


def test_retry_rejected_while_task_is_active(tmp_path: Path):
    entered = threading.Event()
    release = threading.Event()

    def on_call():
        entered.set()
        release.wait(timeout=5)

    client, manager = make_client(tmp_path, FakeAdapter(on_call=on_call))
    try:
        data = make_png(tmp_path / "sample.png")
        task = client.post(
            "/api/tasks", files={"file": ("sample.png", data, "image/png")},
            data={"model": "complex"},
        ).json()
        assert entered.wait(timeout=2)
        response = client.post(f"/api/tasks/{task['id']}/retry")
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "INVALID_TASK_STATE"
        release.set()
        assert manager.wait(task["id"])["status"] == "SUCCEEDED"
    finally:
        release.set()
        manager.shutdown()


def test_health_root_and_model_manifest(tmp_path: Path):
    client, manager = make_client(tmp_path, FakeAdapter(ready=False))
    try:
        assert client.get("/api/health").json() == {
            "status": "ok", "bind": "127.0.0.1", "weights_included": False
        }
        assert "DocScan" in client.get("/").text
        assert client.get("/static/app.js").status_code == 200
        models = client.get("/api/models").json()
        assert models["default_model"] == "complex"
        assert [model["readiness_status"] for model in models["models"]] == ["NOT_READY", "NOT_READY"]
        assert all(model["weight_license"] == "Apache-2.0" for model in models["models"])
    finally:
        manager.shutdown()


def test_invalid_upload_is_rejected_before_task_creation(tmp_path: Path):
    client, manager = make_client(tmp_path, FakeAdapter())
    try:
        response = client.post("/api/tasks", files={"file": ("fake.png", b"not-image", "image/png")}, data={"model": "complex"})
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "INVALID_FILE"
        assert client.get("/api/tasks").json()["tasks"] == []
    finally:
        manager.shutdown()


def test_not_ready_task_exposes_preview_but_no_result(tmp_path: Path):
    client, manager = make_client(tmp_path, FakeAdapter(ready=False, detail="weights absent"))
    try:
        data = make_png(tmp_path / "sample.png")
        response = client.post("/api/tasks", files={"file": ("sample.png", data, "image/png")}, data={"model": "complex"})
        assert response.status_code == 202
        task_id = response.json()["id"]
        done = manager.wait(task_id)
        assert done["status"] == "NOT_READY"
        assert client.get(f"/api/tasks/{task_id}").json()["error"]["message"] == "weights absent"
        image = client.get(f"/api/tasks/{task_id}/pages/0/image")
        assert image.status_code == 200 and image.headers["content-type"].startswith("image/png")
        assert client.get(f"/api/tasks/{task_id}/download/markdown").status_code == 404
    finally:
        manager.shutdown()


def test_successful_task_downloads_markdown_and_json(tmp_path: Path):
    adapter = FakeAdapter(result=OCRResult(
        markdown="# Result",
        blocks=[Block(label="text", content="Result", bbox=[0, 0, 120, 80], order=0)],
    ))
    client, manager = make_client(tmp_path, adapter)
    try:
        data = make_png(tmp_path / "sample.png")
        response = client.post("/api/tasks", files={"file": ("sample.png", data, "image/png")}, data={"model": "light", "dpi": "160", "segment": "true"})
        task_id = response.json()["id"]
        assert manager.wait(task_id)["status"] == "SUCCEEDED"
        markdown = client.get(f"/api/tasks/{task_id}/download/markdown")
        assert markdown.status_code == 200
        assert markdown.text.endswith("# Result")
        assert "<!-- Page 1 -->" in markdown.text
        assert "attachment" in markdown.headers["content-disposition"]
        json_response = client.get(f"/api/tasks/{task_id}/download/json")
        assert json_response.status_code == 200
        assert json_response.json()["document"]["pages"][0]["blocks"][0]["content"] == "Result"
    finally:
        manager.shutdown()


def test_cross_origin_write_and_unknown_model_are_rejected(tmp_path: Path):
    client, manager = make_client(tmp_path, FakeAdapter())
    try:
        data = make_png(tmp_path / "sample.png")
        response = client.post(
            "/api/tasks",
            files={"file": ("sample.png", data, "image/png")},
            data={"model": "complex"},
            headers={"Origin": "https://example.com"},
        )
        assert response.status_code == 403
        response = client.post("/api/tasks", files={"file": ("sample.png", data, "image/png")}, data={"model": "unknown"})
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "INVALID_REQUEST"
    finally:
        manager.shutdown()


def test_untrusted_host_is_rejected(tmp_path: Path):
    client, manager = make_client(tmp_path, FakeAdapter())
    try:
        response = client.get("/api/tasks", headers={"Host": "attacker.invalid"})
        assert response.status_code == 400
        assert client.get("/api/tasks", headers={"Host": "127.0.0.1:8765"}).status_code == 200
    finally:
        manager.shutdown()


def test_unknown_task_returns_structured_404(tmp_path: Path):
    client, manager = make_client(tmp_path, FakeAdapter())
    try:
        response = client.get("/api/tasks/does-not-exist")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "TASK_NOT_FOUND"
    finally:
        manager.shutdown()

def test_local_security_baseline(tmp_path: Path):
    adapter = FakeAdapter()
    client, _ = make_client(tmp_path, adapter)
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["service"] == "DocScan-Swift"
    blocked = client.post("/api/__security_probe", headers={"Origin": "http://evil.example"})
    assert blocked.status_code == 403
