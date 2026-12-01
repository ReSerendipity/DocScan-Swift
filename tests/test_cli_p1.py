"""P1：任务提交、跨进程状态机、页面/结果导出。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from docscan_swift import cli_service
from docscan_swift.adapters.base import Block, OCRResult
from docscan_swift.cli import main
from docscan_swift.cli_output import EXIT_NOT_READY, EXIT_USAGE_ERROR
from docscan_swift.config import Settings
from docscan_swift.tasks import TaskManager
from tests.fakes import FakeAdapter
from tests.helpers import make_png


def _fake_adapters(result: OCRResult | None = None):
    return {
        "light": FakeAdapter(result=result or OCRResult()),
        "complex": FakeAdapter(result=result or OCRResult()),
    }


def test_submit_wait_exports_artifacts(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli_service, "build_adapters", lambda settings: _fake_adapters(
        OCRResult(markdown="你好", blocks=[Block(label="text", content="你好")])
    ))
    source = tmp_path / "page.png"
    make_png(source)
    output = tmp_path / "fixed-output"

    code = main([
        "tasks", "submit", str(source), "--model", "complex", "-o", str(output), "--json"
    ])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["data"]["status"] == "SUCCEEDED"
    assert (output / f"{payload['data']['id']}.md").is_file()
    assert json.loads((output / f"{payload['data']['id']}.docscan.json").read_text(encoding="utf-8"))


def test_successful_task_cannot_be_retried(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli_service, "build_adapters", lambda settings: _fake_adapters(
        OCRResult(markdown="done")
    ))
    source = tmp_path / "page.png"
    make_png(source)
    assert main(["tasks", "submit", str(source), "--model", "complex", "--json"]) == 0
    task_id = json.loads(capsys.readouterr().out)["data"]["id"]

    assert main(["tasks", "retry", task_id, "--json"]) == EXIT_USAGE_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == "INVALID_TASK_STATE"
    assert len(cli_service.tasks_list(settings=cli_service.get_settings())["tasks"]) == 1


def test_tasks_list_get_cancel_retry_are_cross_process(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    gate = threading.Event()
    adapter = FakeAdapter(on_call=lambda: gate.wait(5.0))
    monkeypatch.setattr(
        cli_service, "build_adapters",
        lambda settings: {"complex": adapter, "light": FakeAdapter()},
    )

    def _inline_async(params):
        view = cli_service.submit_task_sync(params)
        return {"submission_id": "inline", "task_id": view["id"], "status": "SUBMITTED"}

    monkeypatch.setattr(cli_service, "submit_task_async", _inline_async)
    source = tmp_path / "page.png"
    make_png(source)

    assert main(["tasks", "submit", str(source), "--no-wait", "--json"]) == 0
    task_id = json.loads(capsys.readouterr().out)["data"]["task_id"]

    assert main(["tasks", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)["data"]["tasks"]
    assert any(item["id"] == task_id for item in listed)

    assert main(["tasks", "cancel", task_id, "--json"]) == 0
    cancelled = json.loads(capsys.readouterr().out)["data"]
    assert cancelled["cancel_requested"] is True
    assert (tmp_path / "data" / "tasks" / task_id / "cancel.flag").is_file()
    gate.set()
    for _ in range(100):
        if cli_service.load_task_view(task_id).get("status") in cli_service.TERMINAL_STATUSES:
            break
        time.sleep(0.05)

    assert main(["tasks", "retry", task_id, "--json"]) == 0
    child = json.loads(capsys.readouterr().out)["data"]
    assert child["retry_of"] == task_id
    assert child["attempt"] == 2


def test_cancel_flag_stops_running_task(tmp_path: Path) -> None:
    settings: Settings = Settings(data_dir=tmp_path / "data")
    gate = threading.Event()
    adapter = FakeAdapter(on_call=lambda: gate.wait(5.0))
    manager = TaskManager(settings, {"complex": adapter})
    source = tmp_path / "page.png"
    make_png(source)

    view = manager.create(source.read_bytes(), "page.png", "image/png", "complex")
    manager.cancel_marker(view["id"]).write_text("cancel\n", encoding="utf-8")
    gate.set()
    result = manager.wait(view["id"], timeout=10.0)
    assert result["status"] == "CANCELLED"
    manager.shutdown()


def test_unknown_model_is_usage_error(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    source = tmp_path / "page.png"
    make_png(source)
    assert main(["tasks", "submit", str(source), "--model", "bogus", "--json"]) == EXIT_USAGE_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == "USAGE_ERROR"
    assert "complex" in payload["error"]["message"]


def test_missing_weights_are_not_ready(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DOCSCAN_PADDLE_LAYOUT_DIR", raising=False)
    monkeypatch.delenv("DOCSCAN_PADDLE_VLM_DIR", raising=False)
    source = tmp_path / "page.png"
    make_png(source)
    code = main(["tasks", "submit", str(source), "--model", "complex", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_NOT_READY
    assert payload["error"]["code"] == "MODEL_NOT_READY"


def test_export_page_image(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli_service, "build_adapters", lambda settings: _fake_adapters())
    source = tmp_path / "page.png"
    make_png(source)
    assert main(["tasks", "submit", str(source), "-o", str(tmp_path / "out"), "--json"]) == 0
    task_id = json.loads(capsys.readouterr().out)["data"]["id"]
    assert main(["pages", "image", task_id, "0", "-o", str(tmp_path / "pages"), "--json"]) == 0
    artifact = json.loads(capsys.readouterr().out)["data"]
    assert Path(artifact["path"]).is_file()


def test_async_worker_spawns_detached_process(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    source = tmp_path / "page.png"
    make_png(source)
    captured: dict[str, object] = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            request = Path(args[-1])
            cli_service._atomic_write_json(
                request.with_name(request.stem + ".result.json"),
                {"task_id": "ab" * 16, "status": "SUBMITTED"},
            )

    monkeypatch.setattr(cli_service.subprocess, "Popen", FakePopen)
    data = cli_service.submit_task_async(
        {"file": str(source), "wait": False, "output_dir": str(tmp_path / "out")}
    )
    assert data["task_id"] == "ab" * 16
    assert "_worker" in captured["args"]
    assert captured["kwargs"]["creationflags"] & 0x8
