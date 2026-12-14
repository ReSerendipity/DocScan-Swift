from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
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
from docscan_swift.errors import (
    DocScanError,
    QueueFullError,
    TaskNotFoundError,
    TaskStateError,
    TaskTimeoutError,
)
from docscan_swift.models import get_model
from docscan_swift.outputs import build_document_payload, build_page_output, utc_now
from docscan_swift.task_store import TaskStore

ACTIVE_STATUSES = {"QUEUED", "RUNNING", "CANCEL_REQUESTED"}
TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED", "NOT_READY"}
logger = logging.getLogger("docscan.tasks")
PROGRESS_PERSIST_INTERVAL_SECONDS = 1.0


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
            "completed_pages": 0,
            "total_pages": 0,
            "eta_seconds": None,
            "percent": 0,
        }
    )
    pages: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, Any] | None = None
    result_urls: dict[str, str] | None = None
    cancel_requested: bool = False
    #: DOC-01：排队位置（1 基；0 表示不在排队）
    queue_position: int = 0
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    done_event: threading.Event = field(default_factory=threading.Event, repr=False)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _started_monotonic: float = field(default=0.0, repr=False)
    #: DOC-03：进度落盘节流状态（进程内，不序列化）
    _last_progress_at: float = field(default=0.0, repr=False)
    _last_progress_phase: str = field(default="", repr=False)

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
                "queue_position": self.queue_position,
            }


