from __future__ import annotations

import copy
import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from docscan_swift.adapters.base import ModelStatus, OCRAdapter, OCRResult
from docscan_swift.config import Settings
from docscan_swift.documents import prepare_document
from docscan_swift.errors import DocScanError, TaskNotFoundError, TaskStateError, TaskTimeoutError
from docscan_swift.models import get_model
from docscan_swift.outputs import build_document_payload, build_page_output, utc_now

ACTIVE_STATUSES = {"QUEUED", "RUNNING", "CANCEL_REQUESTED"}
TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED", "NOT_READY"}


class _TaskCancelled(Exception):
    pass


@dataclass
class TaskRecord:
    id: str
    source_name: str
    source_path: Path
    media_type: str
    model: str
    model_label: str
    options: dict[str, Any]
    attempt: int = 1
    retry_of: str | None = None
    status: str = "QUEUED"
    created_at: str = field(default_factory=utc_now)
    started_at: str | None = None
    finished_at: str | None = None
    progress: dict[str, Any] = field(
        default_factory=lambda: {
            "phase": "queued",
            "completed_segments": 0,
            "total_segments": 0,
            "percent": 0,
        }
    )
    pages: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, Any] | None = None
    result_urls: dict[str, str] | None = None
    cancel_requested: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    done_event: threading.Event = field(default_factory=threading.Event, repr=False)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _started_monotonic: float = field(default=0.0, repr=False)

    def view(self) -> dict[str, Any]:
        with self.lock:
            return {
                "id": self.id,
                "source_name": self.source_name,
                "media_type": self.media_type,
                "model": self.model,
                "model_label": self.model_label,
                "language_hint": self.options["language_hint"],
                "render_dpi": self.options["render_dpi"],
                "segment_long_pages": self.options["segment_long_pages"],
                "attempt": self.attempt,
                "retry_of": self.retry_of,
                "status": self.status,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "progress": copy.deepcopy(self.progress),
                "pages": copy.deepcopy(self.pages),
                "error": copy.deepcopy(self.error),
                "result_urls": copy.deepcopy(self.result_urls),
                "cancel_requested": self.cancel_requested,
            }


