"""Repository layer for the local SQLite application database."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .database import Database, utc_now_iso


TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def sha256_file(path: str | Path) -> str | None:
    p = Path(path)
    if not p.is_file():
        return None
    digest = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dumps_json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True)
class TaskRecord:
    task_id: str
    status: str
    stage: str
    progress: int
    created_at: str
    updated_at: str
    template_path: str | None
    thesis_path: str | None
    output_dir: str | None
    error_message: str | None = None


class TaskRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        *,
        template_path: str | None,
        thesis_path: str | None,
        output_dir: str | None,
        task_id: str | None = None,
    ) -> TaskRecord:
        now = utc_now_iso()
        task_id = task_id or new_id("task")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO tasks(
                    task_id, status, stage, progress, created_at, updated_at,
                    template_path, thesis_path, output_dir, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    "created",
                    "created",
                    0,
                    now,
                    now,
                    template_path,
                    thesis_path,
                    output_dir,
                    None,
                ),
            )
        return self.get(task_id)  # type: ignore[return-value]

    def get(self, task_id: str) -> TaskRecord | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        return TaskRecord(**dict(row))

    def update_status(
        self,
        task_id: str,
        *,
        status: str,
        stage: str | None = None,
        progress: int | None = None,
        error_message: str | None = None,
    ) -> None:
        current = self.get(task_id)
        if current is None:
            raise KeyError(f"Task not found: {task_id}")
        if progress is not None and not (0 <= progress <= 100):
            raise ValueError("progress must be between 0 and 100")
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE tasks
                SET status = ?, stage = ?, progress = ?, error_message = ?, updated_at = ?
                WHERE task_id = ?
                """,
                (
                    status,
                    stage or current.stage,
                    current.progress if progress is None else progress,
                    error_message,
                    utc_now_iso(),
                    task_id,
                ),
            )

    def list_recent(self, limit: int = 50) -> list[TaskRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [TaskRecord(**dict(row)) for row in rows]

    def clear_history(self) -> int:
        with self.db.connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            conn.execute("DELETE FROM tasks")
        return int(count)


class DocumentRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(
        self,
        *,
        task_id: str,
        kind: str,
        file_path: str | Path,
        document_id: str | None = None,
        file_hash: str | None = None,
    ) -> str:
        document_id = document_id or new_id("doc")
        file_path_str = str(file_path)
        file_hash = file_hash if file_hash is not None else sha256_file(file_path_str)
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO documents(document_id, task_id, kind, file_path, file_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (document_id, task_id, kind, file_path_str, file_hash, utc_now_iso()),
            )
        return document_id


class AgentRunRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(
        self,
        *,
        task_id: str,
        thread_id: str,
        node_name: str,
        status: str,
        input_summary: str | None = None,
        output_summary: str | None = None,
        error_message: str | None = None,
        run_id: str | None = None,
    ) -> str:
        run_id = run_id or new_id("run")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO agent_runs(
                    run_id, task_id, thread_id, node_name, input_summary,
                    output_summary, status, error_message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    task_id,
                    thread_id,
                    node_name,
                    input_summary,
                    output_summary,
                    status,
                    error_message,
                    utc_now_iso(),
                ),
            )
        return run_id


