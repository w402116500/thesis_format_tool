"""Agent orchestration helpers.

This module keeps the Agent/LangGraph checkpoint contract in one place. The
desktop MVP must run even when optional LangGraph packages are not installed, so
the public helpers provide a deterministic SQLite fallback plus a lazy adapter
for the real LangGraph SQLite checkpointer.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from tools.db.database import utc_now_iso
from tools.runtime_paths import DATA_DIR

DEFAULT_CHECKPOINT_DB_PATH = DATA_DIR / "langgraph_checkpoints.sqlite"
CHECKPOINT_METADATA_SCHEMA = "phase20-agent-checkpoint-metadata"


@dataclass(frozen=True)
class AgentOrchestrationConfig:
    checkpoint_db_path: Path = DEFAULT_CHECKPOINT_DB_PATH


@dataclass(frozen=True)
class CheckpointRecord:
    thread_id: str
    checkpoint_key: str
    stage: str
    payload_summary: dict[str, Any]
    created_at: str


@dataclass(frozen=True)
class CheckpointStatus:
    path: str
    langgraph_available: bool
    sqlite_saver_available: bool
    metadata_rows: int
    fallback_checkpoint_rows: int
    message: str


def thread_id_for_task(task_id: str) -> str:
    """Use the task id as the Agent/LangGraph thread id."""

    return task_id


def langgraph_available() -> bool:
    try:
        __import__("langgraph")
    except Exception:
        return False
    return True


def sqlite_checkpointer_available() -> bool:
    try:
        __import__("langgraph.checkpoint.sqlite")
    except Exception:
        return False
    return True


def ensure_checkpoint_database(path: str | Path = DEFAULT_CHECKPOINT_DB_PATH) -> Path:
    """Create the local checkpoint DB used by Agent orchestration.

    When `langgraph-checkpoint-sqlite` is installed, LangGraph can use this same
    file via `SqliteSaver.from_conn_string(str(path))`. The fallback tables are
    deliberately separate from LangGraph's own tables so application diagnostics
    and tests can remain stable across LangGraph versions.
    """

    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS checkpoint_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO checkpoint_metadata(key, value, updated_at)
            VALUES ('schema', ?, ?)
            """,
            (CHECKPOINT_METADATA_SCHEMA, utc_now_iso()),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO checkpoint_metadata(key, value, updated_at)
            VALUES ('thread_id_contract', 'task_id', ?)
            """,
            (utc_now_iso(),),
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS fallback_checkpoints (
                checkpoint_id INTEGER PRIMARY KEY AUTOINCREMENT,
                thread_id TEXT NOT NULL,
                checkpoint_key TEXT NOT NULL,
                stage TEXT NOT NULL,
                payload_summary_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(thread_id, checkpoint_key)
            )
            """
        )
    return db_path


def make_graph_config(task_id: str) -> dict[str, dict[str, str]]:
    """Return the LangGraph invocation config for this task/thread."""

    return {"configurable": {"thread_id": thread_id_for_task(task_id)}}


def make_sqlite_checkpointer(path: str | Path = DEFAULT_CHECKPOINT_DB_PATH) -> Any:
    """Create a real LangGraph SQLite checkpointer when optional deps exist.

    The caller is responsible for using it as a context manager:

    ```python
    with make_sqlite_checkpointer(path) as checkpointer:
        graph = builder.compile(checkpointer=checkpointer)
        graph.invoke(inputs, make_graph_config(task_id))
    ```

    Raises RuntimeError when `langgraph-checkpoint-sqlite` is not installed.
    """

    ensure_checkpoint_database(path)
    os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver  # type: ignore
    except Exception as exc:  # pragma: no cover - optional dependency boundary
        raise RuntimeError("langgraph-checkpoint-sqlite package is required for SQLite checkpointer") from exc
    return SqliteSaver.from_conn_string(str(Path(path)))


def record_fallback_checkpoint(
    *,
    thread_id: str,
    checkpoint_key: str,
    stage: str,
    payload_summary: Mapping[str, Any] | None = None,
    path: str | Path = DEFAULT_CHECKPOINT_DB_PATH,
) -> CheckpointRecord:
    """Persist a lightweight checkpoint summary for resumability diagnostics."""

    db_path = ensure_checkpoint_database(path)
    created_at = utc_now_iso()
    summary = dict(payload_summary or {})
    summary_text = json.dumps(summary, ensure_ascii=False, sort_keys=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO fallback_checkpoints(
                thread_id, checkpoint_key, stage, payload_summary_json, created_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (thread_id, checkpoint_key, stage, summary_text, created_at),
        )
    return CheckpointRecord(
        thread_id=thread_id,
        checkpoint_key=checkpoint_key,
        stage=stage,
        payload_summary=summary,
        created_at=created_at,
    )


def list_fallback_checkpoints(
    thread_id: str | None = None,
    *,
    path: str | Path = DEFAULT_CHECKPOINT_DB_PATH,
) -> list[CheckpointRecord]:
    """List fallback checkpoint summaries, optionally for one thread."""

    db_path = ensure_checkpoint_database(path)
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        if thread_id is None:
            rows = conn.execute(
                """
                SELECT thread_id, checkpoint_key, stage, payload_summary_json, created_at
                FROM fallback_checkpoints
                ORDER BY checkpoint_id
                """
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT thread_id, checkpoint_key, stage, payload_summary_json, created_at
                FROM fallback_checkpoints
                WHERE thread_id = ?
                ORDER BY checkpoint_id
                """,
                (thread_id,),
            ).fetchall()
    records: list[CheckpointRecord] = []
    for row in rows:
        try:
            payload_summary = json.loads(row["payload_summary_json"])
        except json.JSONDecodeError:
            payload_summary = {"unreadable": True}
        records.append(
            CheckpointRecord(
                thread_id=str(row["thread_id"]),
                checkpoint_key=str(row["checkpoint_key"]),
                stage=str(row["stage"]),
                payload_summary=payload_summary if isinstance(payload_summary, dict) else {},
                created_at=str(row["created_at"]),
            )
        )
    return records


def checkpoint_status(path: str | Path = DEFAULT_CHECKPOINT_DB_PATH) -> CheckpointStatus:
    """Return a GUI/diagnostic-safe status summary for Agent checkpointing."""

    db_path = ensure_checkpoint_database(path)
    with sqlite3.connect(db_path) as conn:
        metadata_rows = conn.execute("SELECT COUNT(*) FROM checkpoint_metadata").fetchone()[0]
        fallback_rows = conn.execute("SELECT COUNT(*) FROM fallback_checkpoints").fetchone()[0]
    sqlite_available = sqlite_checkpointer_available()
    return CheckpointStatus(
        path=str(db_path),
        langgraph_available=langgraph_available(),
        sqlite_saver_available=sqlite_available,
        metadata_rows=int(metadata_rows),
        fallback_checkpoint_rows=int(fallback_rows),
        message="LangGraph SQLite Checkpointer 可用" if sqlite_available else "使用本地 SQLite 摘要检查点降级模式",
    )
