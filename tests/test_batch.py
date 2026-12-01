from __future__ import annotations

import json
from pathlib import Path

import pytest

from docscan_swift.adapters.base import Block, OCRResult
from docscan_swift.batch import run_batch
from docscan_swift.cli import main
from docscan_swift.errors import AdapterError
from tests.fakes import FakeAdapter
from tests.helpers import make_png, make_settings


class FlakyAdapter(FakeAdapter):
    def recognize(self, image_path: Path, options: dict):
        self.calls += 1
        if self.calls == 2:
            raise AdapterError("temporary failure")
        return OCRResult(markdown=f"document-{self.calls}")


def _run(adapter: FakeAdapter, tmp_path: Path, inputs: list[Path], manifest: Path):
    return run_batch(
        [str(path) for path in inputs],
        manifest_path=str(manifest),
        output_dir=str(tmp_path / "out"),
        model="complex",
        settings=make_settings(tmp_path),
        adapters={"complex": adapter, "light": adapter},
    )


def test_batch_resume_skips_completed_and_retries_failed(tmp_path: Path):
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    make_png(first)
    make_png(second, color=(20, 30, 41))
    adapter = FlakyAdapter()
    manifest = tmp_path / "batch.json"

    initial = _run(adapter, tmp_path, [first, second], manifest)
    assert initial["status"] == "FAILED"
    assert initial["counts"] == {
        "succeeded": 1, "skipped": 0, "failed": 1, "cancelled": 0, "not_ready": 0
    }
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert [entry["status"] for entry in payload["entries"]] == ["SUCCEEDED", "FAILED"]
    first_artifacts = payload["entries"][0]["artifacts"]

    resumed = _run(adapter, tmp_path, [first, second], manifest)
    assert resumed["status"] == "SUCCEEDED"
    assert resumed["counts"]["skipped"] == 1
    assert resumed["counts"]["succeeded"] == 1
    assert adapter.calls == 3
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert [entry["attempts"] for entry in payload["entries"]] == [1, 2]
    assert payload["entries"][0]["artifacts"] == first_artifacts


def test_batch_adopts_succeeded_task_left_running_in_manifest(tmp_path: Path):
    source = tmp_path / "page.png"
    make_png(source)
    adapter = FakeAdapter(result=OCRResult(markdown="done"))
    manifest = tmp_path / "batch.json"
    assert _run(adapter, tmp_path, [source], manifest)["status"] == "SUCCEEDED"

    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["entries"][0]["status"] = "RUNNING"
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    resumed = _run(adapter, tmp_path, [source], manifest)
    assert resumed["counts"]["skipped"] == 1
    assert adapter.calls == 1


def test_batch_reprocesses_changed_input_and_keeps_old_entry(tmp_path: Path):
    source = tmp_path / "page.png"
    make_png(source)
    adapter = FakeAdapter(result=OCRResult(markdown="done"))
    manifest = tmp_path / "batch.json"
    _run(adapter, tmp_path, [source], manifest)
    make_png(source, color=(30, 40, 50))

    resumed = _run(adapter, tmp_path, [source], manifest)
    assert resumed["counts"]["succeeded"] == 1
    assert resumed["total_entries"] == 2
    assert adapter.calls == 2


def test_batch_records_invalid_input_and_continues(tmp_path: Path):
    bad = tmp_path / "bad.pdf"
    good = tmp_path / "good.png"
    bad.write_bytes(b"not a document")
    make_png(good)
    adapter = FakeAdapter(result=OCRResult(markdown="done"))
    manifest = tmp_path / "batch.json"

    result = _run(adapter, tmp_path, [bad, good], manifest)
    assert result["status"] == "FAILED"
    assert result["counts"]["failed"] == 1
    assert result["counts"]["succeeded"] == 1
    entries = json.loads(manifest.read_text(encoding="utf-8"))["entries"]
    assert entries[0]["error"]["code"] == "INVALID_FILE"
    assert entries[1]["status"] == "SUCCEEDED"


def test_batch_not_ready_stops_without_fake_output(tmp_path: Path):
    source = tmp_path / "page.png"
    make_png(source)
    adapter = FakeAdapter(ready=False, detail="weights absent")
    manifest = tmp_path / "batch.json"

    result = _run(adapter, tmp_path, [source], manifest)
    assert result["status"] == "NOT_READY"
    assert adapter.calls == 0
    entry = json.loads(manifest.read_text(encoding="utf-8"))["entries"][0]
    assert entry["status"] == "NOT_READY"
    assert "artifacts" not in entry


def test_batch_cli_emits_machine_readable_summary(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("DOCSCAN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(
        "docscan_swift.batch.build_adapters",
        lambda settings: {"complex": FakeAdapter(result=OCRResult(markdown="done")), "light": FakeAdapter()},
    )
    source = tmp_path / "page.png"
    make_png(source)
    manifest = tmp_path / "batch.json"
    output = tmp_path / "out"

    code = main([
        "batch", "run", str(source), "--manifest", str(manifest),
        "--output-dir", str(output), "--model", "complex", "--json",
    ])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["data"]["status"] == "SUCCEEDED"
    assert payload["data"]["counts"]["succeeded"] == 1
    assert len(list(output.glob("*.md"))) == 1
    assert len(list(output.glob("*.docscan.json"))) == 1


def test_batch_preserves_layout_order_formula_and_table(tmp_path: Path):
    source = tmp_path / "layout.png"
    make_png(source)
    result = OCRResult(
        markdown="# 标题\n\n$E=mc^2$\n\n| A | B |\n| --- | --- |\n| 1 | 2 |",
        blocks=[
            Block(label="title", content="# 标题", order=0),
            Block(label="formula", content="$E=mc^2$", order=1),
            Block(
                label="table",
                content="<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>",
                order=2,
            ),
        ],
    )
    adapter = FakeAdapter(result=result)
    manifest = tmp_path / "batch.json"
    summary = _run(adapter, tmp_path, [source], manifest)
    assert summary["status"] == "SUCCEEDED"
    entry = json.loads(manifest.read_text(encoding="utf-8"))["entries"][0]
    payload = json.loads(Path(entry["artifacts"]["json"]["path"]).read_text(encoding="utf-8"))
    page = payload["document"]["pages"][0]
    assert [block["label"] for block in page["blocks"]] == ["title", "formula", "table"]
    assert page["blocks"][1]["content"] == "$E=mc^2$"
    assert page["tables"][0]["grid"] == [[0, 1], [2, 3]]
    assert Path(entry["artifacts"]["markdown"]["path"]).read_text(encoding="utf-8").index("$E=mc^2$") < (
        Path(entry["artifacts"]["markdown"]["path"]).read_text(encoding="utf-8").index("| A | B |")
    )


def test_batch_manifest_rejects_changed_options(tmp_path: Path):
    source = tmp_path / "page.png"
    make_png(source)
    adapter = FakeAdapter(result=OCRResult(markdown="done"))
    manifest = tmp_path / "batch.json"
    _run(adapter, tmp_path, [source], manifest)

    with pytest.raises(ValueError, match="不同的引擎或处理参数"):
        run_batch(
            [str(source)], manifest_path=str(manifest), output_dir=str(tmp_path / "out"),
            model="complex", settings=make_settings(tmp_path),
            adapters={"complex": adapter, "light": adapter}, render_dpi=200,
        )
