"""P4：端口文件、serve 兜底与 system 子命令。"""

from __future__ import annotations

import json
from pathlib import Path

from docscan_swift import cli_service
from docscan_swift.cli import main
from docscan_swift.config import Settings
from docscan_swift.portfile import clear_port, port_path, read_port, write_port


def test_portfile_roundtrip(tmp_path: Path) -> None:
    path = write_port(18765, tmp_path)
    assert path == port_path(tmp_path)
    assert read_port(tmp_path) == 18765
    assert path.read_text(encoding="ascii").strip() == "18765"
    clear_port(tmp_path)
    assert read_port(tmp_path) is None


def test_system_health_uses_portfile(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    write_port(18766, tmp_path / "data")

    class FakeResponse:
        status = 200

        def read(self, _size: int) -> bytes:
            return b'{"status": "ok", "bind": "127.0.0.1"}'

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> bool:
            return False

    monkeypatch.setattr(cli_service, "urlopen", lambda *_args, **_kwargs: FakeResponse())
    assert main(["system", "health", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)["data"]
    assert payload["status"] == "ok"
    assert payload["server"] == "http://127.0.0.1:18766"


def test_system_health_unavailable_without_server(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DOCSCAN_CLI_SERVER", raising=False)
    assert main(["system", "health", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)["data"]
    assert payload["status"] == "unavailable"


def test_system_gpu_reports_environment(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    assert main(["system", "gpu", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)["data"]
    assert "available" in payload


def test_serve_writes_portfile_and_starts_app(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        cli_service.uvicorn,
        "run",
        lambda app, **kwargs: captured.update(kwargs),
    )
    assert main(["serve", "--port", "18767", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)["data"]
    assert payload["port"] == 18767
    assert captured["port"] == 18767
    assert read_port(tmp_path / "data") == 18767
    clear_port(tmp_path / "data")


def test_invalid_serve_port_is_usage_error(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    assert main(["serve", "--port", "70000", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "USAGE_ERROR"
