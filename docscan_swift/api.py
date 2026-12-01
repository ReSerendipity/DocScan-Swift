from __future__ import annotations

import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from docscan_swift import __version__
from docscan_swift.adapters import LightOnAdapter, PaddleAdapter
from docscan_swift.config import ROOT, Settings
from docscan_swift.documents import inspect_document, sniff_media_type
from docscan_swift.errors import DocScanError, DocumentTooLargeError, InvalidRequestError
from docscan_swift.models import get_model, load_manifest
from docscan_swift.tasks import TaskManager


def create_app(settings: Settings | None = None, manager: TaskManager | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    if manager is None:
        manager = TaskManager(
            settings,
            {
                "light": LightOnAdapter(settings),
                "complex": PaddleAdapter(settings),
            },
        )
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        manager.shutdown()

    app = FastAPI(title="DocScan-Swift", version=__version__, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "::1"])
    app.state.settings = settings
    app.state.task_manager = manager

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > settings.max_upload_bytes + 1024 * 1024:
                    return JSONResponse(
                        status_code=413,
                        content={"error": DocumentTooLargeError().to_dict()},
                    )
            except ValueError:
                pass
        origin = request.headers.get("origin")
        if origin and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            parsed = urlsplit(origin)
            allowed_hosts = {f"127.0.0.1:{settings.port}", f"localhost:{settings.port}", "[::1]"}
            if parsed.scheme != "http" or parsed.netloc not in allowed_hosts:
                return JSONResponse(
                    status_code=403,
                    content={"error": {"code": "ORIGIN_REJECTED", "message": "Cross-origin writes are not allowed."}},
                )
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(DocScanError)
    async def handle_docscan_error(request: Request, exc: DocScanError):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.to_dict()})

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "INVALID_REQUEST", "message": "The request is malformed."}},
        )

    @app.get("/api/health")
    async def health():
        return {
            "status": "ok",
            "bind": "127.0.0.1",
            "weights_included": False,
        }

    @app.get("/api/models")
    async def models():
        manifest = load_manifest()
        payload = []
        for model in manifest["models"]:
            adapter = manager.adapters[model["id"]]
            readiness = adapter.status()
            payload.append({**model, "readiness_status": readiness.status, "readiness_detail": readiness.detail})
        return {"default_model": manifest["default_model"], "weights_included": False, "models": payload}

    @app.post("/api/inspect")
    async def inspect(file: UploadFile = File(...)):
        data = await file.read(settings.max_upload_bytes + 1)
        if len(data) > settings.max_upload_bytes:
            raise DocumentTooLargeError()
        payload = inspect_document(data, settings)
        payload["source_name"] = Path(file.filename or "document").name[:255]
        return payload

    @app.post("/api/tasks", status_code=202)
    async def create_task(
        file: UploadFile = File(...),
        model: str = Form(...),
        language: str = Form(""),
        dpi: int | None = Form(None),
        segment: bool = Form(True),
    ):
        try:
            get_model(model)
        except KeyError as exc:
            raise InvalidRequestError("Select a supported model.") from exc
        if len(language.strip()) > 64:
            raise InvalidRequestError("The language hint must be at most 64 characters.")
        if dpi is not None and not 72 <= dpi <= 300:
            raise InvalidRequestError("Render DPI must be between 72 and 300.")
        data = await file.read(settings.max_upload_bytes + 1)
        if len(data) > settings.max_upload_bytes:
            raise DocumentTooLargeError()
        media_type = sniff_media_type(data)
        return manager.create(
            data,
            file.filename or "document",
            media_type,
            model,
            language_hint=language,
            render_dpi=dpi,
            segment_long_pages=segment,
        )

    @app.get("/api/tasks")
    async def list_tasks():
        return {"tasks": manager.list()}

    @app.get("/api/tasks/{task_id}")
    async def get_task(task_id: str):
        return manager.get(task_id)

    @app.post("/api/tasks/{task_id}/cancel")
    async def cancel_task(task_id: str):
        return manager.cancel(task_id)

    @app.post("/api/tasks/{task_id}/retry", status_code=202)
    async def retry_task(task_id: str):
        return manager.retry(task_id)

    @app.get("/api/tasks/{task_id}/pages/{page_index}/image")
    async def page_image(task_id: str, page_index: int):
        path = manager.page_path(task_id, page_index)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Page image is not available.")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.get("/api/tasks/{task_id}/download/{output_format}")
    async def download_result(task_id: str, output_format: str):
        path = manager.result_path(task_id, output_format)
        task = manager.get(task_id)
        stem = re.sub(r"[^\w.-]+", "_", Path(task["source_name"]).stem).strip("._") or "document"
        if output_format == "markdown":
            return FileResponse(
                path,
                media_type="text/markdown; charset=utf-8",
                filename=f"{stem}.md",
                headers={"Cache-Control": "no-store"},
            )
        return FileResponse(
            path,
            media_type="application/json; charset=utf-8",
            filename=f"{stem}.docscan.json",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/")
    async def index():
        return FileResponse(ROOT / "docscan_swift" / "web" / "index.html")

    app.mount("/static", StaticFiles(directory=ROOT / "docscan_swift" / "web"), name="static")
    return app
