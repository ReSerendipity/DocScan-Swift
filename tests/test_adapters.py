from __future__ import annotations

import json
import socket
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from docscan_swift.adapters.lighton import LightOnAdapter, validate_loopback_url
from docscan_swift.adapters.paddle import PaddleAdapter
from docscan_swift.errors import AdapterError
from tests.helpers import make_png, make_settings


@pytest.fixture
def lighton_server():
    state = {"mode": "success", "posts": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _json(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if state["mode"] == "redirect":
                self.send_response(302)
                self.send_header("Location", "http://example.invalid/models")
                self.end_headers()
                return
            if state["mode"] == "other_model":
                self._json(200, {"data": [{"id": "other-model"}]})
                return
            self._json(200, {"data": [{"id": "test-model"}]})

        def do_POST(self):
            state["posts"] += 1
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length))
            assert request["model"] == "test-model"
            assert request["messages"][0]["content"][1]["text"] == "grounding"
            if state["mode"] == "redirect_post":
                self.send_response(302)
                self.send_header("Location", "http://example.invalid/chat/completions")
                self.end_headers()
                return
            if state["mode"] == "fail_once" and state["posts"] == 1:
                self._json(500, {"error": "warming up"})
                return
            if state["mode"] == "error":
                self._json(500, {"error": "failed"})
                return
            content = "" if state["mode"] == "empty" else "![text](0,0,1000,1000) Hello"
            self._json(200, {"choices": [{"message": {"content": content}}]})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_lighton_success_empty_and_http_error(tmp_path: Path, lighton_server):
    base_url, state = lighton_server
    settings = replace(make_settings(tmp_path), lighton_base_url=base_url, lighton_model="test-model")
    adapter = LightOnAdapter(settings)
    image = tmp_path / "page.png"
    make_png(image)
    assert adapter.status().status == "READY"
    result = adapter.recognize(image, {})
    assert result.markdown == "Hello"
    assert result.blocks[0].bbox == [0.0, 0.0, 1000.0, 1000.0]
    state["mode"] = "empty"
    assert adapter.recognize(image, {}).markdown == ""
    state["mode"] = "error"
    with pytest.raises(AdapterError) as captured:
        adapter.recognize(image, {})
    assert captured.value.details["http_status"] == 500
    assert "response_excerpt" not in captured.value.details


def test_lighton_redirect_is_rejected(tmp_path: Path, lighton_server):
    base_url, state = lighton_server
    state["mode"] = "redirect"
    settings = replace(make_settings(tmp_path), lighton_base_url=base_url, lighton_model="test-model")
    status = LightOnAdapter(settings).status()
    assert status.status == "NOT_READY"
    assert "Redirects" in status.detail


def test_lighton_retry_after_http_failure_recovers(tmp_path: Path, lighton_server):
    base_url, state = lighton_server
    state["mode"] = "fail_once"
    settings = replace(make_settings(tmp_path), lighton_base_url=base_url, lighton_model="test-model")
    adapter = LightOnAdapter(settings)
    image = tmp_path / "page.png"
    make_png(image)
    assert adapter.status().status == "READY"
    with pytest.raises(AdapterError) as captured:
        adapter.recognize(image, {})
    assert captured.value.details["http_status"] == 500
    assert state["posts"] == 1
    assert adapter.recognize(image, {}).markdown == "Hello"
    assert state["posts"] == 2


def test_lighton_post_redirect_is_rejected(tmp_path: Path, lighton_server):
    base_url, state = lighton_server
    state["mode"] = "redirect_post"
    settings = replace(make_settings(tmp_path), lighton_base_url=base_url, lighton_model="test-model")
    adapter = LightOnAdapter(settings)
    image = tmp_path / "page.png"
    make_png(image)
    with pytest.raises(AdapterError) as captured:
        adapter.recognize(image, {})
    assert "Redirects" in str(captured.value)
    assert state["posts"] == 1


