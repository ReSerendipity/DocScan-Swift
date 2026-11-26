"""P0：Result 信封、双输出、退出码与首批 service layer 子命令。"""

from __future__ import annotations

import json

import pytest

from docscan_swift.cli import main
from docscan_swift.cli_output import (
    EXIT_NOT_READY,
    EXIT_OK,
    EXIT_RUNTIME_ERROR,
    EXIT_USAGE_ERROR,
    Result,
    begin_json_mode,
    emit,
    end_json_mode,
)
from tests.helpers import make_pdf


def test_result_exit_code_mapping() -> None:
    assert Result.success_result({"ok": True}).exit_code == EXIT_OK
    assert Result.failure("bad", "USAGE_ERROR").exit_code == EXIT_USAGE_ERROR
    assert Result.failure("bad", "MODEL_NOT_READY").exit_code == EXIT_NOT_READY
    assert Result.failure("bad", "RUNTIME_ERROR").exit_code == EXIT_RUNTIME_ERROR


def test_emit_json_is_strict(capsys: pytest.CaptureFixture[str]) -> None:
    code = emit(Result.success_result({"页": 2}, command="inspect"), True)
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["data"] == {"页": 2}
    assert captured.err == ""


def test_begin_json_mode_isolates_import_noise(capsys: pytest.CaptureFixture[str]) -> None:
    begin_json_mode()
    try:
        print("噪音不得进入 stdout")
        code = emit(Result.success_result({"ok": 1}), True)
    finally:
        end_json_mode()
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["data"] == {"ok": 1}
    assert "噪音不得进入 stdout" in captured.err


def test_inspect_json_from_file(tmp_path, capsys: pytest.CaptureFixture[str], monkeypatch) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    pdf = tmp_path / "scan.pdf"
    make_pdf(pdf, [(200, 140, (250, 250, 250)), (140, 200, (240, 240, 240))])
    code = main(["inspect", str(pdf), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["success"] is True
    assert payload["data"]["page_count"] == 2
    assert payload["command"] == "inspect"


def test_json_flag_before_subcommand(tmp_path, capsys: pytest.CaptureFixture[str], monkeypatch) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    png = tmp_path / "page.png"
    from tests.helpers import make_png

    make_png(png)
    assert main(["--json", "inspect", str(png)]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["media_type"] == "image/png"


def test_system_config_redacts_sensitive_fields(
    tmp_path, capsys: pytest.CaptureFixture[str], monkeypatch
) -> None:
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DOCSCAN_LIGHTON_BASE_URL", "http://127.0.0.1:8010/v1?token=secret")
    assert main(["system", "config", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["data"]["lighton_base_url"] == "***REDACTED***"
    assert "secret" not in json.dumps(payload)


def test_empty_input_path_is_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["inspect", "  ", "--json"]) == EXIT_USAGE_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == "USAGE_ERROR"
