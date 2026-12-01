from __future__ import annotations

import argparse
import atexit
import json
from dataclasses import replace
from functools import partial

import uvicorn

from docscan_swift.api import create_app
from docscan_swift.config import Settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the DocScan-Swift local workbench.")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--check", action="store_true", help="Print model readiness and exit.")
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.port is not None:
        if not 1 <= args.port <= 65535:
            parser.error("--port must be between 1 and 65535")
        settings = replace(settings, port=args.port)
    if args.check:
        app = create_app(settings)
        from fastapi.testclient import TestClient

        with TestClient(app, base_url="http://127.0.0.1") as client:
            print(json.dumps(client.get("/api/models").json(), ensure_ascii=False, indent=2))
        return
    print(f"DocScan-Swift: http://127.0.0.1:{settings.port}", flush=True)
    print(f"Task data: {settings.data_dir}", flush=True)
    from docscan_swift.portfile import clear_port, write_port

    write_port(settings.port, settings.data_dir)
    atexit.register(clear_port, settings.data_dir)
    uvicorn.run(partial(create_app, settings=settings), factory=True, host="127.0.0.1", port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