def test_lighton_unstarted_service_is_not_ready(tmp_path: Path):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    settings = replace(
        make_settings(tmp_path), lighton_base_url=f"http://127.0.0.1:{port}/v1"
    )
    adapter = LightOnAdapter(settings)
    status = adapter.status()
    assert status.status == "NOT_READY"
    assert "unavailable" in status.detail.lower()
    image = tmp_path / "page.png"
    make_png(image)
    with pytest.raises(AdapterError):
        adapter.recognize(image, {})


def test_lighton_service_without_configured_model_is_not_ready(tmp_path: Path, lighton_server):
    base_url, state = lighton_server
    state["mode"] = "other_model"
    settings = replace(make_settings(tmp_path), lighton_base_url=base_url, lighton_model="test-model")
    status = LightOnAdapter(settings).status()
    assert status.status == "NOT_READY"
    assert "test-model" in status.detail


def test_lighton_ignores_environment_proxy(tmp_path: Path, lighton_server, monkeypatch):
    base_url, _state = lighton_server
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    settings = replace(make_settings(tmp_path), lighton_base_url=base_url, lighton_model="test-model")
    assert LightOnAdapter(settings).status().status == "READY"


def test_lighton_endpoint_must_be_literal_loopback():
    assert validate_loopback_url("http://127.0.0.1:8010/v1") == "http://127.0.0.1:8010/v1"
    for invalid in (
        "http://example.com/v1",
        "http://localhost:8010/v1",
        "https://127.0.0.1:8010/v1",
        "http://user:pass@127.0.0.1:8010/v1",
        "http://127.0.0.1:8010/v1?token=secret",
    ):
        with pytest.raises(AdapterError):
            validate_loopback_url(invalid)


def test_invalid_lighton_endpoint_is_reported_not_ready(tmp_path: Path):
    settings = replace(make_settings(tmp_path), lighton_base_url="http://example.com/v1")
    adapter = LightOnAdapter(settings)
    assert adapter.status().status == "NOT_READY"
    assert "loopback" in adapter.status().detail


def test_paddle_status_requires_local_models_and_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings = make_settings(tmp_path)
    assert PaddleAdapter(settings).status().status == "NOT_READY"
    layout = tmp_path / "layout"
    vlm = tmp_path / "vlm"
    layout.mkdir()
    vlm.mkdir()
    (layout / "inference.pdmodel").write_bytes(b"fixture")
    (vlm / "model.safetensors").write_bytes(b"fixture")
    settings = replace(settings, paddle_layout_dir=layout, paddle_vlm_dir=vlm)
    monkeypatch.setattr("docscan_swift.adapters.paddle.importlib.util.find_spec", lambda name: object())
    assert PaddleAdapter(settings).status().status == "READY"


def test_paddle_official_result_files_are_parsed(tmp_path: Path):
    class FakeResult:
        def save_to_json(self, save_path):
            payload = {
                "input_path": "page.png",
                "page_index": None,
                "parsing_res_list": [
                    {
                        "block_bbox": [1, 2, 30, 40],
                        "block_label": "table",
                        "block_content": "<table><tr><td>A</td><td>B</td></tr></table>",
                        "block_id": 7,
                        "block_order": 0,
                    }
                ],
            }
            (Path(save_path) / "page_res.json").write_text(json.dumps(payload), encoding="utf-8")

        def save_to_markdown(self, save_path):
            (Path(save_path) / "page.md").write_text("| A | B |\n| --- | --- |\n| 1 | 2 |", encoding="utf-8")

    settings = make_settings(tmp_path)
    result = PaddleAdapter(settings)._read_result(FakeResult())
    assert result.coordinate_space == "pixel"
    assert result.blocks[0].bbox == [1.0, 2.0, 30.0, 40.0]
    assert result.blocks[0].block_id == "7"
    assert "<table>" in result.blocks[0].content
    assert "| A | B |" in result.markdown