class GenericJsonRepository:
    """Small helper for later phases where JSON artifacts are registered."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def add_report(
        self,
        *,
        task_id: str,
        report_json_path: str | None = None,
        report_html_path: str | None = None,
        summary: Any = None,
        report_id: str | None = None,
    ) -> str:
        report_id = report_id or new_id("report")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO reports(report_id, task_id, report_json_path, report_html_path, summary_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    report_id,
                    task_id,
                    report_json_path,
                    report_html_path,
                    dumps_json(summary),
                    utc_now_iso(),
                ),
            )
        return report_id


class TemplateProfileRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(
        self,
        *,
        task_id: str,
        profile_json_path: str | Path,
        template_document_id: str | None = None,
        template_hash: str | None = None,
        summary: Any = None,
        profile_id: str | None = None,
    ) -> str:
        profile_id = profile_id or new_id("profile")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO template_profiles(
                    profile_id, task_id, template_document_id, profile_json_path,
                    template_hash, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    task_id,
                    template_document_id,
                    str(profile_json_path),
                    template_hash,
                    dumps_json(summary),
                    utc_now_iso(),
                ),
            )
        return profile_id

    def get_latest_by_hash(self, template_hash: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT profile_id, task_id, template_document_id, profile_json_path,
                       template_hash, summary_json, created_at
                FROM template_profiles
                WHERE template_hash = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (template_hash,),
            ).fetchone()
        return dict(row) if row else None


class TemplateLibraryRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def upsert(
        self,
        *,
        template_name: str,
        file_path: str | Path,
        file_hash: str | None,
        profile_id: str | None = None,
        template_id: str | None = None,
    ) -> str:
        now = utc_now_iso()
        with self.db.connection() as conn:
            existing = None
            if file_hash:
                existing = conn.execute(
                    "SELECT template_id FROM templates WHERE file_hash = ?",
                    (file_hash,),
                ).fetchone()
            if existing:
                template_id = existing["template_id"]
                conn.execute(
                    """
                    UPDATE templates
                    SET template_name = ?, file_path = ?, profile_id = ?, last_used_at = ?
                    WHERE template_id = ?
                    """,
                    (template_name, str(file_path), profile_id, now, template_id),
                )
            else:
                template_id = template_id or new_id("tpl")
                conn.execute(
                    """
                    INSERT INTO templates(
                        template_id, template_name, file_path, file_hash,
                        profile_id, last_used_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        template_id,
                        template_name,
                        str(file_path),
                        file_hash,
                        profile_id,
                        now,
                        now,
                    ),
                )
        return template_id

    def touch_by_hash(self, *, file_hash: str, file_path: str | Path | None = None, profile_id: str | None = None) -> bool:
        assignments = ["last_used_at = ?"]
        values: list[Any] = [utc_now_iso()]
        if file_path is not None:
            assignments.append("file_path = ?")
            values.append(str(file_path))
        if profile_id is not None:
            assignments.append("profile_id = ?")
            values.append(profile_id)
        values.append(file_hash)
        with self.db.connection() as conn:
            cur = conn.execute(
                f"""
                UPDATE templates
                SET {', '.join(assignments)}
                WHERE file_hash = ?
                """,
                tuple(values),
            )
        return cur.rowcount > 0

    def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT template_id, template_name, file_path, file_hash, profile_id, last_used_at, created_at
                FROM templates
                ORDER BY COALESCE(last_used_at, created_at) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def clear(self) -> int:
        with self.db.connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM templates").fetchone()[0]
            conn.execute("DELETE FROM templates")
        return int(count)


class ThesisStructureRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(
        self,
        *,
        task_id: str,
        structure_json_path: str | Path,
        thesis_document_id: str | None = None,
        summary: Any = None,
        structure_id: str | None = None,
    ) -> str:
        structure_id = structure_id or new_id("structure")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO thesis_structures(
                    structure_id, task_id, thesis_document_id,
                    structure_json_path, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    structure_id,
                    task_id,
                    thesis_document_id,
                    str(structure_json_path),
                    dumps_json(summary),
                    utc_now_iso(),
                ),
            )
        return structure_id


class PositionRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def replace_for_task(self, *, task_id: str, positions: list[Any]) -> int:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM positions WHERE task_id = ?", (task_id,))
            for position in positions:
                conn.execute(
                    """
                    INSERT INTO positions(
                        position_id, task_id, object_type, paragraph_index,
                        section_index, text_preview, full_text_hash,
                        detected_role, style_id, risk_level,
                        modifiable_fields_json, user_location_label, metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        position.position_id,
                        task_id,
                        position.object_type,
                        position.paragraph_index,
                        position.section_index,
                        position.text_preview,
                        position.full_text_hash,
                        position.detected_role,
                        position.style_id,
                        position.risk_level,
                        dumps_json(position.modifiable_fields),
                        position.user_location_label,
                        dumps_json(getattr(position, "metadata", None)),
                        utc_now_iso(),
                    ),
                )
        return len(positions)

    def list_for_task(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT position_id, task_id, object_type, paragraph_index, section_index,
                       text_preview, full_text_hash, detected_role, style_id, risk_level,
                       modifiable_fields_json, user_location_label, metadata_json, created_at
                FROM positions
                WHERE task_id = ?
                ORDER BY paragraph_index, position_id
                """,
                (task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get(self, *, task_id: str, position_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT position_id, task_id, object_type, paragraph_index, section_index,
                       text_preview, full_text_hash, detected_role, style_id, risk_level,
                       modifiable_fields_json, user_location_label, metadata_json, created_at
                FROM positions
                WHERE task_id = ? AND position_id = ?
                """,
                (task_id, position_id),
            ).fetchone()
        return _decode_json_columns(dict(row)) if row else None


class PositionEditRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create_request(
        self,
        *,
        task_id: str,
        position_id: str,
        user_intent: str,
        context: Any = None,
        status: str = "planned",
        edit_request_id: str | None = None,
    ) -> str:
        now = utc_now_iso()
        edit_request_id = edit_request_id or new_id("editreq")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO position_edit_requests(
                    edit_request_id, task_id, position_id, user_intent,
                    status, context_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    edit_request_id,
                    task_id,
                    position_id,
                    user_intent,
                    status,
                    dumps_json(context),
                    now,
                    now,
                ),
            )
        return edit_request_id

    def add_plan(
        self,
        *,
        edit_request_id: str,
        task_id: str,
        position_id: str,
        plan_json_path: str | Path,
        plan: Any,
        status: str = "pending_review",
        edit_plan_id: str | None = None,
    ) -> str:
        edit_plan_id = edit_plan_id or new_id("editplan")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO position_edit_plans(
                    edit_plan_id, edit_request_id, task_id, position_id,
                    plan_json_path, status, operation_count, requires_review,
                    summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    edit_plan_id,
                    edit_request_id,
                    task_id,
                    position_id,
                    str(plan_json_path),
                    status,
                    len(getattr(plan, "operations", [])),
                    1 if any(getattr(operation, "requires_review", True) for operation in getattr(plan, "operations", [])) else 0,
                    dumps_json(getattr(plan, "summary", {})),
                    utc_now_iso(),
                ),
            )
            conn.execute(
                """
                UPDATE position_edit_requests
                SET status = ?, updated_at = ?
                WHERE edit_request_id = ?
                """,
                (status, utc_now_iso(), edit_request_id),
            )
        return edit_plan_id

    def get_plan(self, edit_plan_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT edit_plan_id, edit_request_id, task_id, position_id,
                       plan_json_path, status, operation_count, requires_review,
                       summary_json, created_at
                FROM position_edit_plans
                WHERE edit_plan_id = ?
                """,
                (edit_plan_id,),
            ).fetchone()
        return _decode_json_columns(dict(row)) if row else None

    def add_run(
        self,
        *,
        edit_plan_id: str,
        edit_request_id: str,
        task_id: str,
        position_id: str,
        status: str,
        input_docx_path: str | Path | None = None,
        output_docx_path: str | Path | None = None,
        apply_result_json_path: str | Path | None = None,
        pdf_gate_result_json_path: str | Path | None = None,
        visual_review_json_path: str | Path | None = None,
        summary: Any = None,
        edit_run_id: str | None = None,
    ) -> str:
        edit_run_id = edit_run_id or new_id("editrun")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO position_edit_runs(
                    edit_run_id, edit_plan_id, edit_request_id, task_id,
                    position_id, status, input_docx_path, output_docx_path,
                    apply_result_json_path, pdf_gate_result_json_path,
                    visual_review_json_path, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    edit_run_id,
                    edit_plan_id,
                    edit_request_id,
                    task_id,
                    position_id,
                    status,
                    str(input_docx_path) if input_docx_path is not None else None,
                    str(output_docx_path) if output_docx_path is not None else None,
                    str(apply_result_json_path) if apply_result_json_path is not None else None,
                    str(pdf_gate_result_json_path) if pdf_gate_result_json_path is not None else None,
                    str(visual_review_json_path) if visual_review_json_path is not None else None,
                    dumps_json(summary),
                    utc_now_iso(),
                ),
            )
            conn.execute(
                """
                UPDATE position_edit_plans
                SET status = ?
                WHERE edit_plan_id = ?
                """,
                (status, edit_plan_id),
            )
            conn.execute(
                """
                UPDATE position_edit_requests
                SET status = ?, updated_at = ?
                WHERE edit_request_id = ?
                """,
                (status, utc_now_iso(), edit_request_id),
            )
        return edit_run_id

    def list_requests(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM position_edit_requests
                WHERE task_id = ?
                ORDER BY created_at DESC, edit_request_id
                """,
                (task_id,),
            ).fetchall()
        return [_decode_json_columns(dict(row)) for row in rows]

    def list_runs(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM position_edit_runs
                WHERE task_id = ?
                ORDER BY created_at DESC, edit_run_id
                """,
                (task_id,),
            ).fetchall()
        return [_decode_json_columns(dict(row)) for row in rows]


class ReviewItemRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def replace_for_task(self, *, task_id: str, items: list[Any]) -> int:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM review_items WHERE task_id = ?", (task_id,))
            for item in items:
                conn.execute(
                    """
                    INSERT INTO review_items(
                        review_id, task_id, position_id, issue,
                        suggested_action_json, user_decision, final_action_json,
                        decided_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"{task_id}:{item.review_id}",
                        task_id,
                        item.position_id,
                        item.issue,
                        dumps_json(item.suggested_action),
                        item.user_decision,
                        dumps_json(item.final_action),
                        item.decided_at,
                        utc_now_iso(),
                    ),
                )
        return len(items)


    def replace_visual_review_items(self, *, task_id: str, items: list[Any]) -> int:
        """Replace persisted visual-QA review items for a task.

        Visual QA can be re-run after a PDF preview is regenerated. Replacing only
        rows explicitly marked with `source=visual_qa` prevents duplicate primary
        keys while preserving earlier format-planning review decisions.
        """

        with self.db.connection() as conn:
            conn.execute(
                """
                DELETE FROM review_items
                WHERE task_id = ?
                  AND suggested_action_json LIKE ?
                """,
                (task_id, '%"source": "visual_qa"%'),
            )
            inserted = 0
            for item in items:
                conn.execute(
                    """
                    INSERT INTO review_items(
                        review_id, task_id, position_id, issue,
                        suggested_action_json, user_decision, final_action_json,
                        decided_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"{task_id}:{item.review_id}",
                        task_id,
                        item.position_id,
                        item.issue,
                        dumps_json(item.suggested_action),
                        item.user_decision,
                        dumps_json(item.final_action),
                        item.decided_at,
                        utc_now_iso(),
                    ),
                )
                inserted += 1
        return inserted

    def append_visual_review_items(self, *, task_id: str, items: list[Any]) -> int:
        return self.replace_visual_review_items(task_id=task_id, items=items)

    def list_for_task(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT review_id, task_id, position_id, issue,
                       suggested_action_json, user_decision, final_action_json,
                       decided_at, created_at
                FROM review_items
                WHERE task_id = ?
                ORDER BY created_at, review_id
                """,
                (task_id,),
            ).fetchall()
        return [_decode_json_columns(dict(row)) for row in rows]

    def list_visual_review_items(self, task_id: str) -> list[dict[str, Any]]:
        return [
            row
            for row in self.list_for_task(task_id)
            if isinstance(row.get("suggested_action_json"), dict)
            and row["suggested_action_json"].get("source") == "visual_qa"
        ]

    def update_decisions(self, *, task_id: str, decisions: list[Any]) -> int:
        now = utc_now_iso()
        with self.db.connection() as conn:
            updated = 0
            for decision in decisions:
                decision_value = _decision_value_for_storage(decision)
                cur = conn.execute(
                    """
                    UPDATE review_items
                    SET user_decision = ?, final_action_json = ?, decided_at = ?
                    WHERE task_id = ? AND (review_id = ? OR review_id = ?)
                    """,
                    (
                        decision_value,
                        dumps_json(decision.final_action),
                        now,
                        task_id,
                        decision.review_id,
                        f"{task_id}:{decision.review_id}",
                    ),
                )
                updated += cur.rowcount
        return updated

    def summary(self, task_id: str) -> dict[str, int]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT COALESCE(user_decision, 'pending') AS decision, COUNT(*) AS count
                FROM review_items
                WHERE task_id = ?
                GROUP BY COALESCE(user_decision, 'pending')
                """,
                (task_id,),
            ).fetchall()
        summary = {"total": 0, "accept": 0, "change": 0, "skip": 0, "block": 0, "pending": 0, "apply_similar": 0}
        for row in rows:
            decision = row["decision"]
            count = int(row["count"])
            summary["total"] += count
            if decision == "apply_similar":
                summary["accept"] += count
            summary[decision] = summary.get(decision, 0) + count
        return summary


class PatchRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def replace_for_task(self, *, task_id: str, actions: list[Any]) -> int:
        return self.replace_with_status(task_id=task_id, records=actions, default_apply_status="planned")

    def append_records(
        self,
        *,
        task_id: str,
        records: list[Any],
        default_apply_status: str = "pending",
    ) -> int:
        """Insert or replace patch records without deleting existing task history."""

        with self.db.connection() as conn:
            for record in records:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO patches(
                        action_id, task_id, position_id, operation, field,
                        before_json, after_json, source, review_status,
                        apply_status, error_message, created_at, applied_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"{task_id}:{record.action_id}",
                        task_id,
                        record.position_id,
                        record.operation,
                        record.field,
                        dumps_json(record.before),
                        dumps_json(record.after),
                        record.source,
                        record.review_status,
                        getattr(record, "apply_status", default_apply_status),
                        getattr(record, "error_message", None),
                        utc_now_iso(),
                        None,
                    ),
                )
        return len(records)

    def replace_with_status(
        self,
        *,
        task_id: str,
        records: list[Any],
        default_apply_status: str = "pending",
    ) -> int:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM patches WHERE task_id = ?", (task_id,))
            for record in records:
                conn.execute(
                    """
                    INSERT INTO patches(
                        action_id, task_id, position_id, operation, field,
                        before_json, after_json, source, review_status,
                        apply_status, error_message, created_at, applied_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"{task_id}:{record.action_id}",
                        task_id,
                        record.position_id,
                        record.operation,
                        record.field,
                        dumps_json(record.before),
                        dumps_json(record.after),
                        record.source,
                        record.review_status,
                        getattr(record, "apply_status", default_apply_status),
                        getattr(record, "error_message", None),
                        utc_now_iso(),
                        None,
                    ),
                )
        return len(records)

    def update_apply_status(
        self,
        *,
        task_id: str,
        action_id: str,
        apply_status: str,
        error_message: str | None = None,
        applied_at: str | None = None,
    ) -> None:
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE patches
                SET apply_status = ?, error_message = ?, applied_at = ?
                WHERE task_id = ? AND (action_id = ? OR action_id = ?)
                """,
                (apply_status, error_message, applied_at, task_id, action_id, f"{task_id}:{action_id}"),
            )

    def list_for_task(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT action_id, task_id, position_id, operation, field, before_json,
                       after_json, source, review_status, apply_status, error_message,
                       created_at, applied_at
                FROM patches
                WHERE task_id = ?
                ORDER BY created_at, action_id
                """,
                (task_id,),
            ).fetchall()
        return [dict(row) for row in rows]


class RebuildArtifactRepository:
    """Persistence helpers for Template-First Rebuild artifacts."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def replace_content_blocks(
        self,
        *,
        task_id: str,
        source_document_id: str | None,
        artifact_json_path: str | Path,
        block_set: Any,
    ) -> int:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM content_blocks WHERE task_id = ?", (task_id,))
            for block in block_set.blocks:
                conn.execute(
                    """
                    INSERT INTO content_blocks(
                        block_id, task_id, source_document_id, source_position_id,
                        block_type, role, block_order, text_preview, text_hash,
                        style_id, risk_level, requires_review, artifact_json_path,
                        metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        block.block_id,
                        task_id,
                        source_document_id,
                        block.source_position_id,
                        block.block_type,
                        block.role,
                        block.order,
                        block.text_preview,
                        block.text_hash,
                        block.style_id,
                        block.risk_level,
                        1 if block.requires_review else 0,
                        str(artifact_json_path),
                        dumps_json(block.metadata),
                        utc_now_iso(),
                    ),
                )
        return len(block_set.blocks)

    def replace_template_slots(
        self,
        *,
        task_id: str,
        template_document_id: str | None,
        artifact_json_path: str | Path,
        slot_set: Any,
    ) -> int:
        with self.db.connection() as conn:
            conn.execute("DELETE FROM template_slots WHERE task_id = ?", (task_id,))
            for slot in slot_set.slots:
                conn.execute(
                    """
                    INSERT INTO template_slots(
                        slot_id, task_id, template_document_id, slot_type, slot_order,
                        label, target_style_id, section_index, anchor_position_id,
                        accepted_block_types_json, preserves_template_structure,
                        required, confidence, artifact_json_path, metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        slot.slot_id,
                        task_id,
                        template_document_id,
                        slot.slot_type,
                        slot.order,
                        slot.label,
                        slot.target_style_id,
                        slot.section_index,
                        slot.anchor_position_id,
                        dumps_json(slot.accepted_block_types),
                        1 if slot.preserves_template_structure else 0,
                        1 if slot.required else 0,
                        slot.confidence,
                        str(artifact_json_path),
                        dumps_json(slot.metadata),
                        utc_now_iso(),
                    ),
                )
        return len(slot_set.slots)

    def add_migration_plan(
        self,
        *,
        task_id: str,
        plan_json_path: str | Path,
        plan: Any,
        source_document_id: str | None = None,
        template_document_id: str | None = None,
        plan_id: str | None = None,
        status: str = "planned",
    ) -> str:
        plan_id = plan_id or new_id("migration")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO migration_plans(
                    plan_id, task_id, source_document_id, template_document_id,
                    plan_json_path, content_blocks_json_path, template_slots_json_path,
                    status, action_count, review_required_count, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan_id,
                    task_id,
                    source_document_id or getattr(plan, "source_document_id", None),
                    template_document_id or getattr(plan, "template_document_id", None),
                    str(plan_json_path),
                    getattr(plan, "content_blocks_path", None),
                    getattr(plan, "template_slots_path", None),
                    status,
                    len(getattr(plan, "actions", [])),
                    int((getattr(plan, "summary", {}) or {}).get("review_required_count", 0)),
                    dumps_json(getattr(plan, "summary", {})),
                    utc_now_iso(),
                ),
            )
        return plan_id

    def add_rebuild_run(
        self,
        *,
        task_id: str,
        rebuild_result_json_path: str | Path,
        result: Any,
        migration_plan_id: str | None = None,
        rebuild_id: str | None = None,
    ) -> str:
        rebuild_id = rebuild_id or new_id("rebuild")
        formatted_docx_path = None
        formatted_pdf_path = None
        for artifact in getattr(result, "artifacts", []):
            if artifact.artifact_type == "formatted_docx":
                formatted_docx_path = artifact.path
            elif artifact.artifact_type == "formatted_pdf":
                formatted_pdf_path = artifact.path
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO rebuild_runs(
                    rebuild_id, task_id, migration_plan_id, rebuild_result_json_path,
                    status, deliverable, formatted_docx_path, formatted_pdf_path,
                    step_count, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rebuild_id,
                    task_id,
                    migration_plan_id,
                    str(rebuild_result_json_path),
                    result.status,
                    1 if result.deliverable else 0,
                    formatted_docx_path,
                    formatted_pdf_path,
                    len(getattr(result, "steps", [])),
                    dumps_json(getattr(result, "summary", {})),
                    utc_now_iso(),
                ),
            )
        return rebuild_id

    def add_visual_review_run(
        self,
        *,
        task_id: str,
        visual_review_json_path: str | Path,
        result: Any,
        visual_review_id: str | None = None,
    ) -> str:
        visual_review_id = visual_review_id or new_id("visual")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO visual_review_runs(
                    visual_review_id, task_id, provider_name, model_name,
                    pdf_visual_review_json_path, source_pdf_path, status,
                    item_count, summary_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    visual_review_id,
                    task_id,
                    getattr(result, "provider", "zatechs_gemini"),
                    getattr(result, "model_name", None),
                    str(visual_review_json_path),
                    getattr(result, "pdf_path", None),
                    getattr(
                        result,
                        "status",
                        (getattr(result, "summary", {}) or {}).get("status", "UNAVAILABLE"),
                    ),
                    len(getattr(result, "items", [])),
                    dumps_json(getattr(result, "summary", {})),
                    utc_now_iso(),
                ),
            )
        return visual_review_id

    def list_visual_review_runs(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM visual_review_runs
                WHERE task_id = ?
                ORDER BY created_at DESC, visual_review_id
                """,
                (task_id,),
            ).fetchall()
        return [_decode_json_columns(dict(row)) for row in rows]

    def add_provider_capability(
        self,
        *,
        provider_name: str,
        capability: Any,
        status: str,
        task_id: str | None = None,
        model_name: str | None = None,
        error_message: str | None = None,
        provider_id: str | None = None,
    ) -> str:
        provider_id = provider_id or new_id("provider")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO provider_capabilities(
                    provider_id, task_id, provider_name, model_name, capability_json,
                    status, error_message, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    provider_id,
                    task_id,
                    provider_name,
                    model_name,
                    dumps_json(capability),
                    status,
                    error_message,
                    utc_now_iso(),
                ),
            )
        return provider_id

    def replace_provider_capabilities(
        self,
        *,
        capabilities: list[Any],
        task_id: str | None = None,
    ) -> int:
        """Persist the latest redacted capability snapshot.

        Global settings-page probes use ``task_id=None`` and replace the prior
        global snapshot. Task-scoped probes replace only rows for that task.
        """

        with self.db.connection() as conn:
            if task_id is None:
                conn.execute("DELETE FROM provider_capabilities WHERE task_id IS NULL")
            else:
                conn.execute("DELETE FROM provider_capabilities WHERE task_id = ?", (task_id,))
            for capability in capabilities:
                payload = capability.to_dict() if hasattr(capability, "to_dict") else dict(capability)
                provider_name = str(payload.get("provider_name") or payload.get("provider") or "unknown_provider")
                conn.execute(
                    """
                    INSERT INTO provider_capabilities(
                        provider_id, task_id, provider_name, model_name, capability_json,
                        status, error_message, checked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("provider"),
                        task_id,
                        provider_name,
                        payload.get("model_name"),
                        dumps_json(payload),
                        str(payload.get("status") or "UNAVAILABLE"),
                        payload.get("error_message"),
                        str(payload.get("checked_at") or utc_now_iso()),
                    ),
                )
        return len(capabilities)

    def list_latest_provider_capabilities(self, *, task_id: str | None = None) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            if task_id is None:
                rows = conn.execute(
                    """
                    SELECT provider_id, task_id, provider_name, model_name, capability_json,
                           status, error_message, checked_at
                    FROM provider_capabilities
                    WHERE task_id IS NULL
                    ORDER BY checked_at DESC, provider_name
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT provider_id, task_id, provider_name, model_name, capability_json,
                           status, error_message, checked_at
                    FROM provider_capabilities
                    WHERE task_id = ?
                    ORDER BY checked_at DESC, provider_name
                    """,
                    (task_id,),
                ).fetchall()
        return [_decode_json_columns(dict(row)) for row in rows]

    def list_content_blocks(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM content_blocks
                WHERE task_id = ?
                ORDER BY block_order, block_id
                """,
                (task_id,),
            ).fetchall()
        return [_decode_json_columns(dict(row)) for row in rows]

    def list_template_slots(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM template_slots
                WHERE task_id = ?
                ORDER BY slot_order, slot_id
                """,
                (task_id,),
            ).fetchall()
        return [_decode_json_columns(dict(row)) for row in rows]

