"""P3：模型运维与异常收口。"""

from __future__ import annotations

import json

from docscan_swift import cli_service
from docscan_swift.adapters.base import ModelStatus
from docscan_swift.cli import main
from docscan_swift.cli_output import EXIT_NOT_READY, EXIT_USAGE_ERROR
from tests.fakes import FakeAdapter


def test_model_status(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(
        cli_service, "build_adapters",
        lambda settings: {"light": FakeAdapter(), "complex": FakeAdapter(ready=False, detail="缺权重")},
    )
    assert main(["model", "status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)["data"]
    assert payload["models"][0]["status"] == "READY"
    assert payload["models"][1]["status"] == "NOT_READY"


def test_model_load_with_fake_adapter(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(
        cli_service, "build_adapters", lambda settings: {"complex": FakeAdapter(), "light": FakeAdapter()}
    )
    assert main(["model", "load", "complex", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)["data"]
    assert payload["status"] == "LOADED"
    assert "不跨命令保持" in payload["note"]


def test_model_load_empty_or_not_ready(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(
        cli_service, "build_adapters",
        lambda settings: {"complex": FakeAdapter(ready=False, detail="缺权重"), "light": FakeAdapter()},
    )
    assert main(["model", "load", "", "--json"]) == EXIT_USAGE_ERROR
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "USAGE_ERROR"

    assert main(["model", "load", "complex", "--json"]) == EXIT_NOT_READY
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "MODEL_NOT_READY"


def test_model_status_adapter_exception_is_reported(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))

    class BrokenAdapter(FakeAdapter):
        def status(self) -> ModelStatus:
            raise RuntimeError("boom")

    monkeypatch.setattr(
        cli_service, "build_adapters",
        lambda settings: {"complex": BrokenAdapter(), "light": FakeAdapter()},
    )
    assert main(["model", "status", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == "RUNTIME_ERROR"
    assert "boom" in payload["error"]["message"]
