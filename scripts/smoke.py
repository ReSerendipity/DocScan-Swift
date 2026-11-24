from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request_json(url: str, data: bytes | None = None, headers: dict[str, str] | None = None):
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            body = response.read()
            return response.status, json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def main() -> None:
    port = free_port()
    run_dir = ROOT / "output" / f"smoke-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    run_dir.mkdir(parents=True, exist_ok=False)
    env = os.environ.copy()
    env["DOCULENS_PORT"] = str(port)
    env["DOCULENS_DATA_DIR"] = str(run_dir / "data")
    env["DOCULENS_LIGHTON_BASE_URL"] = "http://127.0.0.1:9/v1"
    env.pop("DOCULENS_PADDLE_LAYOUT_DIR", None)
    env.pop("DOCULENS_PADDLE_VLM_DIR", None)
    log_path = run_dir / "server.log"
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "doculens_lite", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 20
            health = None
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"Server exited early with code {process.returncode}")
                try:
                    status, health = request_json(f"{base}/api/health")
                    if status == 200:
                        break
                except (urllib.error.URLError, TimeoutError, ConnectionError):
                    time.sleep(0.1)
            if not health or health.get("status") != "ok":
                raise RuntimeError("Development server did not become healthy")

            status, models = request_json(f"{base}/api/models")
            assert status == 200
            assert all(model["readiness_status"] == "NOT_READY" for model in models["models"])

            image = Image.new("RGB", (320, 220), (250, 250, 250))
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            boundary = f"----doculens-{uuid.uuid4().hex}"
            body = (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\ncomplex\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\n中文\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"dpi\"\r\n\r\n160\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"segment\"\r\n\r\ntrue\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"smoke.png\"\r\n"
                "Content-Type: image/png\r\n\r\n"
            ).encode("utf-8") + buffer.getvalue() + f"\r\n--{boundary}--\r\n".encode("ascii")
            status, task = request_json(
                f"{base}/api/tasks",
                body,
                {"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            assert status == 202
            deadline = time.monotonic() + 15
            done = None
            while time.monotonic() < deadline:
                _, done = request_json(f"{base}/api/tasks/{task['id']}")
                if done["status"] not in {"QUEUED", "RUNNING", "CANCEL_REQUESTED"}:
                    break
                time.sleep(0.1)
            assert done and done["status"] == "NOT_READY", done
            assert done["pages"][0]["markdown"] == ""
            with urllib.request.urlopen(base + done["pages"][0]["image_url"], timeout=5) as response:
                assert response.status == 200
                assert response.headers["Content-Type"].startswith("image/png")
            with urllib.request.urlopen(f"{base}/", timeout=5) as response:
                html = response.read().decode("utf-8")
                assert "DocuLens" in html and "NOT_READY" in html
            summary = {
                "status": "PASS",
                "mode": "development",
                "real_model_inference": False,
                "server_bind": "127.0.0.1",
                "port": port,
                "task_status": done["status"],
                "page_count": len(done["pages"]),
                "ocr_text_empty": done["pages"][0]["markdown"] == "",
                "model_statuses": {model["id"]: model["readiness_status"] for model in models["models"]},
                "run_dir": str(run_dir),
            }
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