class WorkflowSnapshotRepository:
    """Read-only structured task snapshots for GUI history/resume diagnostics."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            task = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if task is None:
                return None
            documents = conn.execute(
                "SELECT kind, file_path, file_hash, created_at FROM documents WHERE task_id = ? ORDER BY created_at",
                (task_id,),
            ).fetchall()
            profile = conn.execute(
                """
                SELECT profile_id, profile_json_path, template_hash, summary_json, created_at
                FROM template_profiles
                WHERE task_id = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (task_id,),
            ).fetchone()
            structure = conn.execute(
                """
                SELECT structure_id, structure_json_path, summary_json, created_at
                FROM thesis_structures
                WHERE task_id = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (task_id,),
            ).fetchone()
            reports = conn.execute(
                """
                SELECT report_id, report_json_path, report_html_path, summary_json, created_at
                FROM reports
                WHERE task_id = ?
                ORDER BY created_at DESC
                """,
                (task_id,),
            ).fetchall()
            agent_runs = conn.execute(
                """
                SELECT run_id, thread_id, node_name, status, input_summary, output_summary,
                       error_message, created_at
                FROM agent_runs
                WHERE task_id = ?
                ORDER BY created_at
                """,
                (task_id,),
            ).fetchall()
            review_rows = conn.execute(
                """
                SELECT COALESCE(user_decision, 'pending') AS decision, COUNT(*) AS count
                FROM review_items
                WHERE task_id = ?
                GROUP BY COALESCE(user_decision, 'pending')
                """,
                (task_id,),
            ).fetchall()
            visual_review_runs = conn.execute(
                """
                SELECT visual_review_id, provider_name, model_name, pdf_visual_review_json_path,
                       source_pdf_path, status, item_count, summary_json, created_at
                FROM visual_review_runs
                WHERE task_id = ?
                ORDER BY created_at DESC
                """,
                (task_id,),
            ).fetchall()
            position_edit_requests = conn.execute(
                """
                SELECT edit_request_id, position_id, user_intent, status,
                       context_json, created_at, updated_at
                FROM position_edit_requests
                WHERE task_id = ?
                ORDER BY created_at DESC
                """,
                (task_id,),
            ).fetchall()
            position_edit_plans = conn.execute(
                """
                SELECT edit_plan_id, edit_request_id, position_id, plan_json_path,
                       status, operation_count, requires_review, summary_json,
                       created_at
                FROM position_edit_plans
                WHERE task_id = ?
                ORDER BY created_at DESC
                """,
                (task_id,),
            ).fetchall()
            position_edit_runs = conn.execute(
                """
                SELECT edit_run_id, edit_plan_id, edit_request_id, position_id,
                       status, input_docx_path, output_docx_path,
                       apply_result_json_path, pdf_gate_result_json_path,
                       visual_review_json_path, summary_json, created_at
                FROM position_edit_runs
                WHERE task_id = ?
                ORDER BY created_at DESC
                """,
                (task_id,),
            ).fetchall()
            rebuild_runs = conn.execute(
                """
                SELECT rebuild_id, migration_plan_id, rebuild_result_json_path, status,
                       deliverable, formatted_docx_path, formatted_pdf_path,
                       step_count, summary_json, created_at
                FROM rebuild_runs
                WHERE task_id = ?
                ORDER BY created_at DESC
                """,
                (task_id,),
            ).fetchall()
            patch_rows = conn.execute(
                """
                SELECT apply_status, COUNT(*) AS count
                FROM patches
                WHERE task_id = ?
                GROUP BY apply_status
                """,
                (task_id,),
            ).fetchall()
            position_rows = conn.execute(
                """
                SELECT risk_level, COUNT(*) AS count
                FROM positions
                WHERE task_id = ?
                GROUP BY risk_level
                """,
                (task_id,),
            ).fetchall()
            position_changes = conn.execute(
                """
                SELECT
                    pos.position_id,
                    pos.object_type,
                    pos.text_preview,
                    pos.detected_role,
                    pos.risk_level AS position_risk_level,
                    pos.user_location_label,
                    pos.created_at AS position_created_at,
                    patch.action_id,
                    patch.operation,
                    patch.field,
                    patch.source,
                    patch.before_json,
                    patch.after_json,
                    patch.review_status,
                    patch.apply_status,
                    patch.error_message AS patch_error_message,
                    review.review_id,
                    review.user_decision,
                    review.issue AS review_issue,
                    review.final_action_json,
                    patch.created_at AS patch_created_at
                FROM positions AS pos
                LEFT JOIN patches AS patch
                  ON patch.task_id = pos.task_id AND patch.position_id = pos.position_id
                LEFT JOIN review_items AS review
                  ON review.task_id = pos.task_id AND review.position_id = pos.position_id
                WHERE pos.task_id = ?
                ORDER BY
                    COALESCE(pos.paragraph_index, 999999),
                    pos.position_id,
                    COALESCE(patch.created_at, ''),
                    COALESCE(review.created_at, ''),
                    COALESCE(patch.action_id, '')
                """,
                (task_id,),
            ).fetchall()

        return {
            "task": dict(task),
            "documents": [dict(row) for row in documents],
            "template_profile": _decode_json_columns(dict(profile)) if profile else None,
            "thesis_structure": _decode_json_columns(dict(structure)) if structure else None,
            "reports": [_decode_json_columns(dict(row)) for row in reports],
            "agent_runs": [dict(row) for row in agent_runs],
            "review_summary": _count_rows_to_dict(review_rows, "decision"),
            "rebuild_runs": [_decode_json_columns(dict(row)) for row in rebuild_runs],
            "visual_review_runs": [_decode_json_columns(dict(row)) for row in visual_review_runs],
            "position_edit_requests": [_decode_json_columns(dict(row)) for row in position_edit_requests],
            "position_edit_plans": [_decode_json_columns(dict(row)) for row in position_edit_plans],
            "position_edit_runs": [_decode_json_columns(dict(row)) for row in position_edit_runs],
            "patch_summary": _count_rows_to_dict(patch_rows, "apply_status"),
            "position_summary": _count_rows_to_dict(position_rows, "risk_level"),
            "position_changes": [_decode_json_columns(dict(row)) for row in position_changes],
        }


class DiagnosticRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT diagnostic_id, task_id, file_path, redacted, created_at
                FROM diagnostics
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_records(self, diagnostic_ids: list[str]) -> int:
        if not diagnostic_ids:
            return 0
        with self.db.connection() as conn:
            placeholders = ",".join("?" for _ in diagnostic_ids)
            count = conn.execute(
                f"SELECT COUNT(*) FROM diagnostics WHERE diagnostic_id IN ({placeholders})",
                diagnostic_ids,
            ).fetchone()[0]
            conn.execute(f"DELETE FROM diagnostics WHERE diagnostic_id IN ({placeholders})", diagnostic_ids)
        return int(count)


@dataclass(frozen=True)
class Repositories:
    tasks: TaskRepository
    documents: DocumentRepository
    template_profiles: TemplateProfileRepository
    templates: TemplateLibraryRepository
    thesis_structures: ThesisStructureRepository
    positions: PositionRepository
    position_edits: PositionEditRepository
    review_items: ReviewItemRepository
    patches: PatchRepository
    agent_runs: AgentRunRepository
    json: GenericJsonRepository
    snapshots: WorkflowSnapshotRepository
    diagnostics: DiagnosticRepository
    rebuild_artifacts: RebuildArtifactRepository


def build_repositories(db: Database) -> Repositories:
    return Repositories(
        tasks=TaskRepository(db),
        documents=DocumentRepository(db),
        template_profiles=TemplateProfileRepository(db),
        templates=TemplateLibraryRepository(db),
        thesis_structures=ThesisStructureRepository(db),
        positions=PositionRepository(db),
        position_edits=PositionEditRepository(db),
        review_items=ReviewItemRepository(db),
        patches=PatchRepository(db),
        agent_runs=AgentRunRepository(db),
        json=GenericJsonRepository(db),
        snapshots=WorkflowSnapshotRepository(db),
        diagnostics=DiagnosticRepository(db),
        rebuild_artifacts=RebuildArtifactRepository(db),
    )


def _decode_json_columns(row: dict[str, Any]) -> dict[str, Any]:
    decoded = dict(row)
    for key in list(decoded):
        if key.endswith("_json") and isinstance(decoded[key], str):
            try:
                decoded[key] = json.loads(decoded[key])
            except json.JSONDecodeError:
                decoded[key] = None
    return decoded


def _count_rows_to_dict(rows: list[Mapping[str, Any]], key_name: str) -> dict[str, int]:
    summary = {"total": 0}
    for row in rows:
        key = str(row[key_name])
        count = int(row["count"])
        summary[key] = summary.get(key, 0) + count
        summary["total"] += count
        if key == "apply_similar":
            summary["accept"] = summary.get("accept", 0) + count
    return summary


def _decision_value_for_storage(decision: Any) -> str:
    value = str(getattr(decision, "decision", ""))
    if value == "accept" and bool(getattr(decision, "apply_to_similar", False)):
        return "apply_similar"
    return value
