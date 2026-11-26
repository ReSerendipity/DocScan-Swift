"""S3：CLI 复用常驻服务、端点契约与降级路径。"""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from urllib.error import HTTPError

from docscan_swift import cli_remote, cli_service
from docscan_swift.adapters.base import OCRResult
from docscan_swift.api import create_app
from docscan_swift.cli import main
from docscan_swift.config import Settings
from docscan_swift.portfile import write_port
from docscan_swift.tasks import TaskManager
from tests.fakes import FakeAdapter
from tests.helpers import make_png


@pytest.fixture
def resident_server(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    settings = Settings(data_dir=tmp_path / "data", port=port)
    adapter = FakeAdapter(result=OCRResult(markdown="# Remote OK"))
    manager = TaskManager(settings, {"complex": adapter, "light": FakeAdapter()})
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings, manager), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            if cli_remote.tasks_list(base) is not None:
                break
        except Exception:
            time.sleep(0.05)
    write_port(port, tmp_path / "data")
    yield base, adapter, settings
    server.should_exit = True
    thread.join(timeout=5)
    manager.shutdown()


def test_remote_roundtrip(resident_server, capsys, tmp_path: Path) -> None:
    base, _adapter, _settings = resident_server
    source = tmp_path / "page.png"
    make_png(source)
    output = tmp_path / "remote-output"

    assert main(["inspect", str(source), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["page_count"] == 1

    assert main([
        "tasks", "submit", str(source), "--model", "complex", "-o", str(output), "--json"
    ]) == 0
    payload = json.loads(capsys.readouterr().out)["data"]
    assert payload["mode"] == "remote"
    assert payload["status"] == "SUCCEEDED"
    assert (output / f"{payload['id']}.md").is_file()

    assert main(["tasks", "get", payload["id"], "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["id"] == payload["id"]

    assert main(["pages", "image", payload["id"], "0", "-o", str(output), "--json"]) == 0
    assert Path(json.loads(capsys.readouterr().out)["data"]["path"]).is_file()

    assert main(["download", payload["id"], "markdown", "-o", str(output), "--json"]) == 0
    assert "Remote OK" in Path(json.loads(capsys.readouterr().out)["data"]["path"]).read_text(encoding="utf-8")


def test_no_remote_forces_direct(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    source = tmp_path / "page.png"
    make_png(source)

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("--no-remote 不应探测服务")

    monkeypatch.setattr(cli_service, "discover_server_url", _forbidden)
    assert main(["inspect", str(source), "--no-remote", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["source_name"] == "page.png"


def test_remote_failure_falls_back_to_local(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli_service, "build_adapters", lambda settings: {
        "complex": FakeAdapter(), "light": FakeAdapter()
    })
    source = tmp_path / "page.png"
    make_png(source)
    view = cli_service.submit_task_sync({"file": str(source), "model": "complex", "wait": True})

    monkeypatch.setattr(cli_service, "discover_server_url", lambda **_kwargs: "http://127.0.0.1:1")
    monkeypatch.setattr(
        cli_remote, "tasks_get", lambda *_args, **_kwargs: (_ for _ in ()).throw(
            cli_remote.RemoteUnavailable("boom")
        )
    )
    assert main(["tasks", "get", view["id"], "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["id"] == view["id"]


class _FakeResponse:
    status = 200

    def __init__(self, body: bytes, content_type: str = "application/json") -> None:
        self._body = body
        self.headers = {"Content-Type": content_type}

    def read(self, _size: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> bool:
        return False


@pytest.mark.parametrize(
    "fake_body,content_type",
    [
        (b"{}", "text/html"),
        (b"not-json", "application/json"),
        (b'{"version":"9.9.9"}', "application/json"),
        (b'{"error":{"message":"denied"}}', "application/json"),
    ],
)
def test_remote_contract_failures_raise(monkeypatch, fake_body: bytes, content_type: str) -> None:
    monkeypatch.setattr(
        cli_remote, "urlopen", lambda *_args, **_kwargs: _FakeResponse(fake_body, content_type)
    )
    with pytest.raises(cli_remote.RemoteUnavailable):
        cli_remote.tasks_get("http://127.0.0.1:9", "abc")


def test_remote_http_errors_raise(monkeypatch) -> None:
    def _raise(*_args, **_kwargs):
        raise HTTPError("http://127.0.0.1:9", 403, "Forbidden", {}, None)

    monkeypatch.setattr(cli_remote, "urlopen", _raise)
    with pytest.raises(cli_remote.RemoteUnavailable):
        cli_remote.tasks_get("http://127.0.0.1:9", "abc")