_MEDIA_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "application/pdf": ".pdf",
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
        self.store = TaskStore(settings.data_dir / "tasks.sqlite3")
        self.orphans: list[str] = []
        self._restore()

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

    def _record_from_payload(self, payload: dict[str, Any]) -> TaskRecord:
        media_type = payload.get("media_type", "application/pdf")
        extension = _MEDIA_EXTENSIONS.get(media_type, ".bin")
        task_dir = self.tasks_dir / payload["id"]
        options = {
            "language_hint": payload.get("language_hint", ""),
            "render_dpi": payload.get("render_dpi") or self.settings.render_dpi,
            "segment_long_pages": payload.get("segment_long_pages", True),
        }
        record = TaskRecord(
            id=payload["id"],
            source_name=payload.get("source_name", "document"),
            source_path=task_dir / f"input{extension}",
            media_type=media_type,
            model=payload.get("model", ""),
            model_label=payload.get("model_label", ""),
            options=options,
            attempt=int(payload.get("attempt", 1) or 1),
            retry_of=payload.get("retry_of"),
            status=payload.get("status", "QUEUED"),
            created_at=payload.get("created_at", utc_now()),
            started_at=payload.get("started_at"),
            finished_at=payload.get("finished_at"),
            progress=payload.get("progress")
            or {
                "phase": "queued",
                "completed_segments": 0,
                "total_segments": 0,
                "completed_pages": 0,
                "total_pages": 0,
                "eta_seconds": None,
                "percent": 0,
            },
            pages=payload.get("pages") or [],
            error=payload.get("error"),
            result_urls=payload.get("result_urls"),
            cancel_requested=bool(payload.get("cancel_requested", False)),
        )
        if record.status in TERMINAL_STATUSES:
            record.done_event.set()
        return record

    def _restore(self) -> None:
        """DOC-02：从 SQLite 恢复任务，并回填仅有 task.json 的历史任务。"""
        for payload in self.store.all():
            try:
                record = self._record_from_payload(payload)
            except (KeyError, TypeError, ValueError):
                continue
            self._tasks[record.id] = record

        known = self.store.known_ids()
        for child in sorted(self.tasks_dir.iterdir()):
            if not child.is_dir() or child.name in known:
                continue
            meta_path = child / "task.json"
            if not meta_path.is_file():
                continue
            try:
                payload = json.loads(meta_path.read_text(encoding="utf-8"))
                payload.setdefault("id", child.name)
                payload.setdefault("pages", [])
                record = self._record_from_payload(payload)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            self._tasks[record.id] = record
            self._persist(record)

        # 进程上次退出时未完成的任务无法续跑：明确标记为中断，不留假 RUNNING。
        for record in list(self._tasks.values()):
            if record.status in ACTIVE_STATUSES:
                with record.lock:
                    record.status = "FAILED"
                    record.error = {
                        "code": "TASK_INTERRUPTED",
                        "message": "The task was interrupted by an application restart; retry it.",
                    }
                    record.progress["phase"] = "failed"
                    if record.finished_at is None:
                        record.finished_at = utc_now()
                self._persist(record)

        self.orphans = [
            child.name
            for child in sorted(self.tasks_dir.iterdir())
            if child.is_dir()
            and child.name not in self._tasks
            and not (child / "task.json").is_file()
        ]

    def _queue_snapshot(self) -> list[TaskRecord]:
        with self._lock:
            return sorted(
                (record for record in self._tasks.values() if record.status == "QUEUED"),
                key=lambda item: (item.created_at, item.id),
            )

    def _view(self, record: TaskRecord) -> dict[str, Any]:
        view = record.view()
        if record.status == "QUEUED":
            queued = self._queue_snapshot()
            view["queue_position"] = next(
                (index + 1 for index, item in enumerate(queued) if item.id == record.id),
                len(queued) + 1,
            )
            view["queue_length"] = len(queued)
        return view

    @staticmethod
    def _common_item(record: TaskRecord) -> dict[str, Any]:
        """FAM-02：把 DocScan 的大写状态映射到统一任务契约。"""
        status = {
            "QUEUED": "pending",
            "RUNNING": "running",
            "SUCCEEDED": "done",
            "FAILED": "failed",
            "CANCELLED": "cancelled",
            "INTERRUPTED": "interrupted",
        }.get(str(record.status).upper(), "failed")
        error = record.error if isinstance(record.error, dict) else None
        progress = record.progress or {}
        percent = float(progress.get("percent", 0) or 0) / 100.0
        return {
            "task_id": record.id,
            "kind": "docscan",
            "status": status,
            "stage": str(progress.get("phase", "")),
            "message": str(error.get("message", "")) if error else str(progress.get("phase", "")),
            "progress": max(0.0, min(1.0, percent)),
            "created_at": record.created_at,
            "started_at": record.started_at,
            "finished_at": record.finished_at,
            "error_code": str(error.get("code", "")) if error else "",
            "error_detail": error,
            "artifacts": [
                {"kind": kind, "url": url}
                for kind, url in (record.result_urls or {}).items()
            ],
            "params": {
                "source_name": record.source_name,
                "media_type": record.media_type,
                "model": record.model,
            },
            "meta": {
                "attempt": record.attempt,
                "retry_of": record.retry_of,
                "pages": len(record.pages),
            },
        }

    def _persist(self, record: TaskRecord) -> None:
        """把任务视图原子落盘（task.json）并同步到 SQLite 索引（DOC-02）。"""
        path = self.tasks_dir / record.id / "task.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = self._metadata(record)
        temp = path.with_name(f"task.json.{uuid.uuid4().hex}.tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        delay = 0.02
        for attempt in range(6):
            try:
                temp.replace(path)
                break
            except PermissionError:
                # 另一个 CLI 进程可能同时在写 cancel 状态；指数退避，只告警一次。
                if attempt == 0:
                    logger.warning("task.json 被占用，开始退避重试：%s", record.id)
                time.sleep(delay)
                delay = min(delay * 2, 0.5)
        else:
            temp.replace(path)
        full = record.view()
        output_path = (
            str(self.tasks_dir / record.id / "result.json")
            if record.status == "SUCCEEDED"
            else None
        )
        self.store.upsert(full, output_path=output_path)

    def _finalize(self, record: TaskRecord) -> None:
        """终态先原子落盘，再放开 done_event。

        `wait()` 返回后调用方会立刻按 task.json 判定状态（例如 batch resume），
        先置位再落盘会让它读到上一次 RUNNING 快照，与内存终态不一致。
        落盘失败时异常直接上抛、不置位 done_event：宁可让等待者超时，也不放出
        磁盘尚未终态的假完成信号（fail-fast）。
        """
        self._persist(record)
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
        pages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """写入上传字节（CLI/测试入口）；HTTP 层走 create_from_path 流式落盘。"""
        if model not in self.adapters:
            raise ValueError(f"Unsupported model: {model}")
        self._assert_queue_capacity()
        task_id = uuid.uuid4().hex
        task_dir = self.tasks_dir / task_id
        task_dir.mkdir(parents=True, exist_ok=False)
        extension = _MEDIA_EXTENSIONS[media_type]
        source_path = task_dir / f"input{extension}"
        source_path.write_bytes(data)
        return self._register(
            task_id,
            task_dir,
            source_path,
            filename,
            media_type,
            model,
            language_hint=language_hint,
            render_dpi=render_dpi,
            segment_long_pages=segment_long_pages,
            retry_of=retry_of,
            attempt=attempt,
            pages=pages,
        )

    def create_from_path(
        self,
        spool_path: Path,
        filename: str,
        media_type: str,
        model: str,
        *,
        language_hint: str = "",
        render_dpi: int | None = None,
        segment_long_pages: bool = True,
    ) -> dict[str, Any]:
        """DOC-01：接收已流式落盘的临时文件，避免 50 MB 常驻内存。"""
        if model not in self.adapters:
            raise ValueError(f"Unsupported model: {model}")
        self._assert_queue_capacity()
        task_id = uuid.uuid4().hex
        task_dir = self.tasks_dir / task_id
        task_dir.mkdir(parents=True, exist_ok=False)
        extension = _MEDIA_EXTENSIONS[media_type]
        source_path = task_dir / f"input{extension}"
        try:
            os.replace(spool_path, source_path)
        except OSError:
            shutil.move(str(spool_path), str(source_path))
        return self._register(
            task_id,
            task_dir,
            source_path,
            filename,
            media_type,
            model,
            language_hint=language_hint,
            render_dpi=render_dpi,
            segment_long_pages=segment_long_pages,
        )

    def _assert_queue_capacity(self) -> None:
        with self._lock:
            queued = sum(
                1
                for record in self._tasks.values()
                if record.status == "QUEUED" and not record.cancel_event.is_set()
            )
        if queued >= self.settings.max_queued_tasks:
            raise QueueFullError(
                f"队列已满（{queued}/{self.settings.max_queued_tasks}），请等待当前批次完成。"
            )

    def _register(
        self,
        task_id: str,
        task_dir: Path,
        source_path: Path,
        filename: str,
        media_type: str,
        model: str,
        *,
        language_hint: str,
        render_dpi: int | None,
        segment_long_pages: bool,
        retry_of: str | None = None,
        attempt: int = 1,
        pages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        model_info = get_model(model)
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
            pages=copy.deepcopy(pages) if pages else [],
        )
        with self._lock:
            self._tasks[task_id] = record
        self._persist(record)
        self._executor.submit(self._run, record)
        return self._view(record)

    def get(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._tasks.get(task_id)
        if record is None:
            raise TaskNotFoundError()
        return self._view(record)

    def _filtered(self, status: str | None, query: str | None) -> list[TaskRecord]:
        wanted = {item.strip().upper() for item in (status or "").split(",") if item.strip()}
        needle = (query or "").strip().lower()
        with self._lock:
            records = sorted(self._tasks.values(), key=lambda item: item.created_at, reverse=True)
        if wanted:
            records = [record for record in records if record.status in wanted]
        if needle:
            records = [
                record
                for record in records
                if needle in record.source_name.lower() or needle in record.id.lower()
            ]
        return records

    def list(
        self,
        offset: int = 0,
        limit: int = 100,
        status: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        records = self._filtered(status, query)
        return [self._view(record) for record in records[offset : offset + limit]]

    def list_page(
        self,
        offset: int = 0,
        limit: int = 100,
        status: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        records = self._filtered(status, query)
        total = len(records)
        page = records[offset : offset + limit]
        return {
            "tasks": [self._view(record) for record in page],
            "items": [self._common_item(record) for record in page],
            "total": total,
            "offset": offset,
            "limit": limit,
            "next_offset": offset + len(page) if offset + len(page) < total else None,
            "orphans": list(self.orphans),
        }

    def wait(self, task_id: str, timeout: float = 10.0) -> dict[str, Any]:
        with self._lock:
            record = self._tasks.get(task_id)
        if record is None:
            raise TaskNotFoundError()
        record.done_event.wait(timeout)
        return self._view(record)

    def cancel(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._tasks.get(task_id)
        if record is None:
            raise TaskNotFoundError()
        finalized = False
        with record.lock:
            if record.status in TERMINAL_STATUSES:
                if record.status == "CANCELLED":
                    return self._view(record)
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
        return self._view(record)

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
                pages=previous.get("pages") or [],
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

    @staticmethod
    def _should_persist_progress(record: TaskRecord, phase: str, completed: int, total: int, now: float) -> bool:
        """阶段变化、首帧/末帧或距上次落盘超过 1s 才写盘，避免逐段写放大。"""
        if phase != record._last_progress_phase:
            return True
        if completed <= 0 or (total and completed >= total):
            return True
        return now - record._last_progress_at >= PROGRESS_PERSIST_INTERVAL_SECONDS

    def _progress(
        self,
        record: TaskRecord,
        phase: str,
        completed: int,
        total: int,
        *,
        completed_pages: int | None = None,
        total_pages: int | None = None,
        eta_seconds: int | None = None,
        force: bool = False,
    ) -> None:
        now = time.monotonic()
        with record.lock:
            previous = record.progress
            record.progress = {
                "phase": phase,
                "completed_segments": completed,
                "total_segments": total,
                "completed_pages": (
                    previous.get("completed_pages", 0)
                    if completed_pages is None
                    else completed_pages
                ),
                "total_pages": (
                    previous.get("total_pages", 0) if total_pages is None else total_pages
                ),
                "eta_seconds": (
                    previous.get("eta_seconds") if eta_seconds is None else eta_seconds
                ),
                "percent": round(100 * completed / total) if total else 0,
            }
        if not force and not self._should_persist_progress(record, phase, completed, total, now):
            return
        record._last_progress_at = now
        record._last_progress_phase = phase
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
            # DOC-04：重试时复用上一任务已完成的页，避免 200 页文档整本重做。
            with record.lock:
                previous_pages = {
                    int(page.get("page_index", -1)): copy.deepcopy(page)
                    for page in record.pages
                    if isinstance(page, dict)
                }
                for page_view in pages:
                    previous = previous_pages.get(int(page_view["page_index"]))
                    if (
                        previous
                        and previous.get("status") in {"SUCCEEDED", "EMPTY"}
                        and isinstance(previous.get("segments"), list)
                    ):
                        page_view.update(previous)
                        page_view["status"] = previous.get("status", "SUCCEEDED")
                        page_view["image_url"] = (
                            f"/api/tasks/{record.id}/pages/{page_view['page_index']}/image"
                        )
                record.pages = pages
                completed_pages = sum(
                    1 for page in record.pages if page.get("status") in {"SUCCEEDED", "EMPTY"}
                )
                completed = sum(
                    len(page.get("segments") or [])
                    for page in record.pages
                    if page.get("status") in {"SUCCEEDED", "EMPTY"}
                )
                reused_pages = completed_pages
            self._progress(
                record,
                "checking_model",
                completed,
                total_segments,
                completed_pages=completed_pages,
                total_pages=len(prepared.pages),
                eta_seconds=None,
                force=True,
            )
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

            for prepared_page in prepared.pages:
                self._check_cancel(record)
                self._check_timeout(record)
                with record.lock:
                    existing = record.pages[prepared_page.index]
                    if existing.get("status") in {"SUCCEEDED", "EMPTY"}:
                        continue
                    existing["status"] = "RUNNING"
                segment_results: list[dict[str, Any]] = []
                for segment in prepared_page.segments:
                    self._check_cancel(record)
                    self._check_timeout(record)
                    self._progress(
                        record,
                        "ocr",
                        completed,
                        total_segments,
                        completed_pages=completed_pages,
                        total_pages=len(prepared.pages),
                        eta_seconds=None,
                    )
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
                    self._progress(
                        record,
                        "ocr",
                        completed,
                        total_segments,
                        completed_pages=completed_pages,
                        total_pages=len(prepared.pages),
                        eta_seconds=None,
                    )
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
                    completed_pages += 1
                    finished_in_run = max(1, completed_pages - reused_pages)
                    remaining_pages = max(0, len(prepared.pages) - completed_pages)
                    elapsed = max(0.0, time.monotonic() - record._started_monotonic)
                    eta = (
                        round(elapsed / finished_in_run * remaining_pages)
                        if remaining_pages and finished_in_run
                        else 0
                    )
                # 页边界强制落盘，断点续跑只信任已完整保存的页。
                self._progress(
                    record,
                    "ocr",
                    completed,
                    total_segments,
                    completed_pages=completed_pages,
                    total_pages=len(prepared.pages),
                    eta_seconds=eta,
                    force=True,
                )
            self._check_cancel(record)
            self._progress(
                record,
                "writing_results",
                completed,
                total_segments,
                completed_pages=completed_pages,
                total_pages=len(prepared.pages),
                eta_seconds=0,
                force=True,
            )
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
                record.progress["completed_pages"] = len(record.pages)
                record.progress["total_pages"] = len(record.pages)
                record.progress["eta_seconds"] = 0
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
        self.store.close()
