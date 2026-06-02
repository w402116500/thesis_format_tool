"""Redacted diagnostic bundle exporter."""

from __future__ import annotations

import json
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tools.db.database import Database, utc_now_iso
from tools.environment.preflight import PreflightReport, run_preflight
from tools.runtime_paths import PROJECT_ROOT

INTERMEDIATE_JSON_FILES = [
    "format_profile.json",
    "thesis_structure.json",
    "document_position_index.json",
    "format_plan.json",
    "approved_format_plan.json",
    "patch_set.json",
    "apply_result.json",
    "report.json",
]
SECRET_KEYS = {"api_key", "apikey", "secret", "password", "token", "authorization"}
PROMPT_KEYS = {"prompt", "raw_prompt", "full_prompt", "system_prompt", "user_prompt"}
FULL_TEXT_KEYS = {"text", "full_text", "body_text", "document_text", "raw_ooxml", "ooxml", "xml"}
TEXT_PREVIEW_LIMIT = 20


@dataclass(frozen=True)
class DiagnosticBundleResult:
    diagnostic_id: str
    task_id: str | None
    file_path: str
    redacted: bool


class DiagnosticBundleExporter:
    """Create a minimal redacted diagnostic ZIP.

    The bundle intentionally excludes API keys, full paper text, full prompts, and
    raw OOXML by default.
    """

    def __init__(self, db: Database | None = None, project_root: Path = PROJECT_ROOT) -> None:
        self.db = db or Database()
        self.project_root = project_root

    def export(
        self,
        *,
        output_dir: str | Path,
        task_id: str | None = None,
        preflight: PreflightReport | None = None,
    ) -> DiagnosticBundleResult:
        diagnostic_id = f"diag_{utc_now_iso().replace(':', '').replace('+', 'Z')}"
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        bundle_path = output / f"{diagnostic_id}.zip"
        preflight = preflight or run_preflight()
        summary = {
            "diagnostic_id": diagnostic_id,
            "task_id": task_id,
            "created_at": utc_now_iso(),
            "redacted": True,
            "schema_version": 1,
            "preflight": preflight.to_dict(),
            "privacy": {
                "excluded": [
                    "API keys",
                    "environment variable values",
                    "full thesis text",
                    "full LLM prompts",
                    "raw OOXML",
                    "DOCX binaries",
                ],
                "included": [
                    "task status summary",
                    "redacted database task snapshot",
                    "redacted intermediate JSON summaries",
                    "environment check results",
                ],
            },
        }
        task_snapshot = None
        intermediates: list[dict[str, Any]] = []
        if task_id:
            summary["task"] = self._load_task_summary(task_id)
            task_snapshot = self._load_task_snapshot(task_id)
            if task_snapshot is not None:
                summary["task_snapshot"] = _compact_snapshot_summary(task_snapshot)
            intermediates = self._collect_intermediate_json(task_id, task_snapshot)
            summary["intermediate_json"] = [
                {
                    "name": item["name"],
                    "exists": item["exists"],
                    "included": item["included"],
                    "reason": item.get("reason"),
                    "schema_version": item.get("schema_version"),
                }
                for item in intermediates
            ]

        with zipfile.ZipFile(bundle_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("summary.json", json.dumps(summary, ensure_ascii=False, indent=2))
            zf.writestr("preflight.json", json.dumps(preflight.to_dict(), ensure_ascii=False, indent=2))
            if task_snapshot is not None:
                zf.writestr(
                    "task_snapshot.redacted.json",
                    json.dumps(_redact_value(task_snapshot), ensure_ascii=False, indent=2),
                )
            for item in intermediates:
                if item["included"]:
                    zf.writestr(
                        f"intermediate/{item['name']}",
                        json.dumps(item["content"], ensure_ascii=False, indent=2),
                    )
            zf.writestr(
                "README.txt",
                (
                    "Redacted diagnostic bundle. API keys, environment values, full paper text, "
                    "full prompts, raw OOXML, and DOCX binaries are excluded by default.\n"
                ),
            )

        self._record(diagnostic_id, task_id, bundle_path)
        return DiagnosticBundleResult(
            diagnostic_id=diagnostic_id,
            task_id=task_id,
            file_path=str(bundle_path),
            redacted=True,
        )

    def _load_task_summary(self, task_id: str) -> dict | None:
        try:
            with self.db.connection() as conn:
                row = conn.execute(
                    "SELECT task_id, status, stage, progress, created_at, updated_at, error_message FROM tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
            return dict(row) if row else None
        except Exception as exc:
            return {"task_id": task_id, "load_error": str(exc)}

    def _load_task_snapshot(self, task_id: str) -> dict[str, Any] | None:
        try:
            from tools.db.repositories import WorkflowSnapshotRepository

            return WorkflowSnapshotRepository(self.db).get(task_id)
        except Exception as exc:
            return {"task": {"task_id": task_id}, "load_error": str(exc)}

    def _collect_intermediate_json(
        self,
        task_id: str,
        task_snapshot: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        task_output_dir = _task_output_dir(task_snapshot)
        items: list[dict[str, Any]] = []
        for name in INTERMEDIATE_JSON_FILES:
            if task_output_dir is None:
                items.append({"name": name, "exists": False, "included": False, "reason": "task_output_dir_unavailable"})
                continue
            path = task_output_dir / name
            if not path.is_file():
                items.append({"name": name, "exists": False, "included": False, "reason": "missing"})
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                items.append({"name": name, "exists": True, "included": False, "reason": f"invalid_json:{exc.__class__.__name__}"})
                continue
            redacted = _redact_value(raw)
            items.append(
                {
                    "name": name,
                    "exists": True,
                    "included": True,
                    "schema_version": raw.get("schema_version") if isinstance(raw, dict) else None,
                    "content": redacted,
                }
            )
        return items

    def _record(self, diagnostic_id: str, task_id: str | None, bundle_path: Path) -> None:
        try:
            self.db.initialize()
            with self.db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO diagnostics(diagnostic_id, task_id, file_path, redacted, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (diagnostic_id, task_id, str(bundle_path), 1, utc_now_iso()),
                )
        except Exception:
            # Diagnostics export should still succeed even if recording fails.
            pass


def export_diagnostic_bundle(output_dir: str | Path, task_id: str | None = None) -> DiagnosticBundleResult:
    return DiagnosticBundleExporter().export(output_dir=output_dir, task_id=task_id)


def _task_output_dir(task_snapshot: dict[str, Any] | None) -> Path | None:
    task = task_snapshot.get("task") if isinstance(task_snapshot, dict) else None
    if not isinstance(task, dict):
        return None
    output_dir = task.get("output_dir")
    task_id = task.get("task_id")
    if not output_dir or not task_id:
        return None
    return Path(str(output_dir)) / str(task_id)


def _compact_snapshot_summary(task_snapshot: dict[str, Any]) -> dict[str, Any]:
    task = task_snapshot.get("task") if isinstance(task_snapshot.get("task"), dict) else {}
    return {
        "task": _redact_value(task),
        "document_count": len(task_snapshot.get("documents", [])) if isinstance(task_snapshot.get("documents"), list) else 0,
        "report_count": len(task_snapshot.get("reports", [])) if isinstance(task_snapshot.get("reports"), list) else 0,
        "agent_run_count": len(task_snapshot.get("agent_runs", [])) if isinstance(task_snapshot.get("agent_runs"), list) else 0,
        "review_summary": _redact_value(task_snapshot.get("review_summary", {})),
        "patch_summary": _redact_value(task_snapshot.get("patch_summary", {})),
        "position_summary": _redact_value(task_snapshot.get("position_summary", {})),
    }


def _redact_value(value: Any, key: str | None = None) -> Any:
    key_text = (key or "").lower()
    if key_text in SECRET_KEYS:
        return "***REDACTED***"
    if key_text in PROMPT_KEYS:
        return "***PROMPT_REDACTED***"
    if key_text in FULL_TEXT_KEYS:
        return "***CONTENT_REDACTED***"
    if isinstance(value, dict):
        return {str(item_key): _redact_value(item_value, str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, list):
        return [_redact_value(item, key) for item in value]
    if isinstance(value, str):
        if key_text in {"text_preview", "preview", "message", "error_message", "reason", "issue"}:
            return _truncate(value, TEXT_PREVIEW_LIMIT)
        return _redact_secret_like_text(value)
    return value


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return _redact_secret_like_text(value)
    return _redact_secret_like_text(value[:limit] + "…")


def _redact_secret_like_text(value: str) -> str:
    lowered = value.lower()
    if "chat_model_api_key" in lowered or "api_key=" in lowered or "authorization:" in lowered:
        return "***REDACTED***"
    return value