class TaskManager:
    def __init__(self, settings: Settings, adapters: dict[str, OCRAdapter]) -> None:
        self.settings = settings
        self.adapters = dict(adapters)
        self.tasks_dir = settings.data_dir / "tasks"
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        self._tasks: dict[str, TaskRecord] = {}
        self._lock = threading.RLock()
        self._retry_children: dict[str, str] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docscan-task")

    @staticmethod
    def _safe_name(filename: str) -> str:
        name = Path(filename.replace("\\", "/")).name
        name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
        return (name or "document")[:255]

    def _metadata(self, record: TaskRecord) -> dict[str, Any]:
        view = record.view()
        payload = {key: value for key, value in view.items() if key not in {"pages", "progress"}}
        payload["progress"] = view["progress"]
        return payload

    def _persist(self, record: TaskRecord) -> None:
        """把任务视图原子落盘，供 CLI 跨进程查询（不依赖创建任务的进程）。"""
        path = self.tasks_dir / record.id / "task.json"
        temp = path.with_name(f"task.json.{uuid.uuid4().hex}.tmp")
        temp.write_text(
            json.dumps(self._metadata(record), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        for _ in range(20):
            try:
                temp.replace(path)
                return
            except PermissionError:
                # 另一个 CLI 进程可能同时在写 cancel 状态，短暂等待后重试。
                time.sleep(0.05)
        temp.replace(path)

    def _finalize(self, record: TaskRecord) -> None:
        """终态先原子落盘，再放开 done_event。

        `wait()` 返回后调用方会立刻按 task.json 判定状态（例如 batch resume），
        先置位再落盘会让它读到上一次 RUNNING 快照，与内存终态不一致。
        """
        try:
            self._persist(record)
        finally:
            # 落盘失败时也要放开等待者，避免 wait() 静默挂到超时。
            record.done_event.set()

    def cancel_marker(self, task_id: str) -> Path:
        return self.tasks_dir / task_id / "cancel.flag"

    def create(
        self,
        data: bytes,
        filename: str,
        media_type: str,
        model: str,
        *,
        language_hint: str = "",
        render_dpi: int | None = None,
        segment_long_pages: bool = True,
        retry_of: str | None = None,
        attempt: int = 1,
    ) -> dict[str, Any]:
        if model not in self.adapters:
            raise ValueError(f"Unsupported model: {model}")
        model_info = get_model(model)
        task_id = uuid.uuid4().hex
        task_dir = self.tasks_dir / task_id
        task_dir.mkdir(parents=True, exist_ok=False)
        extension = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "application/pdf": ".pdf",
        }[media_type]
        source_path = task_dir / f"input{extension}"
        source_path.write_bytes(data)
        options = {
            "language_hint": language_hint.strip()[:64],
            "render_dpi": render_dpi or self.settings.render_dpi,
            "segment_long_pages": bool(segment_long_pages),
        }
        record = TaskRecord(
            id=task_id,
            source_name=self._safe_name(filename),
            source_path=source_path,
            media_type=media_type,
            model=model,
            model_label=model_info["label"],
            options=options,
            attempt=attempt,
            retry_of=retry_of,
        )
        with self._lock:
            self._tasks[task_id] = record
        self._persist(record)
        self._executor.submit(self._run, record)
        return record.view()

    def get(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._tasks.get(task_id)
        if record is None:
            raise TaskNotFoundError()
        return record.view()

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            records = sorted(self._tasks.values(), key=lambda item: item.created_at, reverse=True)
        return [record.view() for record in records[:100]]

    def wait(self, task_id: str, timeout: float = 10.0) -> dict[str, Any]:
        with self._lock:
            record = self._tasks.get(task_id)
        if record is None:
            raise TaskNotFoundError()
        record.done_event.wait(timeout)
        return record.view()

    def cancel(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._tasks.get(task_id)
        if record is None:
            raise TaskNotFoundError()
        finalized = False
        with record.lock:
            if record.status in TERMINAL_STATUSES:
                if record.status == "CANCELLED":
                    return record.view()
                raise TaskStateError("Only an active task can be cancelled.")
            record.cancel_requested = True
            record.cancel_event.set()
            if record.status == "QUEUED":
                record.status = "CANCELLED"
                record.finished_at = utc_now()
                record.progress["phase"] = "cancelled"
                finalized = True
            else:
                record.status = "CANCEL_REQUESTED"
                record.progress["phase"] = "cancelling"
        if finalized:
            # QUEUED 任务没有 worker 接手，终态要由取消调用自己落盘再放开等待者。
            self._finalize(record)
        return record.view()

    def retry(self, task_id: str) -> dict[str, Any]:
        # Each task may spawn at most one retry; retry the failed attempt itself for another pass.
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                raise TaskNotFoundError()
            previous = record.view()
            if previous["status"] not in {"FAILED", "CANCELLED", "NOT_READY"}:
                raise TaskStateError("Only failed, cancelled, or not-ready tasks can be retried.")
            if task_id in self._retry_children:
                raise TaskStateError("This task already has a retry attempt.")
            child = self.create(
                record.source_path.read_bytes(),
                previous["source_name"],
                previous["media_type"],
                previous["model"],
                language_hint=previous["language_hint"],
                render_dpi=previous["render_dpi"],
                segment_long_pages=previous["segment_long_pages"],
                retry_of=task_id,
                attempt=previous["attempt"] + 1,
            )
            self._retry_children[task_id] = child["id"]
            return child

    def page_path(self, task_id: str, page_index: int) -> Path:
        task = self.get(task_id)
        if page_index < 0 or page_index >= len(task["pages"]):
            raise TaskNotFoundError("The page does not exist.")
        return self.tasks_dir / task_id / "pages" / f"page-{page_index + 1:04d}.png"

    def result_path(self, task_id: str, output_format: str) -> Path:
        task = self.get(task_id)
        if output_format not in {"markdown", "json"} or not task.get("result_urls"):
            raise TaskNotFoundError("The requested result is not available.")
        return self.tasks_dir / task_id / f"result.{'md' if output_format == 'markdown' else 'json'}"

    def _check_cancel(self, record: TaskRecord) -> None:
        # cancel.flag 让另一个进程的 `docscan tasks cancel` 也能中止正在执行的任务。
        if record.cancel_event.is_set() or self.cancel_marker(record.id).is_file():
            raise _TaskCancelled()

    def _check_timeout(self, record: TaskRecord) -> None:
        if time.monotonic() - record._started_monotonic >= self.settings.task_timeout_seconds:
            raise TaskTimeoutError()

    def _progress(
        self,
        record: TaskRecord,
        phase: str,
        completed: int,
        total: int,
    ) -> None:
        with record.lock:
            record.progress = {
                "phase": phase,
                "completed_segments": completed,
                "total_segments": total,
                "percent": round(100 * completed / total) if total else 0,
            }
        self._persist(record)

    def _page_skeleton(self, page: Any, options: dict[str, Any]) -> dict[str, Any]:
        warnings: list[str] = []
        if len(page.segments) > 1:
            warnings.append(
                "This long page was split into overlapping vertical segments; boundary text or table rows may repeat."
            )
        if page.effective_dpi is not None and page.effective_dpi + 0.1 < options["render_dpi"]:
            warnings.append(
                f"PDF rendering was capped from {options['render_dpi']} DPI to {page.effective_dpi:.1f} DPI by the pixel/edge limit."
            )
        return {
            "page_index": page.index,
            "page_number": page.index + 1,
            "status": "PENDING",
            "image_url": "",
            "width": page.width,
            "height": page.height,
            "source_width": page.source_width,
            "source_height": page.source_height,
            "effective_dpi": page.effective_dpi,
            "is_blank": page.is_blank,
            "markdown": "",
            "blocks": [],
            "tables": [],
            "segments": [],
            "warnings": warnings,
        }

    def _run(self, record: TaskRecord) -> None:
        record._started_monotonic = time.monotonic()
        with record.lock:
            cancelled_before_start = record.cancel_event.is_set()
            if cancelled_before_start:
                record.status = "CANCELLED"
                record.finished_at = utc_now()
                record.progress["phase"] = "cancelled"
            else:
                record.status = "RUNNING"
                record.started_at = utc_now()
        if cancelled_before_start:
            self._finalize(record)
            return
        try:
            self._check_cancel(record)
            self._progress(record, "rendering", 0, 0)
            prepared = prepare_document(
                record.source_path,
                self.tasks_dir / record.id,
                record.media_type,
                record.options,
                self.settings,
            )
            total_segments = sum(len(page.segments) for page in prepared.pages)
            pages = [self._page_skeleton(page, record.options) for page in prepared.pages]
            for page_view in pages:
                page_view["image_url"] = (
                    f"/api/tasks/{record.id}/pages/{page_view['page_index']}/image"
                )
            with record.lock:
                record.pages = pages
            self._progress(record, "checking_model", 0, total_segments)
            adapter = self.adapters[record.model]
            try:
                readiness = adapter.status()
            except Exception as exc:
                readiness = ModelStatus("NOT_READY", f"Model readiness check failed: {exc}", adapter.model_id)
            if readiness.status != "READY":
                with record.lock:
                    record.status = "NOT_READY"
                    record.error = {"code": "MODEL_NOT_READY", "message": readiness.detail}
                    record.progress["phase"] = "not_ready"
                    for page_view in record.pages:
                        page_view["status"] = "NOT_READY"
                return

            completed = 0
            for prepared_page in prepared.pages:
                self._check_cancel(record)
                self._check_timeout(record)
                with record.lock:
                    record.pages[prepared_page.index]["status"] = "RUNNING"
                segment_results: list[dict[str, Any]] = []
                for segment in prepared_page.segments:
                    self._check_cancel(record)
                    self._check_timeout(record)
                    self._progress(record, "ocr", completed, total_segments)
                    if prepared_page.is_blank:
                        result = OCRResult()
                    else:
                        result = adapter.recognize(segment.image_path, record.options)
                    self._check_cancel(record)
                    self._check_timeout(record)
                    segment_results.append(
                        {
                            "segment_index": segment.index,
                            "y0": segment.y0,
                            "y1": segment.y1,
                            "width": segment.width,
                            "height": segment.height,
                            "result": result,
                        }
                    )
                    completed += 1
                    self._progress(record, "ocr", completed, total_segments)
                page_output = build_page_output(
                    prepared_page.index, prepared_page.width, prepared_page.height, segment_results
                )
                page_output.update(
                    {
                        "page_number": prepared_page.index + 1,
                        "image_url": record.pages[prepared_page.index]["image_url"],
                        "width": prepared_page.width,
                        "height": prepared_page.height,
                        "source_width": prepared_page.source_width,
                        "source_height": prepared_page.source_height,
                        "effective_dpi": prepared_page.effective_dpi,
                        "is_blank": prepared_page.is_blank,
                    }
                )
                page_output["warnings"] = record.pages[prepared_page.index]["warnings"] + page_output["warnings"]
                with record.lock:
                    record.pages[prepared_page.index] = page_output
            self._check_cancel(record)
            self._progress(record, "writing_results", completed, total_segments)
            task_view = record.view()
            payload = build_document_payload(task_view, task_view["pages"])
            task_dir = self.tasks_dir / record.id
            json_temp = task_dir / "result.json.tmp"
            markdown_temp = task_dir / "result.md.tmp"
            json_temp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            markdown_temp.write_text(payload["combined_markdown"], encoding="utf-8")
            json_temp.replace(task_dir / "result.json")
            markdown_temp.replace(task_dir / "result.md")
            with record.lock:
                record.status = "SUCCEEDED"
                record.result_urls = {
                    "markdown": f"/api/tasks/{record.id}/download/markdown",
                    "json": f"/api/tasks/{record.id}/download/json",
                }
                record.progress["phase"] = "completed"
                record.progress["percent"] = 100
        except _TaskCancelled:
            with record.lock:
                record.status = "CANCELLED"
                record.cancel_requested = True
                record.error = {"code": "TASK_CANCELLED", "message": "The task was cancelled."}
                record.progress["phase"] = "cancelled"
                for page in record.pages:
                    if page["status"] in {"PENDING", "RUNNING"}:
                        page["status"] = "CANCELLED"
        except DocScanError as exc:
            with record.lock:
                record.status = "FAILED"
                record.error = exc.to_dict()
                record.progress["phase"] = "failed"
                for page in record.pages:
                    if page["status"] in {"PENDING", "RUNNING"}:
                        page["status"] = "FAILED"
        except Exception as exc:
            with record.lock:
                record.status = "FAILED"
                record.error = {
                    "code": "INTERNAL_ERROR",
                    "message": f"{type(exc).__name__}: {exc}",
                }
                record.progress["phase"] = "failed"
        finally:
            with record.lock:
                if record.finished_at is None:
                    record.finished_at = utc_now()
            self._finalize(record)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
