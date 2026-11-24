from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from doculens_lite.adapters.base import Block, OCRResult
from doculens_lite.api import create_app
from doculens_lite.tasks import TaskManager
from tests.fakes import FakeAdapter
from tests.helpers import make_png, make_settings


def make_client(tmp_path: Path, adapter: FakeAdapter):
    settings = make_settings(tmp_path)
    manager = TaskManager(settings, {"light": adapter, "complex": adapter})
    app = create_app(settings, manager)
    client = TestClient(app)
    return client, manager


def test_health_root_and_model_manifest(tmp_path: Path):
    client, manager = make_client(tmp_path, FakeAdapter(ready=False))
    try:
        assert client.get("/api/health").json() == {
            "status": "ok", "bind": "127.0.0.1", "weights_included": False
        }
        assert "DocuLens" in client.get("/").text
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


def test_unknown_task_returns_structured_404(tmp_path: Path):
    client, manager = make_client(tmp_path, FakeAdapter())
    try:
        response = client.get("/api/tasks/does-not-exist")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "TASK_NOT_FOUND"
    finally:
        manager.shutdown()
