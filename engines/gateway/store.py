"""Durable task/event/artifact storage for the Engine Gateway.

SQLite (WAL) because a Gateway restart must not lose a long-running task
(PAF §3 "长任务状态持久化"), and because the repo already uses SQLite for
session state — no new dependency.

Calls are synchronous: every statement is a local, indexed, single-row read or
write, and the Gateway's *only* slow work (engine HTTP, builds, tests) happens
outside the store.  Wrapping these in ``to_thread`` would add task churn
without removing a real stall.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, List, Optional

from engines.protocol.models import (
    Artifact,
    ArtifactKind,
    EngineContext,
    Task,
    TaskEvent,
    TaskState,
    isoformat,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id      TEXT PRIMARY KEY,
    engine_id    TEXT NOT NULL,
    state        TEXT NOT NULL,
    objective    TEXT NOT NULL DEFAULT '',
    context      TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    revision     INTEGER NOT NULL DEFAULT 0,
    result       TEXT,
    error        TEXT,
    artifact_ids TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS tasks_engine_state ON tasks(engine_id, state);
CREATE INDEX IF NOT EXISTS tasks_updated ON tasks(updated_at DESC);

CREATE TABLE IF NOT EXISTS events (
    task_id    TEXT NOT NULL,
    sequence   INTEGER NOT NULL,
    event_id   TEXT NOT NULL,
    engine_id  TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL,
    timestamp  TEXT NOT NULL,
    status     TEXT,
    data       TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (task_id, sequence)
);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    task_id     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    media_type  TEXT NOT NULL DEFAULT 'text/plain',
    title       TEXT NOT NULL DEFAULT '',
    content     TEXT NOT NULL DEFAULT '',
    path        TEXT NOT NULL DEFAULT '',
    sha256      TEXT NOT NULL DEFAULT '',
    size        INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    metadata    TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS artifacts_task ON artifacts(task_id);
"""


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(value: Optional[str], default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class TaskStore:
    """Single-writer SQLite store for tasks, their event log and artifacts."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # -- lifecycle -------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "TaskStore":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- tasks -----------------------------------------------------------
    def create_task(self, task: Task) -> Task:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tasks (task_id, engine_id, state, objective, context,
                                   created_at, updated_at, revision, result, error, artifact_ids)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    task.task_id,
                    task.engine_id,
                    task.state.value,
                    task.objective,
                    _dumps(task.context.model_dump(mode="json")) if task.context else None,
                    isoformat(task.created_at),
                    isoformat(task.updated_at),
                    task.revision,
                    _dumps(task.result) if task.result else None,
                    _dumps(task.error) if task.error else None,
                    _dumps(task.artifact_ids),
                ),
            )
            self._conn.commit()
        return task

    def save_task(self, task: Task) -> Task:
        """Upsert; bumps ``revision`` so control requests can be optimistic."""
        task.revision += 1
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tasks (task_id, engine_id, state, objective, context,
                                   created_at, updated_at, revision, result, error, artifact_ids)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(task_id) DO UPDATE SET
                    engine_id=excluded.engine_id,
                    state=excluded.state,
                    objective=excluded.objective,
                    context=excluded.context,
                    updated_at=excluded.updated_at,
                    revision=excluded.revision,
                    result=excluded.result,
                    error=excluded.error,
                    artifact_ids=excluded.artifact_ids
                """,
                (
                    task.task_id,
                    task.engine_id,
                    task.state.value,
                    task.objective,
                    _dumps(task.context.model_dump(mode="json")) if task.context else None,
                    isoformat(task.created_at),
                    isoformat(task.updated_at),
                    task.revision,
                    _dumps(task.result) if task.result else None,
                    _dumps(task.error) if task.error else None,
                    _dumps(task.artifact_ids),
                ),
            )
            self._conn.commit()
        return task

    def get_task(self, task_id: str) -> Optional[Task]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(
        self,
        *,
        engine_id: Optional[str] = None,
        state: Optional[TaskState] = None,
        limit: int = 100,
    ) -> List[Task]:
        clauses: list[str] = []
        params: list[Any] = []
        if engine_id:
            clauses.append("engine_id = ?")
            params.append(engine_id)
        if state is not None:
            clauses.append("state = ?")
            params.append(state.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, limit))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM tasks {where} ORDER BY updated_at DESC LIMIT ?", params
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def unfinished_tasks(self) -> List[Task]:
        """Tasks that were running when the process died — used by recovery."""
        live = (
            TaskState.CREATED,
            TaskState.QUEUED,
            TaskState.RUNNING,
            TaskState.WAITING_APPROVAL,
            TaskState.WAITING_INPUT,
        )
        placeholders = ",".join("?" for _ in live)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM tasks WHERE state IN ({placeholders})", [s.value for s in live]
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    # -- events ----------------------------------------------------------
    def append_event(self, event: TaskEvent) -> TaskEvent:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO events
                    (task_id, sequence, event_id, engine_id, event_type, timestamp, status, data)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    event.task_id,
                    event.sequence,
                    event.event_id,
                    event.engine_id,
                    event.event_type,
                    isoformat(event.timestamp),
                    event.status.value if event.status else None,
                    _dumps(event.data),
                ),
            )
            self._conn.commit()
        return event

    def events_after(self, task_id: str, sequence: int = 0, *, limit: int = 500) -> List[TaskEvent]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE task_id = ? AND sequence > ? ORDER BY sequence ASC LIMIT ?",
                (task_id, sequence, max(1, limit)),
            ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def last_sequence(self, task_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(sequence) AS seq FROM events WHERE task_id = ?", (task_id,)
            ).fetchone()
        return int(row["seq"] or 0) if row else 0

    # -- artifacts -------------------------------------------------------
    def add_artifact(self, artifact: Artifact) -> Artifact:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO artifacts
                    (artifact_id, task_id, kind, media_type, title, content, path,
                     sha256, size, created_at, metadata)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    artifact.artifact_id,
                    artifact.task_id,
                    artifact.kind.value,
                    artifact.media_type,
                    artifact.title,
                    artifact.content,
                    artifact.path,
                    artifact.sha256,
                    artifact.size,
                    isoformat(artifact.created_at),
                    _dumps(artifact.metadata),
                ),
            )
            self._conn.commit()
        return artifact

    def get_artifact(self, artifact_id: str) -> Optional[Artifact]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM artifacts WHERE artifact_id = ?", (artifact_id,)
            ).fetchone()
        return self._row_to_artifact(row) if row else None

    def list_artifacts(self, task_id: str) -> List[Artifact]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM artifacts WHERE task_id = ? ORDER BY created_at ASC", (task_id,)
            ).fetchall()
        return [self._row_to_artifact(row) for row in rows]

    # -- row mapping -----------------------------------------------------
    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Task:
        context_data = _loads(row["context"], None)
        return Task(
            task_id=row["task_id"],
            engine_id=row["engine_id"],
            state=TaskState(row["state"]),
            objective=row["objective"],
            context=EngineContext.model_validate(context_data) if context_data else None,
            created_at=_parse_dt(row["created_at"]),
            updated_at=_parse_dt(row["updated_at"]),
            revision=int(row["revision"]),
            result=_loads(row["result"], {}),
            error=_loads(row["error"], None),
            artifact_ids=_loads(row["artifact_ids"], []),
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> TaskEvent:
        return TaskEvent(
            event_id=row["event_id"],
            task_id=row["task_id"],
            engine_id=row["engine_id"],
            event_type=row["event_type"],
            timestamp=_parse_dt(row["timestamp"]),
            status=TaskState(row["status"]) if row["status"] else None,
            sequence=int(row["sequence"]),
            data=_loads(row["data"], {}),
        )

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> Artifact:
        return Artifact(
            artifact_id=row["artifact_id"],
            task_id=row["task_id"],
            kind=ArtifactKind(row["kind"]),
            media_type=row["media_type"],
            title=row["title"],
            content=row["content"],
            path=row["path"],
            sha256=row["sha256"],
            size=int(row["size"]),
            created_at=_parse_dt(row["created_at"]),
            metadata=_loads(row["metadata"], {}),
        )


def _parse_dt(value: str):
    from datetime import datetime

    text = str(value).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:  # pragma: no cover - corrupt row
        from engines.protocol.models import utcnow

        return utcnow()


def default_store_path() -> Path:
    """``<HERMES_HOME>/engines/gateway.db`` — profile-aware, never ``~/.hermes``."""
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()) / "engines" / "gateway.db"


def iter_event_types(events: Iterable[TaskEvent]) -> List[str]:
    return [event.event_type for event in events]
