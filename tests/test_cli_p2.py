"""P2：数据类子命令、batch resume 与 CLI logging。"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from docscan_swift import cli_service
from docscan_swift.adapters.base import OCRResult
from docscan_swift.cli import main
from docscan_swift.cli_output import EXIT_USAGE_ERROR
from docscan_swift.errors import AdapterError
from tests.fakes import FakeAdapter
from tests.helpers import make_png


def test_models_show_and_unknown_id(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    assert main(["models", "show", "complex", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["data"]["id"] == "complex"
    assert payload["data"]["readiness_status"] in {"READY", "NOT_READY"}

    assert main(["models", "show", "bogus", "--json"]) == EXIT_USAGE_ERROR
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "USAGE_ERROR"


def test_engines_list_keeps_boundary_explicit(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    assert main(["engines", "list", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)["data"]
    kinds = {item["id"]: item["kind"] for item in payload["engines"]}
    assert kinds == {"light": "external-loopback-vllm", "complex": "local-paddle"}
    assert all(item["environment_keys"] for item in payload["engines"])


def test_batch_resume_retries_failed_task(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    source = tmp_path / "page.png"
    make_png(source)
    monkeypatch.setattr(
        cli_service, "build_adapters",
        lambda settings: {"complex": FakeAdapter(error=AdapterError("temporary")), "light": FakeAdapter()},
    )
    failed = cli_service.submit_task_sync(
        {"file": str(source), "model": "complex", "wait": True}
    )
    assert failed["status"] == "FAILED"

    monkeypatch.setattr(
        cli_service, "build_adapters",
        lambda settings: {"complex": FakeAdapter(result=OCRResult(markdown="ok")), "light": FakeAdapter()},
    )
    assert main(["batch", "resume", "--limit", "3", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)["data"]
    assert payload["count"] == 1
    assert payload["resumed"][0]["from"] == failed["id"]


def test_verbose_sets_debug_level(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    source = tmp_path / "page.png"
    make_png(source)
    assert main(["inspect", str(source), "--verbose"]) == 0
    assert logging.getLogger().level == logging.DEBUG
    capsys.readouterr()
    logging.getLogger().setLevel(logging.WARNING)
