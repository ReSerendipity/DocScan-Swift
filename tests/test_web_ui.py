from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "docscan_swift" / "web"


def test_workbench_wires_start_cancel_retry_and_page_preview():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for element in (
        'id="fileInput"',
        'id="startButton"',
        'id="cancelButton"',
        'id="retryButton"',
        'id="pageCount"',
        'id="fileInfo"',
    ):
        assert element in html

    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'const activeStatuses = new Set(["QUEUED", "RUNNING", "CANCEL_REQUESTED"]);' in js
    assert 'byId("cancelButton").hidden = !activeStatuses.has(task.status);' in js
    assert 'byId("retryButton").hidden = !["FAILED", "CANCELLED", "NOT_READY"].includes(task.status);' in js
    assert "function hasActiveTask()" in js
    assert "|| hasActiveTask() || overPageLimit;" in js
    assert "if (hasActiveTask() || !state.file || !selectedModelReady()) return;" in js
    assert '"/api/inspect"' in js
    assert "${info.page_count} 页" in js
