"""Run automated workflow smoke checks against the GUI manual QA seed bundle.

This is not a replacement for visible desktop QA.  It proves that the synthetic
seed files can exercise the backend workflow paths expected by the manual GUI
checklist: check-only, auto-fix, human-review pause/resume, apply-to-similar,
review DOCX output, position summary export, cooperative cancellation, and
corrupted-DOCX failure recovery.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


if __package__ in {None, ""}:  # pragma: no cover - script-path execution support
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.app.models import CreateTaskRequest, TaskStatus, WorkflowOptions
from tools.app.task_service import TaskService
from tools.core.human_review import ReviewDecision
from tools.db.database import initialize_database, utc_now_iso
from tools.db.repositories import sha256_file
from tools.qa.sample_docx_factory import create_complex_thesis_docx
from tools.qa.gui_manual_qa_seed import GuiManualQaSeedOptions, create_gui_manual_qa_seed

DEFAULT_SEED_DIR = Path("build") / "gui-manual-qa"
DEFAULT_REPORT = Path("build") / "gui-manual-qa-smoke-report.json"


@dataclass(frozen=True)
class GuiManualQaSeedSmokeOptions:
    seed_dir: Path = DEFAULT_SEED_DIR
    output_dir: Path = DEFAULT_SEED_DIR / "workflow-smoke"
    report_path: Path = DEFAULT_REPORT
    db_path: Path | None = None
    create_seed: bool = True
    run_ooxml_validation: bool = False


def run_gui_manual_qa_seed_smoke(options: GuiManualQaSeedSmokeOptions) -> dict[str, Any]:
    seed_dir = options.seed_dir.resolve()
    output_dir = options.output_dir.resolve()
    report_path = options.report_path.resolve()
    if options.create_seed:
        create_gui_manual_qa_seed(
            GuiManualQaSeedOptions(
                output_dir=seed_dir,
                checklist_path=seed_dir.parent / "manual-release-qa-checklist.md",
            )
        )
    samples = _sample_paths(seed_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = (options.db_path or output_dir / "gui-manual-qa-smoke.sqlite").resolve()
    service = TaskService(db=initialize_database(db_path))

    cases: list[dict[str, Any]] = []
    cases.append(_run_check_only_case(service, samples, output_dir, options.run_ooxml_validation))
    cases.append(_run_auto_fix_case(service, samples, output_dir, options.run_ooxml_validation))
    cases.append(_run_review_resume_case(service, samples, output_dir, options.run_ooxml_validation))
    cases.append(_run_cancelled_case(service, samples, output_dir, options.run_ooxml_validation))
    cases.append(_run_corrupted_case(service, samples, output_dir, options.run_ooxml_validation))

    report = _build_report(
        options=options,
        seed_dir=seed_dir,
        output_dir=output_dir,
        db_path=db_path,
        cases=cases,
        samples=samples,
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def _sample_paths(seed_dir: Path) -> dict[str, Path]:
    samples_dir = seed_dir / "samples"
    samples = {
        "template": samples_dir / "school-template.docx",
        "check_only": samples_dir / "thesis-check-only.docx",
        "auto_fix": samples_dir / "thesis-auto-fix.docx",
        "review": samples_dir / "thesis-needs-review.docx",
        "corrupted": samples_dir / "thesis-corrupted.docx",
    }
    missing = [str(path) for path in samples.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError("GUI manual QA seed files are missing: " + ", ".join(missing))
    return samples


def _run_check_only_case(
    service: TaskService,
    samples: dict[str, Path],
    output_dir: Path,
    run_ooxml_validation: bool,
) -> dict[str, Any]:
    result = service.run_workflow(
        CreateTaskRequest(samples["template"], samples["check_only"], output_dir),
        WorkflowOptions(
            auto_fix=False,
            check_only=True,
            review_docx=False,
            require_review=False,
            run_ooxml_validation=run_ooxml_validation,
        ),
    )
    state = service.get_task_state(result.task_id)
    checks = {
        "completed": result.status == TaskStatus.COMPLETED,
        "mode_check_only": result.summary.get("mode") == "check_only",
        "no_formatted_docx": bool(state and state.outputs.get("formatted_docx") is None),
        "report_html_exists": _exists(state.outputs.get("report_html") if state else None),
        "comparison_exists": _exists(state.outputs.get("comparison_md") if state else None),
    }
    return _case_result("check_only", result.task_id, result.status.value, checks, result.summary, state.outputs if state else {})


def _run_auto_fix_case(
    service: TaskService,
    samples: dict[str, Path],
    output_dir: Path,
    run_ooxml_validation: bool,
) -> dict[str, Any]:
    result = service.run_workflow(
        CreateTaskRequest(samples["template"], samples["auto_fix"], output_dir),
        WorkflowOptions(
            auto_fix=True,
            check_only=False,
            review_docx=True,
            require_review=False,
            run_ooxml_validation=run_ooxml_validation,
        ),
    )
    state = service.get_task_state(result.task_id)
    comparison_text = _read_text(state.outputs.get("comparison_md") if state else None)
    position_summary_path = service.write_position_summary_markdown(result.task_id)
    position_summary_text = _read_text(position_summary_path)
    checks = {
        "completed": result.status == TaskStatus.COMPLETED,
        "mode_auto_fix": result.summary.get("mode") == "auto_fix",
        "formatted_docx_exists": _exists(state.outputs.get("formatted_docx") if state else None),
        "review_docx_exists": _exists(state.outputs.get("review_docx") if state else None),
        "report_html_exists": _exists(state.outputs.get("report_html") if state else None),
        "comparison_exists": bool(comparison_text),
        "comparison_privacy_notice": "不包含 API Key" in comparison_text and "原始 OOXML" in comparison_text,
        "applied_changes_recorded": int(result.summary.get("applied_count", 0)) > 0,
        "review_comments_recorded": int(result.summary.get("review_comment_count", 0)) > 0,
        "position_changes_recorded": len(service.list_position_changes(result.task_id)) > 0,
        "position_summary_exists": _exists(position_summary_path),
        "position_summary_privacy_notice": "API Key" in position_summary_text
        and "完整 Prompt" in position_summary_text
        and "原始 OOXML" in position_summary_text,
        "position_summary_has_rows": "| 1 |" in position_summary_text,
        "position_summary_no_ooxml": "<w:" not in position_summary_text and "</w:" not in position_summary_text,
    }
    summary = {**result.summary, "position_change_count": len(service.list_position_changes(result.task_id))}
    outputs = dict(state.outputs) if state else {}
    outputs["position_summary_md"] = position_summary_path
    return _case_result("auto_fix", result.task_id, result.status.value, checks, summary, outputs)


def _run_review_resume_case(
    service: TaskService,
    samples: dict[str, Path],
    output_dir: Path,
    run_ooxml_validation: bool,
) -> dict[str, Any]:
    paused = service.run_workflow(
        CreateTaskRequest(samples["template"], samples["review"], output_dir),
        WorkflowOptions(
            auto_fix=True,
            check_only=False,
            review_docx=True,
            require_review=True,
            run_ooxml_validation=run_ooxml_validation,
        ),
    )
    queue_state = service.get_review_queue_state_for_task(paused.task_id)
    latest = service.find_latest_waiting_review_task()
    decisions = [
        ReviewDecision(
            review_id=card.review_id,
            decision="apply_similar" if index == 0 and "apply_similar" in card.choices else "accept",
        )
        for index, card in enumerate(queue_state.cards)
    ]
    resumed = service.resume_after_review(
        paused.task_id,
        decisions,
        WorkflowOptions(
            auto_fix=True,
            check_only=False,
            review_docx=True,
            require_review=True,
            run_ooxml_validation=run_ooxml_validation,
        ),
    )
    final_state = service.get_task_state(paused.task_id)
    review_summary = resumed.summary.get("review_summary") if isinstance(resumed.summary.get("review_summary"), dict) else {}
    review_records = resumed.summary.get("review_records") if isinstance(resumed.summary.get("review_records"), list) else []
    checks = {
        "paused_for_review": paused.status == TaskStatus.WAITING_REVIEW,
        "review_cards_present": queue_state.total > 0 and queue_state.pending > 0,
        "latest_waiting_review_found": bool(latest and latest.task_id == paused.task_id),
        "resumed_completed": resumed.status == TaskStatus.COMPLETED,
        "formatted_docx_exists": _exists(final_state.outputs.get("formatted_docx") if final_state else None),
        "review_docx_exists": _exists(final_state.outputs.get("review_docx") if final_state else None),
        "apply_similar_recorded": int(review_summary.get("applied_similar", 0)) > 0
        or any("应用到类似项" in str(item.get("review_decision", "")) for item in review_records if isinstance(item, dict)),
        "pending_cleared": int(review_summary.get("pending", 0)) == 0,
    }
    summary = {
        **resumed.summary,
        "initial_review_required": paused.summary.get("review_required"),
        "queue_total": queue_state.total,
        "queue_pending": queue_state.pending,
    }
    return _case_result("review_resume", paused.task_id, resumed.status.value, checks, summary, final_state.outputs if final_state else {})


def _run_cancelled_case(
    service: TaskService,
    samples: dict[str, Path],
    output_dir: Path,
    run_ooxml_validation: bool,
) -> dict[str, Any]:
    cancel_dir = output_dir / "cancel-inputs"
    long_thesis = create_complex_thesis_docx(cancel_dir / "thesis-cancel-long.docx", body_paragraph_count=60)
    before_hash = sha256_file(long_thesis)
    calls = {"count": 0}

    def cancel_after_first_safe_point() -> bool:
        calls["count"] += 1
        return calls["count"] >= 2

    result = service.run_workflow(
        CreateTaskRequest(samples["template"], long_thesis, output_dir),
        WorkflowOptions(
            auto_fix=True,
            check_only=False,
            review_docx=True,
            require_review=False,
            run_ooxml_validation=run_ooxml_validation,
            cancel_check=cancel_after_first_safe_point,
        ),
    )
    after_hash = sha256_file(long_thesis)
    state = service.get_task_state(result.task_id)
    checks = {
        "cancelled": result.status == TaskStatus.CANCELLED,
        "stage_failed_for_recovery": result.stage.value == "failed",
        "original_preserved": before_hash == after_hash,
        "no_deliverable_outputs": not (state and (state.outputs.get("formatted_docx") or state.outputs.get("review_docx"))),
        "message_mentions_cancelled": "取消" in result.message,
        "cancel_check_called": calls["count"] >= 2,
    }
    summary = {**result.summary, "cancel_check_calls": calls["count"]}
    return _case_result("cancelled_workflow", result.task_id, result.status.value, checks, summary, state.outputs if state else {})


def _run_corrupted_case(
    service: TaskService,
    samples: dict[str, Path],
    output_dir: Path,
    run_ooxml_validation: bool,
) -> dict[str, Any]:
    before_hash = sha256_file(samples["corrupted"])
    result = service.run_workflow(
        CreateTaskRequest(samples["template"], samples["corrupted"], output_dir),
        WorkflowOptions(
            auto_fix=False,
            check_only=True,
            require_review=False,
            run_ooxml_validation=run_ooxml_validation,
        ),
    )
    after_hash = sha256_file(samples["corrupted"])
    state = service.get_task_state(result.task_id)
    checks = {
        "failed_as_expected": result.status == TaskStatus.FAILED,
        "docx_corruption_error": result.summary.get("error_type") == "DOCX_CORRUPTION_RISK",
        "original_preserved": before_hash == after_hash,
        "no_outputs": not any(state.outputs.values()) if state else False,
        "message_mentions_preserved": "原文件未被覆盖" in result.message,
    }
    return _case_result("corrupted_docx", result.task_id, result.status.value, checks, result.summary, state.outputs if state else {})


def _case_result(
    name: str,
    task_id: str,
    workflow_status: str,
    checks: dict[str, bool],
    summary: dict[str, Any],
    outputs: dict[str, str | None],
) -> dict[str, Any]:
    return {
        "name": name,
        "task_id": task_id,
        "status": "PASS" if all(checks.values()) else "FAIL",
        "workflow_status": workflow_status,
        "checks": checks,
        "counts": _counts(summary),
        "outputs": {key: str(value) if value else None for key, value in outputs.items()},
    }


def _counts(summary: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "mode",
        "status",
        "delivery_status",
        "applied_count",
        "failed_count",
        "skipped_count",
        "blocking_count",
        "warning_count",
        "review_comment_count",
        "initial_review_required",
        "queue_total",
        "queue_pending",
        "error_type",
        "position_change_count",
    ]
    return {key: summary.get(key) for key in keys if key in summary}


def _build_report(
    *,
    options: GuiManualQaSeedSmokeOptions,
    seed_dir: Path,
    output_dir: Path,
    db_path: Path,
    cases: list[dict[str, Any]],
    samples: dict[str, Path],
) -> dict[str, Any]:
    failed = [case for case in cases if case["status"] != "PASS"]
    return {
        "schema_version": 1,
        "kind": "gui_manual_qa_seed_smoke",
        "status": "PASS" if not failed else "FAIL",
        "created_at": utc_now_iso(),
        "summary": {
            "case_count": len(cases),
            "passed": len(cases) - len(failed),
            "failed": len(failed),
            "failed_cases": [case["name"] for case in failed],
        },
        "inputs": {
            "seed_dir": str(seed_dir),
            "sample_names": {key: path.name for key, path in samples.items()},
        },
        "storage": {
            "output_dir": str(output_dir),
            "db_path": str(db_path),
            "report_path": str(options.report_path.resolve()),
        },
        "cases": cases,
        "privacy": {
            "synthetic_only": True,
            "excludes": ["API keys", "environment values", "full thesis text", "full prompts", "raw OOXML"],
            "included": ["sample file names", "task ids", "status counts", "local output paths"],
        },
    }


def _exists(value: str | None) -> bool:
    return bool(value and Path(value).is_file())


def _read_text(value: str | None) -> str:
    if not value:
        return ""
    path = Path(value)
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run workflow smoke checks over GUI manual QA seed files.")
    parser.add_argument("--seed-dir", type=Path, default=DEFAULT_SEED_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_SEED_DIR / "workflow-smoke")
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--db-path", type=Path)
    parser.add_argument("--no-create-seed", action="store_true", help="Use existing seed files instead of generating them first.")
    parser.add_argument("--run-ooxml-validation", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    report = run_gui_manual_qa_seed_smoke(
        GuiManualQaSeedSmokeOptions(
            seed_dir=args.seed_dir,
            output_dir=args.output_dir,
            report_path=args.report,
            db_path=args.db_path,
            create_seed=not args.no_create_seed,
            run_ooxml_validation=args.run_ooxml_validation,
        )
    )
    print(
        "GUI_MANUAL_QA_SEED_SMOKE_RESULT "
        + json.dumps(
            {
                "status": report["status"],
                "case_count": report["summary"]["case_count"],
                "failed": report["summary"]["failed"],
                "report": str(args.report),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
