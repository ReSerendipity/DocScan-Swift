"""DOC-02：任务索引 SQLite 存储。

`data/tasks/*/task.json` 仍是与 CLI 跨进程共享的可读快照；这里的 tasks 表是
服务端的可查询索引：重启后列表/详情从库里恢复，不再依赖进程内 `_tasks`。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    progress_json TEXT NOT NULL,
    output_path TEXT,
    source_name TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
"""


class TaskStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    def upsert(self, payload: dict[str, Any], output_path: str | None = None) -> None:
        progress = payload.get("progress") or {}
        with self._lock:
            try:
                self._conn.execute(
                    """
                    INSERT INTO tasks (id, status, progress_json, output_path, source_name, model,
                                       created_at, started_at, finished_at, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        status=excluded.status,
                        progress_json=excluded.progress_json,
                        output_path=excluded.output_path,
                        source_name=excluded.source_name,
                        model=excluded.model,
                        started_at=excluded.started_at,
                        finished_at=excluded.finished_at,
                        payload_json=excluded.payload_json
                    """,
                    (
                        payload["id"],
                        payload.get("status", "QUEUED"),
                        json.dumps(progress, ensure_ascii=False),
                        output_path,
                        payload.get("source_name", "document"),
                        payload.get("model", ""),
                        payload.get("created_at", ""),
                        payload.get("started_at"),
                        payload.get("finished_at"),
                        json.dumps(payload, ensure_ascii=False),
                    ),
                )
                self._conn.commit()
            except sqlite3.Error:
                # 关闭过程中仍在收尾的 worker 不应把已关闭的连接变成任务失败。
                pass

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM tasks ORDER BY created_at DESC"
            ).fetchall()
        payloads = []
        for row in rows:
            try:
                payloads.append(json.loads(row["payload_json"]))
            except ValueError:
                continue
        return payloads

    def known_ids(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT id FROM tasks").fetchall()
        return {row["id"] for row in rows}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
