"""End-to-end acceptance: real DocScan-Swift service + real PaddleOCR-VL inference.

Starts ``python -m docscan_swift`` with explicit local Paddle model directories,
uploads the sample PNG through ``POST /api/tasks``, waits for the task to reach a
terminal state, downloads the Markdown/JSON results, verifies they are non-empty
and contain the expected Chinese/English/table content, then stops the service.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

PROJECT = Path(__file__).resolve().parent.parent


def wait_health(base: str, timeout: float) -> dict:
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            response = requests.get(f"{base}/api/health", timeout=5)
            if response.ok:
                return response.json()
        except Exception as exc:
            last_error = exc
        time.sleep(2)
    raise RuntimeError(f"service did not become healthy: {last_error}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--layout-dir", required=True)
    parser.add_argument("--vlm-dir", required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--timeout", type=float, default=1800)
    args = parser.parse_args()

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    service_data = output_dir / "service-data"
    base = f"http://127.0.0.1:{args.port}"

    env = os.environ.copy()
    env.update(
        {
            "DOCSCAN_PADDLE_LAYOUT_DIR": str(Path(args.layout_dir).resolve()),
            "DOCSCAN_PADDLE_VLM_DIR": str(Path(args.vlm_dir).resolve()),
            "DOCSCAN_PADDLE_DEVICE": "gpu",
            "DOCSCAN_DATA_DIR": str(service_data),
            "DOCSCAN_MODEL_TIMEOUT_SECONDS": "1200",
            "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True",
            "PYTHONIOENCODING": "utf-8",
        }
    )

    log_path = output_dir / "service.log"
    log_handle = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "docscan_swift", "--port", str(args.port)],
        cwd=str(PROJECT),
        env=env,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
    )

    report: dict = {"service_pid": proc.pid, "base_url": base, "port": args.port}
    exit_code = 1
    try:
        report["health"] = wait_health(base, 90)
        models = requests.get(f"{base}/api/models", timeout=15).json()
        complex_model = next(item for item in models["models"] if item["id"] == "complex")
        report["model_readiness"] = {
            "status": complex_model["readiness_status"],
            "detail": complex_model["readiness_detail"],
            "model_id": complex_model["model_id"],
        }
        if complex_model["readiness_status"] != "READY":
            raise RuntimeError(f"complex model not ready: {complex_model['readiness_detail']}")

        with open(args.image, "rb") as handle:
            response = requests.post(
                f"{base}/api/tasks",
                files={"file": (Path(args.image).name, handle, "image/png")},
                data={"model": "complex", "language": "zh", "dpi": "200", "segment": "false"},
                timeout=60,
            )
        response.raise_for_status()
        task = response.json()
        task_id = task["id"]
        report["task_id"] = task_id
        report["create_response_status"] = response.status_code

        started = time.time()
        while time.time() - started < args.timeout:
            state = requests.get(f"{base}/api/tasks/{task_id}", timeout=15).json()
            if state["status"] in {"SUCCEEDED", "FAILED", "NOT_READY", "CANCELLED"}:
                break
            time.sleep(5)
        report["task_status"] = state["status"]
        report["task_seconds"] = round(time.time() - started, 3)
        report["task_error"] = state.get("error")
        report["task_progress"] = state.get("progress")
        report["page_statuses"] = [page.get("status") for page in state.get("pages", [])]
        report["page_block_counts"] = [len(page.get("blocks", [])) for page in state.get("pages", [])]
        report["page_table_counts"] = [len(page.get("tables", [])) for page in state.get("pages", [])]

        if state["status"] != "SUCCEEDED":
            raise RuntimeError(f"task ended in {state['status']}: {state.get('error')}")

        markdown_response = requests.get(f"{base}/api/tasks/{task_id}/download/markdown", timeout=60)
        json_response = requests.get(f"{base}/api/tasks/{task_id}/download/json", timeout=60)
        markdown_response.raise_for_status()
        json_response.raise_for_status()
        markdown_path = output_dir / "api-result.md"
        json_path = output_dir / "api-result.json"
        markdown_path.write_bytes(markdown_response.content)
        json_path.write_bytes(json_response.content)
        markdown = markdown_response.text
        payload = json_response.json()

        checks = {
            "markdown_nonempty": bool(markdown.strip()),
            "json_nonempty": bool(payload.get("combined_markdown", "").strip()),
            "chinese_title": "智能运维" in markdown,
            "chinese_metric": "设备健康度" in markdown,
            "english_line": "Intelligent" in markdown or "Maintenance" in markdown,
            "table_value": "91.2" in markdown,
            "markdown_bytes": len(markdown_response.content),
            "json_bytes": len(json_response.content),
            "table_blocks": sum(report["page_table_counts"]),
        }
        report["content_checks"] = checks
        report["markdown_excerpt"] = markdown[:400]
        if not all(
            value is True
            for key, value in checks.items()
            if key
            in {
                "markdown_nonempty",
                "json_nonempty",
                "chinese_title",
                "chinese_metric",
                "english_line",
                "table_value",
            }
        ):
            raise RuntimeError("downloaded results failed content verification")
        exit_code = 0
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        print(f"acceptance failed: {report['error']}")
    finally:
        report["exit_code"] = exit_code
        report["service_log"] = str(log_path)
        (output_dir / "api-acceptance.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except Exception:
            proc.terminate()
        log_handle.flush()
        log_handle.close()
    return exit_code


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
