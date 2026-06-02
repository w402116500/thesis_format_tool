"""Task orchestration service for GUI and internal CLI."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

from tools.agents.format_planning_agent import FormatPlanningAgent
from tools.agents.llm_client import ChatModelClient, redact_error_message
from tools.app.models import (
    CacheCleanupResult,
    CreateTaskRequest,
    DiagnosticCleanupResult,
    DiagnosticSummary,
    ErrorType,
    HistoryTaskSummary,
    PositionChangeSummary,
    PositionEditRequestResult,
    PositionEditRunResult,
    PreviewResult,
    ProviderCapabilityState,
    ProviderCapabilitySummary,
    RegenerateResult,
    ReviewCard,
    ReviewQueueState,
    RollbackResult,
    TaskStage,
    TaskState,
    TaskStatus,
    TemplateSummary,
    WorkflowOptions,
    WorkflowProgressEvent,
    WorkflowResult,
)
from tools.core.format_applier import ApplyResult, FormatApplier, PatchApplyResult
from tools.core.format_planner import FormatPlan
from tools.core.format_verifier import FormatVerifier, VerificationIssue, VerificationReport
from tools.core.human_review import HumanReviewGate, ReviewDecision, ReviewItem, ReviewQueue, queue_to_user_cards
from tools.core.patch_builder import PatchBuilder, PatchSet
from tools.core.pdf_preview import convert_docx_to_pdf
from tools.core.position_edit import (
    POSITION_EDIT_RUN_SCHEMA_VERSION,
    PositionEditExecutor,
    PositionEditPlan,
    PositionEditPlanner,
    PositionEditRun,
)
from tools.core.position_indexer import DocumentPositionIndex, PositionIndexer
from tools.core.review_docx import ReviewDocxGenerator, ReviewDocxResult
from tools.core.template_profile import TemplateProfiler, TemplateProfile
from tools.core.thesis_analyzer import ThesisAnalyzer, ThesisStructure
from tools.db.database import Database, initialize_database, utc_now_iso
from tools.db.repositories import Repositories, build_repositories, sha256_file
from tools.diagnostics.diagnostic_bundle import DiagnosticBundleExporter, DiagnosticBundleResult
from tools.environment.provider_capabilities import (
    ProviderCapabilitySnapshot,
    probe_provider_capabilities,
    snapshot_from_provider_rows,
)
from tools.rebuild import (
    PHASE110_PIPELINE_MODE,
    ContentBlockSet,
    MigrationAction,
    MigrationPlan,
    MigrationPlanner,
    Phase110AcceptanceBuilder,
    RebuildResult,
    TemplateFirstRebuilder,
    TemplateSlotDetector,
    TemplateSlotSet,
    ThesisContentExtractor,
    run_phase110_pipeline,
)
from tools.rebuild.schemas import PdfVisualReviewResult, RebuildArtifact, RebuildStepResult
from tools.rebuild.visual_qa import ZaGeminiVisualQaClient
from tools.rebuild.visual_review_bridge import merge_visual_review_into_report, visual_review_items_for_human_review
from tools.runtime_paths import DATA_DIR
from tools.phase111.pipeline import run_phase111_pipeline
from tools.windows.word_fields import WordRefreshResult, refresh_docx_fields


CACHE_DIR_NAMES = {"cache", "smoke_output"}
CACHE_DIR_PREFIXES = ("phase",)
CACHE_DIR_SUFFIXES = ("_smoke",)
DELIVERY_MANIFEST_SCHEMA_VERSION = "workflow_delivery_manifest.v1"
PHASE111_PIPELINE_MODE = "phase111_ai_first"


def _is_cache_dir(name: str) -> bool:
    return name in CACHE_DIR_NAMES or (
        any(name.startswith(prefix) for prefix in CACHE_DIR_PREFIXES)
        and any(name.endswith(suffix) for suffix in CACHE_DIR_SUFFIXES)
    )


def _safe_artifact_name(value: str | None) -> str:
    if not value:
        return "all"
    safe = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "-" for ch in value)
    return safe.strip("-") or "patch"


def _matches_action_id(stored_action_id: str, requested_action_id: str) -> bool:
    return stored_action_id == requested_action_id or stored_action_id.endswith(f":{requested_action_id}")


def _strip_task_prefix(value: str) -> str:
    if ":" not in value:
        return value
    return value.rsplit(":", 1)[-1]


def _safe_preview(value: object, limit: int = 80) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    if not text:
        return None
    return text if len(text) <= limit else text[:limit] + "…"


def _render_position_summary_markdown(task_id: str, changes: list[PositionChangeSummary]) -> str:
    lines = [
        "# 结构化位置修改摘要",
        "",
        f"- 任务：`{task_id}`",
        f"- 位置数量：`{len(changes)}`",
        "- 隐私说明：本摘要只包含位置标签、短文本预览、结构化动作和状态；不包含 API Key、完整 Prompt、原始 OOXML 或论文全文。",
        "",
        "| 序号 | 位置 | 位置ID | 对象 | 动作 | 修改前 | 修改后 | 状态 | 预览 |",
        "|---:|---|---|---|---|---|---|---|---|",
    ]
    if not changes:
        lines.append("| 0 | 暂无 | — | — | — | — | — | — | — |")
    for index, change in enumerate(changes, start=1):
        object_label = change.object_type + (f"/{change.detected_role}" if change.detected_role else "")
        status = "；".join(
            part
            for part in [
                f"执行={change.apply_status}" if change.apply_status else "",
                f"评审={change.review_decision}" if change.review_decision else "",
                f"风险={change.risk_level}" if change.risk_level else "",
            ]
            if part
        ) or "未产生修改"
        lines.append(
            "| "
            + " | ".join(
                [
                    str(index),
                    _md_cell(change.location),
                    _md_cell(change.position_id),
                    _md_cell(object_label),
                    _md_cell(change.operation or change.reason or "仅建立位置索引"),
                    _md_cell(_compact_delta(change.before)),
                    _md_cell(_compact_delta(change.after)),
                    _md_cell(status),
                    _md_cell(change.text_preview or ""),
                ]
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "## 后续复核建议",
            "",
            "- 若需要调整特定位置，请记录“位置”列和任务 ID，不需要复制 JSON、OOXML 或数据库内容。",
            "- 对 high/medium 风险项优先回到人工评审或重新生成流程，不直接改写原始论文。",
            "",
        ]
    )
    return "\n".join(lines)


def _compact_delta(value: dict[str, object]) -> str:
    if not value:
        return "—"
    preferred = [f"{key}={value[key]}" for key in ["style_id", "detected_role", "object_type"] if key in value]
    if preferred:
        return "；".join(preferred)
    return "；".join(f"{key}={value[key]}" for key in sorted(value)[:3])


def _md_cell(value: object) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    text = text.replace("|", "\\|")
    return text if len(text) <= 120 else text[:120] + "…"


def _provider_state_from_snapshot(snapshot: ProviderCapabilitySnapshot) -> ProviderCapabilityState:
    return ProviderCapabilityState(
        checked_at=snapshot.checked_at,
        overall_status=snapshot.overall_status,
        overall_message=snapshot.overall_message,
        capabilities=[
            ProviderCapabilitySummary(
                provider_name=capability.provider_name,
                display_name=capability.display_name,
                category=capability.category,
                status=capability.status,
                configured=capability.configured,
                available=capability.available,
                user_message=capability.user_message,
                model_name=capability.model_name,
                checked_at=capability.checked_at,
                details=list(capability.details),
                error_message=capability.error_message,
            )
            for capability in snapshot.capabilities
        ],
    )


class WorkflowCancelled(RuntimeError):
    """Internal control-flow signal for cooperative user cancellation."""


def _strip_task_review_prefix(value: str, task_id: str) -> str:
    prefix = f"{task_id}:"
    return value[len(prefix):] if value.startswith(prefix) else value


def _visual_review_position_label(row: dict[str, object], action: dict[str, object]) -> str:
    parts: list[str] = []
    page = action.get("page")
    region = action.get("region")
    if page:
        parts.append(f"第 {page} 页")
    if region:
        parts.append(str(region))
    position_id = row.get("position_id")
    if position_id:
        parts.append(str(position_id))
    return " / ".join(parts) if parts else "PDF 视觉审核"


def _visual_review_risk_level(action: dict[str, object]) -> str:
    severity = str(action.get("severity") or "WARNING")
    if severity == "BLOCKING":
        return "blocking"
    if severity == "WARNING":
        return "high"
    return "medium"


def _migration_plan_requires_review(plan: MigrationPlan) -> bool:
    return any(action.review_status == "required" for action in plan.actions)


def _review_items_for_migration_plan(task_id: str, plan: MigrationPlan, content_blocks) -> list[Any]:
    block_by_id = {block.block_id: block for block in content_blocks.blocks}
    items: list[Any] = []
    for action in plan.actions:
        if action.review_status != "required":
            continue
        block = block_by_id.get(action.source_block_id)
        position_id = action.metadata.get("source_position_id") if isinstance(action.metadata, dict) else None
        position_id = str(position_id or (block.source_position_id if block else action.source_block_id))
        preview = block.text_preview if block else action.source_block_id
        items.append(
            ReviewItem(
                review_id=f"rebuild-{len(items) + 1:04d}",
                task_id=task_id,
                action_id=action.action_id,
                position_id=position_id,
                issue="模板优先重建：内容迁移需要人工确认",
                suggested_action={
                    "source": "template_first_rebuild",
                    "operation": "confirm_rebuild_migration",
                    "action_id": action.action_id,
                    "source_block_id": action.source_block_id,
                    "target_slot_id": action.target_slot_id,
                    "risk_level": action.risk_level,
                    "reason": action.reason,
                },
                text_preview=_safe_preview(preview),
                user_location_label=position_id,
                risk_level="blocking" if action.risk_level == "blocking" else ("high" if action.risk_level == "high" else "medium"),
                reason=action.reason,
            )
        )
    return items


def _migration_review_decision_map(
    queue: ReviewQueue,
    decisions: list[ReviewDecision],
) -> dict[str, ReviewDecision]:
    by_review_id = {decision.review_id: decision for decision in decisions}
    by_action_id: dict[str, ReviewDecision] = {}
    for item in queue.items:
        decision = by_review_id.get(item.review_id)
        if decision is not None and item.action_id:
            by_action_id[item.action_id] = decision
    return by_action_id


def _migration_plan_with_review_decisions(
    plan: MigrationPlan,
    queue: ReviewQueue,
    decisions: list[ReviewDecision],
) -> MigrationPlan:
    decision_by_action = _migration_review_decision_map(queue, decisions)
    actions: list[MigrationAction] = []
    decision_counts = {"accept": 0, "skip": 0, "block": 0, "pending": 0}
    for action in plan.actions:
        if action.review_status != "required":
            actions.append(action)
            continue
        decision = decision_by_action.get(action.action_id)
        if decision is None:
            decision_counts["pending"] += 1
            actions.append(
                replace(
                    action,
                    operation="skip",
                    review_status="skipped",
                    risk_level="high" if action.risk_level == "blocking" else action.risk_level,
                    reason=f"{action.reason}；未完成人工评审，已保守跳过",
                )
            )
            continue
        if decision.decision == "accept" or decision.decision == "apply_similar":
            decision_counts["accept"] += 1
            actions.append(
                replace(
                    action,
                    review_status="approved",
                    reason=(
                        f"{action.reason}；人工评审已接受"
                        + ("；用户选择应用到类似项" if decision.apply_to_similar or decision.decision == "apply_similar" else "")
                    ),
                )
            )
        elif decision.decision == "block":
            decision_counts["block"] += 1
            actions.append(
                replace(
                    action,
                    operation="skip",
                    review_status="blocked",
                    risk_level="blocking",
                    reason=f"{action.reason}；人工评审选择阻断，未执行迁移",
                )
            )
        else:
            decision_counts["skip"] += 1
            actions.append(
                replace(
                    action,
                    operation="skip",
                    review_status="skipped",
                    reason=f"{action.reason}；人工评审选择跳过",
                )
            )
    return MigrationPlan.create(
        task_id=plan.task_id,
        source_document_id=plan.source_document_id,
        template_document_id=plan.template_document_id,
        actions=actions,
        content_blocks_path=plan.content_blocks_path,
        template_slots_path=plan.template_slots_path,
        summary={**dict(plan.summary), "review_decision_counts": decision_counts},
    )


def _artifact_path(result: RebuildResult, artifact_type: str) -> str | None:
    for artifact in result.artifacts:
        if artifact.artifact_type == artifact_type:
            return artifact.path
    return None


def _phase111_artifact_path(artifacts: dict[str, Any], key: str) -> str | None:
    value = artifacts.get(key)
    if not value:
        return None
    path = Path(str(value))
    return str(path) if path.exists() else None


def _status_value(value: object) -> str:
    return str(getattr(value, "value", value))


def _compact_manifest_outputs(outputs: dict[str, object]) -> dict[str, str]:
    compact: dict[str, str] = {}
    for key, value in outputs.items():
        if value is None:
            continue
        text = str(value)
        if text:
            compact[key] = text
    return compact


def _write_delivery_manifest(
    *,
    task_id: str,
    mode: str,
    task_output_dir: str | Path,
    output_root_dir: str | Path,
    status: object,
    stage: object,
    message: str,
    summary: dict[str, Any],
    outputs: dict[str, object],
) -> tuple[Path, Path]:
    """Write task-local and output-root manifests for latest-output discovery."""

    task_dir = Path(task_output_dir)
    root_dir = Path(output_root_dir)
    task_dir.mkdir(parents=True, exist_ok=True)
    root_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = task_dir / "delivery_manifest.json"
    latest_path = root_dir / "latest-output.json"

    compact_outputs = _compact_manifest_outputs(outputs)
    compact_outputs.setdefault("delivery_manifest", str(manifest_path))
    compact_outputs.setdefault("latest_output_manifest", str(latest_path))
    latest_deliverable = summary.get("latest_deliverable") if isinstance(summary.get("latest_deliverable"), dict) else None
    manifest: dict[str, Any] = {
        "schema_version": DELIVERY_MANIFEST_SCHEMA_VERSION,
        "generated_at": utc_now_iso(),
        "task_id": task_id,
        "mode": mode,
        "status": _status_value(status),
        "stage": _status_value(stage),
        "message": message,
        "output_dir": str(task_dir),
        "output_root_dir": str(root_dir),
        "deliverable": bool(summary.get("deliverable", summary.get("acceptance_deliverable", False))),
        "delivery_status": summary.get("delivery_status"),
        "delivery_message": summary.get("delivery_message"),
        "outputs": compact_outputs,
        "latest_deliverable": latest_deliverable,
        "phase110": {
            "acceptance_status": summary.get("acceptance_status"),
            "acceptance_deliverable": summary.get("acceptance_deliverable"),
            "section_judgment_complete": summary.get("section_judgment_complete"),
            "section_node_count": summary.get("section_node_count"),
            "judged_section_node_count": summary.get("judged_section_node_count"),
            "missing_section_judgment_count": summary.get("missing_section_judgment_count"),
            "pdf_gate_status": summary.get("pdf_gate_status"),
            "parity_warning_count": summary.get("parity_warning_count"),
            "parity_blocking_count": summary.get("parity_blocking_count"),
        },
        "phase111": {
            "pipeline_status": summary.get("status"),
            "package_validation_status": summary.get("package_validation_status"),
            "render_status": summary.get("render_status"),
            "structural_qa_status": summary.get("structural_qa_status"),
            "visual_qa_status": summary.get("visual_qa_status"),
            "gemini_visual_qa_status": summary.get("gemini_visual_qa_status"),
            "official_gate_status": summary.get("official_gate_status"),
            "visual_qa_required_for_pass": summary.get("visual_qa_required_for_pass"),
            "content_lock_status": summary.get("content_lock_status"),
            "content_lock_source_status": summary.get("content_lock_source_status"),
            "content_lock_fallback_used": summary.get("content_lock_fallback_used"),
            "structure_index_status": summary.get("structure_index_status"),
            "structure_index_recorded": summary.get("structure_index_recorded"),
            "front_section_evidence_status": summary.get("front_section_evidence_status"),
            "front_section_evidence_recorded": summary.get("front_section_evidence_recorded"),
            "repair_plan_source": summary.get("repair_plan_source"),
            "gemini_repair_plan_enabled": summary.get("gemini_repair_plan_enabled"),
            "ai_mode": summary.get("ai_mode"),
            "cover_mapping_mode": summary.get("cover_mapping_mode"),
            "front_template_mode": summary.get("front_template_mode"),
            "front_slot_count": summary.get("front_slot_count"),
            "front_slot_roles": summary.get("front_slot_roles"),
            "front_slot_cover_detected": summary.get("front_slot_cover_detected"),
            "front_slot_toc_detected": summary.get("front_slot_toc_detected"),
            "toc_static_entry_count": summary.get("toc_static_entry_count"),
            "toc_static_pageref_count": summary.get("toc_static_pageref_count"),
            "toc_bookmark_target_count": summary.get("toc_bookmark_target_count"),
            "front_slot_boundary_pass": summary.get("front_slot_boundary_pass"),
            "front_slot_roles_rendered": summary.get("front_slot_roles_rendered"),
            "front_slot_missing_roles": summary.get("front_slot_missing_roles"),
            "front_matter_boundary_policy": summary.get("front_matter_boundary_policy"),
            "after_cn_abstract_boundary_policy": summary.get("after_cn_abstract_boundary_policy"),
            "after_en_abstract_boundary_policy": summary.get("after_en_abstract_boundary_policy"),
            "body_start_break_policy": summary.get("body_start_break_policy"),
            "between_chapters_boundary_policy": summary.get("between_chapters_boundary_policy"),
            "reference_start_break_policy": summary.get("reference_start_break_policy"),
            "repair_rounds_requested": summary.get("repair_rounds_requested"),
            "render_round_count": summary.get("render_round_count"),
        },
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    latest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest_path, latest_path


def _run_pdf_gate(
    *,
    task_id: str,
    formatted_docx: str | Path,
    output_dir: str | Path,
    result_json: str | Path,
    converter=convert_docx_to_pdf,
    prefer_word: bool = True,
) -> RebuildResult:
    try:
        preview = converter(formatted_docx, output_dir=output_dir, prefer_word=prefer_word)
    except TypeError as exc:
        if "prefer_word" not in str(exc):
            raise
        preview = converter(formatted_docx, output_dir=output_dir)
    artifacts = [RebuildArtifact("formatted_docx", str(formatted_docx))]
    if preview.pdf_path:
        artifacts.append(RebuildArtifact("formatted_pdf", preview.pdf_path))
    if preview.ok:
        status = "PASS"
        deliverable = True
        step_status = "applied"
        message = "PDF 导出成功，输出可进入视觉审核"
    else:
        status = "WARNING" if preview.skipped else "BLOCKING"
        deliverable = False
        step_status = "skipped" if preview.skipped else "failed"
        message = preview.message
    result = RebuildResult.create(
        task_id=task_id,
        status=status,
        deliverable=deliverable,
        artifacts=artifacts,
        steps=[
            RebuildStepResult(
                action_id="pdf-export-gate",
                source_block_id=None,
                target_slot_id=None,
                status=step_status,
                message=message,
                metadata={
                    "source_docx": preview.source_docx,
                    "pdf_path": preview.pdf_path,
                    "returncode": preview.returncode,
                    "error_type": preview.error_type,
                    "skipped": preview.skipped,
                    "provider": getattr(preview, "provider", None),
                    "attempts": getattr(preview, "attempts", None),
                },
            )
        ],
        summary={
            "gate": "RebuildPdfGate",
            "pdf_export_ok": preview.ok,
            "pdf_export_skipped": preview.skipped,
            "pdf_export_error_type": preview.error_type,
            "pdf_export_provider": getattr(preview, "provider", None),
            "pdf_export_attempts": getattr(preview, "attempts", None) or [],
            "ready_for_visual_qa": preview.ok and bool(preview.pdf_path),
        },
    )
    result.write_json(result_json)
    return result


def _rebuild_report_inputs(
    task_id: str,
    input_docx: str | Path,
    formatted_docx: str | Path,
    rebuild_result: RebuildResult,
) -> tuple[PatchSet, ApplyResult]:
    patch_results = [
        PatchApplyResult(
            action_id=step.action_id,
            position_id=step.output_position_id or step.source_block_id or step.action_id,
            status=step.status,
            message=step.message,
            applied_at=utc_now_iso() if step.status == "applied" else None,
        )
        for step in rebuild_result.steps
    ]
    apply_result = ApplyResult(
        schema_version=1,
        input_path=str(input_docx),
        output_path=str(formatted_docx),
        patch_results=patch_results,
        validation=None,
        summary={
            "total": len(patch_results),
            "applied": sum(1 for item in patch_results if item.status == "applied"),
            "failed": sum(1 for item in patch_results if item.status == "failed"),
            "skipped": sum(1 for item in patch_results if item.status == "skipped"),
            "mode": "template_first_rebuild",
        },
    )
    patch_set = PatchSet(
        schema_version=1,
        task_id=task_id,
        patches=[],
        records=[],
        summary={
            "plan_action_count": len(rebuild_result.steps),
            "patch_count": 0,
            "record_count": 0,
            "executable_patch_count": 0,
            "skipped_count": 0,
            "blocking_count": sum(1 for step in rebuild_result.steps if step.status == "failed"),
            "operation_counts": {},
            "record_operation_counts": {},
            "executable_operation_counts": {},
        },
        warnings=[step.message for step in rebuild_result.steps if step.status in {"skipped", "failed"}],
    )
    return patch_set, apply_result


def _with_template_first_summary(
    report: VerificationReport,
    *,
    content_blocks,
    template_slots,
    migration_plan: MigrationPlan,
    rebuild_result: RebuildResult,
) -> VerificationReport:
    summary = dict(report.summary)
    summary["mode"] = "template_first_rebuild"
    summary["template_first_rebuild"] = {
        "status": rebuild_result.status,
        "deliverable": rebuild_result.deliverable,
        "content_block_count": content_blocks.summary.get("block_count", len(content_blocks.blocks)),
        "template_slot_count": template_slots.summary.get("slot_count", len(template_slots.slots)),
        "migration_action_count": migration_plan.summary.get("action_count", len(migration_plan.actions)),
        "migration_review_required_count": migration_plan.summary.get("review_required_count", 0),
        "applied_count": rebuild_result.summary.get("applied_count", 0),
        "skipped_count": rebuild_result.summary.get("skipped_count", 0),
        "failed_count": rebuild_result.summary.get("failed_count", 0),
        "object_blocks_migrated": rebuild_result.summary.get("object_blocks_migrated", 0),
        "object_blocks_deferred": rebuild_result.summary.get("object_blocks_deferred", 0),
        "template_preserved": rebuild_result.summary.get("template_preserved", True),
    }
    summary["content_block_count"] = summary["template_first_rebuild"]["content_block_count"]
    summary["template_slot_count"] = summary["template_first_rebuild"]["template_slot_count"]
    summary["migration_action_count"] = summary["template_first_rebuild"]["migration_action_count"]
    summary["rebuild_applied_count"] = summary["template_first_rebuild"]["applied_count"]
    summary["rebuild_skipped_count"] = summary["template_first_rebuild"]["skipped_count"]
    summary["object_blocks_migrated"] = summary["template_first_rebuild"]["object_blocks_migrated"]
    summary["object_blocks_deferred"] = summary["template_first_rebuild"]["object_blocks_deferred"]
    summary["rebuild_status"] = rebuild_result.status
    if rebuild_result.status in {"WARNING", "PASS"} and report.status == "PASS":
        status = "WARNING" if rebuild_result.status == "WARNING" else "PASS"
    elif report.status == "BLOCKING" or rebuild_result.status in {"FAILED", "BLOCKING"}:
        status = "BLOCKING"
    else:
        status = report.status
    summary["status"] = status
    summary["warning_count"] = int(summary.get("warning_count", 0)) + (1 if rebuild_result.status == "WARNING" else 0)
    summary["blocking_count"] = int(summary.get("blocking_count", 0)) + (1 if rebuild_result.status in {"FAILED", "BLOCKING"} else 0)
    summary["deliverable"] = status in {"PASS", "WARNING"} and bool(rebuild_result.deliverable)
    summary["delivery_status"] = "deliverable" if summary["deliverable"] else "not_deliverable"
    if summary["deliverable"]:
        summary["delivery_message"] = "可交付：模板优先重建已生成 DOCX，仍需关注报告中的警告项" if status == "WARNING" else "可交付：模板优先重建未发现阻断问题"
    else:
        summary["delivery_message"] = "不可交付：模板优先重建存在阻断问题，请查看报告并重新修复"
    return VerificationReport(
        schema_version=report.schema_version,
        status=status,
        generated_at=utc_now_iso(),
        input_docx=report.input_docx,
        formatted_docx=report.formatted_docx,
        issues=list(report.issues),
        summary=summary,
    )



def _phase110_verification_report(
    *,
    input_docx: str | Path,
    formatted_docx: str | Path,
    pipeline_summary: dict[str, Any],
    parity_checks: list[dict[str, Any]],
    pdf_gate_checks: list[dict[str, Any]],
) -> VerificationReport:
    issues: list[VerificationIssue] = []
    for item in list(parity_checks or []) + list(pdf_gate_checks or []):
        status = str(item.get("status") or "")
        if status not in {"WARNING", "BLOCKING"}:
            continue
        issues.append(
            VerificationIssue(
                severity=status,
                code=str(item.get("check_id") or "PHASE110_CHECK"),
                message=str(item.get("message") or item),
            )
        )
    status = str(pipeline_summary.get("status") or ("BLOCKING" if any(issue.severity == "BLOCKING" for issue in issues) else "PASS"))
    summary = dict(pipeline_summary)
    summary["status"] = status
    summary["mode"] = PHASE110_PIPELINE_MODE
    summary.setdefault("deliverable", status in {"PASS", "WARNING"})
    summary.setdefault("delivery_status", "deliverable" if summary["deliverable"] else "not_deliverable")
    summary.setdefault(
        "delivery_message",
        "可交付：Phase110 模板骨架重建未发现阻断问题" if summary["deliverable"] else "不可交付：Phase110 模板骨架重建存在阻断问题",
    )
    summary.setdefault("applied_count", 0)
    summary.setdefault("skipped_count", 0)
    summary["blocking_count"] = int(summary.get("blocking_count") or sum(1 for issue in issues if issue.severity == "BLOCKING"))
    summary["warning_count"] = int(summary.get("warning_count") or sum(1 for issue in issues if issue.severity == "WARNING"))
    summary["phase110_parity_checks"] = parity_checks
    summary["phase110_pdf_gate_checks"] = pdf_gate_checks
    return VerificationReport(
        schema_version=1,
        status=status,
        generated_at=utc_now_iso(),
        input_docx=str(input_docx),
        formatted_docx=str(formatted_docx),
        issues=issues,
        summary=summary,
    )


class TaskService:
    """Application service that coordinates task state and persistence.

    Later phases will call Template Profiler, Thesis Analyzer, Position Indexer,
    Agent planner, Human Review Gate, Patch Builder, Applier, and Verifier here.
    """

    def __init__(self, db: Database | None = None, repos: Repositories | None = None) -> None:
        self.db = db or initialize_database()
        self.repos = repos or build_repositories(self.db)

    def _task_output_dir(self, task_id: str) -> Path:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        output = Path(record.output_dir or ".") / task_id
        output.mkdir(parents=True, exist_ok=True)
        return output

    def _latest_report(self, task_id: str) -> VerificationReport | None:
        snapshot = self.repos.snapshots.get(task_id)
        reports = snapshot.get("reports") if isinstance(snapshot, dict) else None
        if isinstance(reports, list):
            for report_row in reports:
                if not isinstance(report_row, dict):
                    continue
                path = report_row.get("report_json_path")
                if path and Path(str(path)).exists():
                    return VerificationReport.read_json(str(path))
        fallback = self._task_output_dir(task_id) / "report.json"
        if fallback.exists():
            return VerificationReport.read_json(fallback)
        return None

    def _latest_position_index(self, task_id: str) -> DocumentPositionIndex:
        output = self._task_output_dir(task_id) / "document_position_index.json"
        if not output.exists():
            record = self.repos.tasks.get(task_id)
            if record is None:
                raise KeyError(f"Task not found: {task_id}")
            if not record.thesis_path:
                raise ValueError("Task has no thesis_path")
            structure = ThesisAnalyzer().analyze(record.thesis_path, self._task_output_dir(task_id) / "thesis_structure.json")
            return self.build_position_index(task_id, structure, output_path=output)
        return DocumentPositionIndex.read_json(output)

    def _latest_edit_input_docx(self, task_id: str) -> Path:
        state = self.get_task_state(task_id)
        if state is not None and state.outputs.get("formatted_docx"):
            path = Path(str(state.outputs["formatted_docx"]))
            if path.is_file():
                return path
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.thesis_path:
            raise ValueError("Task has no thesis_path")
        return Path(record.thesis_path)

    def _request_for_task(self, task_id: str) -> CreateTaskRequest:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.template_path or not record.thesis_path or not record.output_dir:
            raise ValueError("Task is missing required workflow paths")
        return CreateTaskRequest(
            template_path=Path(record.template_path),
            thesis_path=Path(record.thesis_path),
            output_dir=Path(record.output_dir),
        )

    def create_task(self, request: CreateTaskRequest) -> TaskState:
        self._validate_create_request(request)
        record = self.repos.tasks.create(
            template_path=str(request.template_path),
            thesis_path=str(request.thesis_path),
            output_dir=str(request.output_dir),
        )
        self.repos.documents.add(
            task_id=record.task_id,
            kind="template",
            file_path=request.template_path,
        )
        self.repos.documents.add(
            task_id=record.task_id,
            kind="thesis",
            file_path=request.thesis_path,
        )
        return TaskState(
            task_id=record.task_id,
            status=TaskStatus(record.status),
            stage=TaskStage(record.stage),
            progress=record.progress,
            message="任务已创建",
            outputs={
                "formatted_docx": None,
                "report_html": None,
                "review_docx": None,
            },
        )

    def update_status(
        self,
        task_id: str,
        *,
        status: TaskStatus,
        stage: TaskStage | None = None,
        progress: int | None = None,
        error_message: str | None = None,
    ) -> None:
        self.repos.tasks.update_status(
            task_id,
            status=status.value,
            stage=stage.value if stage else None,
            progress=progress,
            error_message=error_message,
        )

    def _emit_progress(
        self,
        options: WorkflowOptions | None,
        *,
        message: str,
        progress: int,
        stage: TaskStage | str | None = None,
        level: str = "info",
        detail: str | None = None,
        artifact_path: str | Path | None = None,
    ) -> None:
        callback = options.progress_callback if options is not None else None
        if callback is None:
            return
        stage_value = stage.value if isinstance(stage, TaskStage) else stage
        callback(
            WorkflowProgressEvent(
                message=message,
                progress=max(0, min(100, int(progress))),
                stage=stage_value,
                level=level,
                detail=detail,
                artifact_path=str(artifact_path) if artifact_path is not None else None,
                timestamp=utc_now_iso(),
            )
        )

    def _pipeline_progress_callback(self, options: WorkflowOptions) -> Any:
        if options.progress_callback is None:
            return None

        def callback(event: dict[str, Any]) -> None:
            if options.cancel_check and options.cancel_check():
                raise WorkflowCancelled("用户取消任务")
            self._emit_progress(
                options,
                message=str(event.get("message") or "Phase111 处理中"),
                progress=int(event.get("progress") or 0),
                stage=str(event.get("stage") or TaskStage.PLANNING.value),
                level=str(event.get("level") or "info"),
                detail=str(event.get("detail")) if event.get("detail") is not None else None,
                artifact_path=event.get("artifact_path"),
            )

        return callback

    def profile_template(self, task_id: str, output_path: str | Path | None = None) -> TemplateProfile:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.template_path:
            raise ValueError("Task has no template_path")
        output = Path(output_path) if output_path else Path(record.output_dir or ".") / task_id / "format_profile.json"
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.PROFILING_TEMPLATE,
            progress=20,
        )
        template_hash = sha256_file(record.template_path)
        if template_hash:
            cached = self.repos.template_profiles.get_latest_by_hash(template_hash)
            if cached and Path(str(cached["profile_json_path"])).is_file():
                profile = TemplateProfile.read_json(cached["profile_json_path"])
                profile.write_json(output)
                profile_id = self.repos.template_profiles.add(
                    task_id=task_id,
                    profile_json_path=output,
                    template_hash=profile.template_hash,
                    summary={**profile.summary, "reused_from_profile_id": cached["profile_id"]},
                )
                self.repos.templates.touch_by_hash(
                    file_hash=template_hash,
                    file_path=record.template_path,
                    profile_id=profile_id,
                )
                self.update_status(
                    task_id,
                    status=TaskStatus.RUNNING,
                    stage=TaskStage.PROFILING_TEMPLATE,
                    progress=30,
                )
                return profile
        profile = TemplateProfiler().extract(record.template_path, output)
        profile_id = self.repos.template_profiles.add(
            task_id=task_id,
            profile_json_path=output,
            template_hash=profile.template_hash,
            summary=profile.summary,
        )
        self.repos.templates.upsert(
            template_name=Path(record.template_path).stem,
            file_path=record.template_path,
            file_hash=profile.template_hash,
            profile_id=profile_id,
        )
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.PROFILING_TEMPLATE,
            progress=30,
        )
        return profile

    def analyze_thesis(self, task_id: str, output_path: str | Path | None = None) -> ThesisStructure:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.thesis_path:
            raise ValueError("Task has no thesis_path")
        output = Path(output_path) if output_path else Path(record.output_dir or ".") / task_id / "thesis_structure.json"
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.ANALYZING_THESIS,
            progress=40,
        )
        structure = ThesisAnalyzer().analyze(record.thesis_path, output)
        self.repos.thesis_structures.add(
            task_id=task_id,
            structure_json_path=output,
            summary=structure.summary,
        )
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.ANALYZING_THESIS,
            progress=50,
        )
        return structure

    def build_position_index(
        self,
        task_id: str,
        structure: ThesisStructure | None = None,
        output_path: str | Path | None = None,
    ) -> DocumentPositionIndex:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if structure is None:
            structure = self.analyze_thesis(task_id)
        output = Path(output_path) if output_path else Path(record.output_dir or ".") / task_id / "document_position_index.json"
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.INDEXING_POSITIONS,
            progress=55,
        )
        index = PositionIndexer().build(structure, document_id=task_id, out_json=output)
        self.repos.positions.replace_for_task(task_id=task_id, positions=index.positions)
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.INDEXING_POSITIONS,
            progress=60,
        )
        return index


    def plan_format(
        self,
        task_id: str,
        profile: TemplateProfile | None = None,
        structure: ThesisStructure | None = None,
        position_index: DocumentPositionIndex | None = None,
        output_path: str | Path | None = None,
        *,
        use_llm: bool = False,
    ) -> FormatPlan:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if profile is None:
            profile = self.profile_template(task_id)
        if structure is None:
            structure = self.analyze_thesis(task_id)
        if position_index is None:
            position_index = self.build_position_index(task_id, structure)
        output = Path(output_path) if output_path else Path(record.output_dir or ".") / task_id / "format_plan.json"
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.PLANNING,
            progress=65,
        )
        client = ChatModelClient()
        agent = FormatPlanningAgent(llm_client=client)
        thread_id = task_id
        run_id = self.repos.agent_runs.add(
            task_id=task_id,
            thread_id=thread_id,
            node_name="format_planning_agent",
            status="running",
            input_summary=f"positions={len(position_index.positions)}, roles={structure.summary.get('role_counts', {})}",
        )
        try:
            plan = agent.run(
                task_id=task_id,
                profile=profile,
                structure=structure,
                position_index=position_index,
                output_path=output,
                use_llm=use_llm,
            )
        except Exception as exc:
            message = redact_error_message(str(exc), client.config)
            self.repos.agent_runs.add(
                task_id=task_id,
                thread_id=thread_id,
                node_name="format_planning_agent",
                status="failed",
                input_summary=f"previous_run={run_id}",
                error_message=message,
            )
            self.update_status(
                task_id,
                status=TaskStatus.FAILED,
                stage=TaskStage.PLANNING,
                progress=65,
                error_message="格式计划生成失败",
            )
            raise
        self.repos.patches.replace_for_task(task_id=task_id, actions=plan.actions)
        self.repos.agent_runs.add(
            task_id=task_id,
            thread_id=thread_id,
            node_name="format_planning_agent",
            status="completed",
            input_summary=f"previous_run={run_id}",
            output_summary=(
                f"actions={plan.summary.get('action_count', len(plan.actions))}, "
                f"manual_review={plan.summary.get('manual_review_count', 0)}"
            ),
        )
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.PLANNING,
            progress=70,
        )
        return plan


    def prepare_human_review(
        self,
        task_id: str,
        plan: FormatPlan,
        position_index: DocumentPositionIndex,
    ) -> ReviewQueue:
        text_previews = {position.position_id: position.text_preview for position in position_index.positions}
        queue = HumanReviewGate().build_queue(task_id=task_id, plan=plan, text_previews=text_previews)
        self.repos.review_items.replace_for_task(task_id=task_id, items=queue.items)
        if queue.items:
            self.update_status(
                task_id,
                status=TaskStatus.WAITING_REVIEW,
                stage=TaskStage.HUMAN_REVIEW,
                progress=72,
            )
        return queue

    def get_review_queue_state(self, task_id: str, queue: ReviewQueue) -> ReviewQueueState:
        persisted_rows = self.repos.review_items.list_for_task(task_id)
        decided_by_review_id = {
            _strip_task_review_prefix(str(row.get("review_id") or ""), task_id): row.get("user_decision")
            for row in persisted_rows
            if row.get("user_decision")
        }
        cards = [
            ReviewCard(**card)
            for card in queue_to_user_cards(queue)
            if not decided_by_review_id.get(str(card.get("review_id") or ""))
        ]
        cards.extend(self._visual_review_cards_for_task(task_id, offset=len(cards)))
        cards.extend(self._position_edit_cards_for_task(task_id, offset=len(cards)))
        summary = self.repos.review_items.summary(task_id)
        return ReviewQueueState(
            task_id=task_id,
            total=summary.get("total", queue.summary.get("total", 0)),
            pending=summary.get("pending", queue.summary.get("pending", 0)),
            accepted=summary.get("accept", 0),
            changed=summary.get("change", 0),
            skipped=summary.get("skip", 0),
            blocked=summary.get("block", 0),
            cards=cards,
        )

    def load_review_queue(self, task_id: str) -> ReviewQueue:
        """Rebuild the GUI-safe format-plan review queue from persisted artifacts."""

        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.output_dir:
            raise ValueError("Task has no output_dir")
        task_output_dir = Path(record.output_dir) / task_id
        plan_path = task_output_dir / "format_plan.json"
        index_path = task_output_dir / "document_position_index.json"
        if plan_path.exists() and index_path.exists():
            plan = FormatPlan.from_dict(json.loads(plan_path.read_text(encoding="utf-8")))
            position_index = DocumentPositionIndex.read_json(index_path)
            text_previews = {position.position_id: position.text_preview for position in position_index.positions}
            return HumanReviewGate().build_queue(task_id=task_id, plan=plan, text_previews=text_previews)
        migration_path = task_output_dir / "migration_plan.json"
        content_blocks_path = task_output_dir / "content_blocks.json"
        if migration_path.exists() and content_blocks_path.exists():
            migration_plan = MigrationPlan.read_json(migration_path)
            content_blocks = ContentBlockSet.read_json(content_blocks_path)
            items = _review_items_for_migration_plan(task_id, migration_plan, content_blocks)
            return ReviewQueue(
                schema_version=1,
                task_id=task_id,
                items=items,
                summary={"total": len(items), "pending": len(items)},
            )
        return ReviewQueue(schema_version=1, task_id=task_id, items=[], summary={"total": 0, "pending": 0})

    def get_review_queue_state_for_task(self, task_id: str) -> ReviewQueueState:
        queue = self.load_review_queue(task_id)
        return self.get_review_queue_state(task_id, queue)

    def _visual_review_cards_for_task(self, task_id: str, *, offset: int = 0) -> list[ReviewCard]:
        rows = self.repos.review_items.list_visual_review_items(task_id)
        pending_rows = [row for row in rows if not row.get("user_decision")]
        total = offset + len(pending_rows)
        cards: list[ReviewCard] = []
        for index, row in enumerate(pending_rows, start=1):
            action = row.get("suggested_action_json") if isinstance(row.get("suggested_action_json"), dict) else {}
            review_id = _strip_task_review_prefix(str(row.get("review_id") or ""), task_id)
            page = action.get("page") if isinstance(action, dict) else None
            region = action.get("region") if isinstance(action, dict) else None
            suggestion = action.get("suggestion") if isinstance(action, dict) else None
            description = action.get("description") if isinstance(action, dict) else None
            location_label = _visual_review_position_label(row, action)
            preview_text = f"{location_label}：{description or row.get('issue') or '视觉审核发现需要确认的问题'}"
            cards.append(
                ReviewCard(
                    review_id=review_id,
                    index=offset + index,
                    total=total,
                    position=location_label,
                    text_preview=_safe_preview(preview_text),
                    suggested_action=f"人工确认视觉问题：{suggestion or '请检查 PDF 页面'}",
                    reason=str(description or row.get("issue") or "视觉审核发现需要确认的问题"),
                    risk_level=_visual_review_risk_level(action),
                    choices=["accept", "skip"],
                )
            )
        return cards

    def _position_edit_cards_for_task(self, task_id: str, *, offset: int = 0) -> list[ReviewCard]:
        rows = [
            row
            for row in self.repos.review_items.list_for_task(task_id)
            if isinstance(row.get("suggested_action_json"), dict)
            and row["suggested_action_json"].get("source") == "position_edit"
            and not row.get("user_decision")
        ]
        total = offset + len(rows)
        cards: list[ReviewCard] = []
        for index, row in enumerate(rows, start=1):
            action = row.get("suggested_action_json") if isinstance(row.get("suggested_action_json"), dict) else {}
            review_id = _strip_task_review_prefix(str(row.get("review_id") or ""), task_id)
            cards.append(
                ReviewCard(
                    review_id=review_id,
                    index=offset + index,
                    total=total,
                    position=str(row.get("position_id") or "特定位置"),
                    text_preview=_safe_preview(row.get("issue")),
                    suggested_action=str(action.get("expected_effect") or "确认局部修改计划"),
                    reason=str(row.get("issue") or "特定位置修改需要人工确认"),
                    risk_level=str(action.get("risk_level") or "medium"),
                    choices=["accept", "skip", "block"],
                )
            )
        return cards

    def approve_format_plan(
        self,
        task_id: str,
        plan: FormatPlan,
        queue: ReviewQueue,
        decisions: list[ReviewDecision],
        output_path: str | Path | None = None,
    ) -> FormatPlan:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        gate = HumanReviewGate()
        decisions = gate.expand_similar_decisions(plan=plan, queue=queue, decisions=decisions)
        self.repos.review_items.update_decisions(task_id=task_id, decisions=decisions)
        output = Path(output_path) if output_path else Path(record.output_dir or ".") / task_id / "approved_format_plan.json"
        approved = gate.apply_decisions(
            plan=plan,
            queue=queue,
            decisions=decisions,
            output_path=output,
        )
        self.repos.patches.replace_for_task(task_id=task_id, actions=approved.actions)
        next_status = TaskStatus.RUNNING if approved.summary.get("review_summary", {}).get("pending", 0) == 0 else TaskStatus.WAITING_REVIEW
        self.update_status(
            task_id,
            status=next_status,
            stage=TaskStage.HUMAN_REVIEW,
            progress=78,
        )
        return approved

    def extract_rebuild_content_blocks(
        self,
        task_id: str,
        structure: ThesisStructure | None = None,
        output_path: str | Path | None = None,
    ):
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.thesis_path:
            raise ValueError("Task has no thesis_path")
        task_output_dir = Path(record.output_dir or ".") / task_id
        output = Path(output_path) if output_path else task_output_dir / "content_blocks.json"
        if structure is None:
            structure = self.analyze_thesis(task_id, task_output_dir / "thesis_structure.json")
        source_document_id = self.repos.documents.add(task_id=task_id, kind="source_thesis", file_path=record.thesis_path)
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.PLANNING,
            progress=63,
        )
        block_set = ThesisContentExtractor().from_structure(
            structure,
            source_document_id=source_document_id,
            out_json=output,
        )
        self.repos.rebuild_artifacts.replace_content_blocks(
            task_id=task_id,
            source_document_id=block_set.source_document_id,
            artifact_json_path=output,
            block_set=block_set,
        )
        return block_set

    def detect_rebuild_template_slots(
        self,
        task_id: str,
        profile: TemplateProfile | None = None,
        output_path: str | Path | None = None,
    ):
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.template_path:
            raise ValueError("Task has no template_path")
        task_output_dir = Path(record.output_dir or ".") / task_id
        output = Path(output_path) if output_path else task_output_dir / "template_slots.json"
        if profile is None:
            profile = self.profile_template(task_id, task_output_dir / "format_profile.json")
        template_document_id = self.repos.documents.add(task_id=task_id, kind="template", file_path=record.template_path)
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.PLANNING,
            progress=64,
        )
        slot_set = TemplateSlotDetector().from_profile(
            profile,
            template_document_id=template_document_id,
            out_json=output,
        )
        self.repos.rebuild_artifacts.replace_template_slots(
            task_id=task_id,
            template_document_id=slot_set.template_document_id,
            artifact_json_path=output,
            slot_set=slot_set,
        )
        return slot_set

    def plan_rebuild_migration(
        self,
        task_id: str,
        *,
        content_blocks,
        template_slots,
        output_path: str | Path | None = None,
        content_blocks_path: str | Path | None = None,
        template_slots_path: str | Path | None = None,
    ) -> MigrationPlan:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        task_output_dir = Path(record.output_dir or ".") / task_id
        output = Path(output_path) if output_path else task_output_dir / "migration_plan.json"
        blocks_path = Path(content_blocks_path) if content_blocks_path else task_output_dir / "content_blocks.json"
        slots_path = Path(template_slots_path) if template_slots_path else task_output_dir / "template_slots.json"
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.PLANNING,
            progress=68,
        )
        plan = MigrationPlanner().plan(
            task_id=task_id,
            content_blocks=content_blocks,
            template_slots=template_slots,
            content_blocks_path=blocks_path,
            template_slots_path=slots_path,
            out_json=output,
        )
        self.repos.rebuild_artifacts.add_migration_plan(
            task_id=task_id,
            plan_json_path=output,
            plan=plan,
        )
        review_items = _review_items_for_migration_plan(task_id, plan, content_blocks)
        if review_items:
            self.repos.review_items.replace_for_task(task_id=task_id, items=review_items)
        return plan

    def approve_rebuild_migration_plan(
        self,
        task_id: str,
        plan: MigrationPlan,
        queue: ReviewQueue,
        decisions: list[ReviewDecision],
        output_path: str | Path | None = None,
    ) -> MigrationPlan:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        self.repos.review_items.update_decisions(task_id=task_id, decisions=decisions)
        approved = _migration_plan_with_review_decisions(plan, queue, decisions)
        output = Path(output_path) if output_path else Path(record.output_dir or ".") / task_id / "approved_migration_plan.json"
        approved.write_json(output)
        self.repos.rebuild_artifacts.add_migration_plan(
            task_id=task_id,
            plan_json_path=output,
            plan=approved,
            status="approved",
        )
        self.update_status(task_id, status=TaskStatus.RUNNING, stage=TaskStage.HUMAN_REVIEW, progress=78)
        return approved

    def build_patches(
        self,
        task_id: str,
        approved_plan: FormatPlan,
        position_index: DocumentPositionIndex,
        output_path: str | Path | None = None,
    ) -> PatchSet:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        output = Path(output_path) if output_path else Path(record.output_dir or ".") / task_id / "patch_set.json"
        patch_set = PatchBuilder().build(plan=approved_plan, position_index=position_index, out_json=output)
        self.repos.patches.replace_with_status(task_id=task_id, records=patch_set.records, default_apply_status="pending")
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.APPLYING,
            progress=82,
        )
        return patch_set


    def apply_format_patches(
        self,
        task_id: str,
        patch_set: PatchSet,
        position_index: DocumentPositionIndex,
        output_docx: str | Path | None = None,
        result_json: str | Path | None = None,
        *,
        validate_output: bool = False,
    ) -> ApplyResult:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.thesis_path:
            raise ValueError("Task has no thesis_path")
        task_output_dir = Path(record.output_dir or ".") / task_id
        output = Path(output_docx) if output_docx else task_output_dir / "formatted.docx"
        result_output = Path(result_json) if result_json else task_output_dir / "apply_result.json"
        self.update_status(
            task_id,
            status=TaskStatus.APPLYING,
            stage=TaskStage.APPLYING,
            progress=85,
        )
        result = FormatApplier().apply(
            input_docx=record.thesis_path,
            output_docx=output,
            patch_set=patch_set,
            position_index=position_index,
            result_json=result_output,
            validate_output=validate_output,
        )
        for patch_result in result.patch_results:
            self.repos.patches.update_apply_status(
                task_id=task_id,
                action_id=patch_result.action_id,
                apply_status=patch_result.status,
                error_message=None if patch_result.status == "applied" else patch_result.message,
                applied_at=patch_result.applied_at,
            )
        final_status = TaskStatus.RUNNING if result.summary.get("failed", 0) == 0 else TaskStatus.FAILED
        self.update_status(
            task_id,
            status=final_status,
            stage=TaskStage.APPLYING,
            progress=90,
            error_message=None if final_status == TaskStatus.RUNNING else "部分格式补丁应用失败",
        )
        return result


    def verify_and_report(
        self,
        task_id: str,
        template_profile: TemplateProfile,
        patch_set: PatchSet,
        apply_result: ApplyResult,
        position_index: DocumentPositionIndex | None = None,
        report_json: str | Path | None = None,
        report_html: str | Path | None = None,
        *,
        run_ooxml_validation: bool = True,
    ) -> VerificationReport:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.thesis_path:
            raise ValueError("Task has no thesis_path")
        task_output_dir = Path(record.output_dir or ".") / task_id
        json_path = Path(report_json) if report_json else task_output_dir / "report.json"
        html_path = Path(report_html) if report_html else task_output_dir / "report.html"
        self.update_status(
            task_id,
            status=TaskStatus.RUNNING,
            stage=TaskStage.VERIFYING,
            progress=93,
        )
        report = FormatVerifier().verify(
            input_docx=record.thesis_path,
            formatted_docx=apply_result.output_path,
            template_profile=template_profile,
            patch_set=patch_set,
            apply_result=apply_result,
            report_json=json_path,
            report_html=html_path,
            run_ooxml_validation=run_ooxml_validation,
            position_index=position_index,
        )
        report.write_comparison_markdown(task_output_dir / "comparison.md")
        self.repos.json.add_report(
            task_id=task_id,
            report_json_path=str(json_path),
            report_html_path=str(html_path),
            summary=report.summary,
        )
        final_status = TaskStatus.COMPLETED if report.status in {"PASS", "WARNING"} else TaskStatus.FAILED
        final_stage = TaskStage.COMPLETED if final_status == TaskStatus.COMPLETED else TaskStage.FAILED
        self.update_status(
            task_id,
            status=final_status,
            stage=final_stage,
            progress=100,
            error_message=None if final_status == TaskStatus.COMPLETED else "格式校验发现阻断问题",
        )
        return report


    def run_visual_review(
        self,
        task_id: str,
        *,
        pdf_path: str | Path,
        report: VerificationReport | None = None,
        report_json: str | Path | None = None,
        report_html: str | Path | None = None,
        client: ZaGeminiVisualQaClient | None = None,
    ) -> PdfVisualReviewResult:
        task_output_dir = self._task_output_dir(task_id)
        visual_json = task_output_dir / "pdf_visual_review.json"
        if visual_json.exists():
            visual_json.unlink()
        result = (client or ZaGeminiVisualQaClient()).review_pdf(
            pdf_path,
            task_id=task_id,
            out_json=visual_json,
        )
        self.record_visual_review_result(
            task_id,
            result=result,
            report=report,
            report_json=report_json,
            report_html=report_html,
        )
        return result

    def record_visual_review_result(
        self,
        task_id: str,
        *,
        result: PdfVisualReviewResult,
        report: VerificationReport | None = None,
        report_json: str | Path | None = None,
        report_html: str | Path | None = None,
    ) -> VerificationReport | None:
        task_output_dir = self._task_output_dir(task_id)
        visual_json = task_output_dir / "pdf_visual_review.json"
        result.write_json(visual_json)
        self.repos.rebuild_artifacts.add_visual_review_run(
            task_id=task_id,
            visual_review_json_path=visual_json,
            result=result,
        )
        review_items = visual_review_items_for_human_review(result)
        self.repos.review_items.replace_visual_review_items(task_id=task_id, items=review_items)
        if report is None:
            report = self._latest_report(task_id)
        if report is None:
            return None
        merged = merge_visual_review_into_report(report, result)
        json_path = Path(report_json) if report_json else task_output_dir / "report.json"
        html_path = Path(report_html) if report_html else task_output_dir / "report.html"
        merged.write_json(json_path)
        merged.write_html(html_path)
        self.repos.json.add_report(
            task_id=task_id,
            report_json_path=str(json_path),
            report_html_path=str(html_path),
            summary=merged.summary,
        )
        merged.write_comparison_markdown(task_output_dir / "comparison.md")
        final_status = TaskStatus.COMPLETED if merged.status in {"PASS", "WARNING"} else TaskStatus.FAILED
        self.update_status(
            task_id,
            status=final_status,
            stage=TaskStage.COMPLETED if final_status == TaskStatus.COMPLETED else TaskStage.FAILED,
            progress=100,
            error_message=None if final_status == TaskStatus.COMPLETED else merged.summary.get("delivery_message"),
        )
        return merged

    def run_visual_review_for_docx(
        self,
        task_id: str,
        *,
        docx_path: str | Path,
        report: VerificationReport,
        client: ZaGeminiVisualQaClient | None = None,
    ) -> PdfVisualReviewResult:
        task_output_dir = self._task_output_dir(task_id)
        preview = convert_docx_to_pdf(docx_path, output_dir=task_output_dir / "preview")
        if preview.ok and preview.pdf_path:
            self.repos.documents.add(task_id=task_id, kind="visual_qa_pdf", file_path=preview.pdf_path)
            return self.run_visual_review(task_id, pdf_path=preview.pdf_path, report=report, client=client)
        result = PdfVisualReviewResult.unavailable(
            task_id=task_id,
            pdf_path=preview.pdf_path,
            reason=preview.message,
            error_type=preview.error_type or "PDF_EXPORT_UNAVAILABLE",
        )
        result.write_json(task_output_dir / "pdf_visual_review.json")
        self.record_visual_review_result(task_id, result=result, report=report)
        return result


    def run_workflow(
        self,
        request: CreateTaskRequest,
        options: WorkflowOptions | None = None,
    ) -> WorkflowResult:
        """Run the full MVP workflow from selected files to report outputs.

        GUI code can call this from a worker thread. The method uses deterministic
        fallbacks by default and auto-accepts review items only when
        `require_review` is false.
        """

        opts = options or WorkflowOptions()
        if opts.phase111_rebuild and opts.auto_fix and not opts.check_only:
            return self.run_phase111_workflow(request, opts)
        if opts.phase110_rebuild and opts.auto_fix and not opts.check_only:
            return self.run_phase110_workflow(request, opts)
        if opts.template_first_rebuild and opts.auto_fix and not opts.check_only:
            return self.run_template_first_workflow(request, opts)
        state = self.create_task(request)
        try:
            self._check_cancelled(state.task_id, opts, progress=0)
            profile = self.profile_template(state.task_id)
            self._check_cancelled(state.task_id, opts, progress=30)
            structure = self.analyze_thesis(state.task_id)
            self._check_cancelled(state.task_id, opts, progress=50)
            position_index = self.build_position_index(state.task_id, structure)
            self._check_cancelled(state.task_id, opts, progress=60)
            plan = self.plan_format(
                state.task_id,
                profile=profile,
                structure=structure,
                position_index=position_index,
                use_llm=opts.use_llm,
            )
            self._check_cancelled(state.task_id, opts, progress=70)
            queue = self.prepare_human_review(state.task_id, plan, position_index)
            self._check_cancelled(state.task_id, opts, progress=72)
            if queue.items and opts.require_review:
                return WorkflowResult(
                    task_id=state.task_id,
                    status=TaskStatus.WAITING_REVIEW,
                    stage=TaskStage.HUMAN_REVIEW,
                    formatted_docx=None,
                    review_docx=None,
                    report_json=None,
                    report_html=None,
                    message=f"发现 {len(queue.items)} 个需要人工确认的格式判断",
                    summary={"review_required": len(queue.items)},
                )
            decisions = [ReviewDecision(review_id=item.review_id, decision="accept") for item in queue.items]
            approved_plan = self.approve_format_plan(state.task_id, plan, queue, decisions)
            self._check_cancelled(state.task_id, opts, progress=78)
            return self._finish_approved_workflow(
                task_id=state.task_id,
                request=request,
                profile=profile,
                approved_plan=approved_plan,
                position_index=position_index,
                options=opts,
            )
        except WorkflowCancelled:
            return self._cancelled_result(state.task_id)
        except Exception as exc:
            message = self._workflow_error_message(exc)
            self.update_status(
                state.task_id,
                status=TaskStatus.FAILED,
                stage=TaskStage.FAILED,
                progress=100,
                error_message=message,
            )
            return WorkflowResult(
                task_id=state.task_id,
                status=TaskStatus.FAILED,
                stage=TaskStage.FAILED,
                formatted_docx=None,
                review_docx=None,
                report_json=None,
                report_html=None,
                message=message,
                summary={
                    "error_type": self._workflow_error_type(exc),
                    "original_file_preserved": True,
                },
            )

    def run_phase111_workflow(
        self,
        request: CreateTaskRequest,
        options: WorkflowOptions | None = None,
    ) -> WorkflowResult:
        """Run the Phase111 AI-first Markdown rebuild workflow through app state."""

        opts = options or WorkflowOptions(phase111_rebuild=True)
        state = self.create_task(request)
        try:
            self._emit_progress(
                opts,
                message="任务已创建，准备进入 Phase111 AI-first 重建",
                progress=3,
                stage=TaskStage.CREATED,
            )
            self._check_cancelled(state.task_id, opts, progress=0)
            task_output_dir = Path(request.output_dir) / state.task_id
            self.update_status(
                state.task_id,
                status=TaskStatus.RUNNING,
                stage=TaskStage.PROFILING_TEMPLATE,
                progress=10,
            )
            self._emit_progress(
                opts,
                message="正在准备 Phase111 工作区和模板/论文输入",
                progress=10,
                stage=TaskStage.PROFILING_TEMPLATE,
            )
            pipeline = run_phase111_pipeline(
                template_docx=request.template_path,
                source_docx=request.thesis_path,
                output_dir=request.output_dir,
                task_id=state.task_id,
                refresh_fields=opts.refresh_fields,
                export_pdf=opts.phase111_export_pdf,
                prefer_word_pdf=opts.phase111_prefer_word_pdf,
                visual_qa=opts.visual_qa,
                ai_mode=opts.phase111_ai_mode,
                collect_vision_evidence=opts.phase111_collect_vision_evidence,
                render_extraction_pages=opts.phase111_render_extraction_pages,
                cover_strategy="reference_cover_ai_mapped",
                cover_mapping_mode=opts.phase111_cover_mapping_mode,
                max_repair_rounds=opts.phase111_max_repair_rounds,
                gemini_visual_qa=opts.phase111_gemini_visual_qa,
                progress_callback=self._pipeline_progress_callback(opts),
            )
            self._check_cancelled(state.task_id, opts, progress=88)
            self.update_status(
                state.task_id,
                status=TaskStatus.RUNNING,
                stage=TaskStage.REPORTING,
                progress=92,
            )
            self._emit_progress(
                opts,
                message="Phase111 流水线完成，正在登记交付产物和报告",
                progress=92,
                stage=TaskStage.REPORTING,
                artifact_path=task_output_dir,
            )

            artifacts = dict(pipeline.artifacts)
            formatted_docx = _phase111_artifact_path(artifacts, "formatted_docx")
            formatted_pdf = _phase111_artifact_path(artifacts, "formatted_pdf")
            report_json = task_output_dir / "phase111_pipeline_summary.json"
            latest_output = Path(request.output_dir) / "latest-output.json"
            structural_qa = _phase111_artifact_path(artifacts, "structural_qa")
            visual_qa_path = _phase111_artifact_path(artifacts, "visual_qa")

            if formatted_docx:
                self.repos.documents.add(task_id=state.task_id, kind="formatted", file_path=formatted_docx)
            if formatted_pdf:
                self.repos.documents.add(task_id=state.task_id, kind="formatted_pdf", file_path=formatted_pdf)
            for key in (
                "source_extraction_result",
                "source_front_matter_result",
                "template_extraction_result",
                "template_profile",
                "cover_mapping",
                "cover_mapping_result",
                "front_matter_template",
                "ai_package_result",
                "content_lock_report",
                "structure_index",
                "front_section_evidence",
                "render_result",
                "field_refresh_result",
                "structural_qa",
                "visual_qa",
            ):
                artifact_path = _phase111_artifact_path(artifacts, key)
                if artifact_path:
                    self.repos.documents.add(task_id=state.task_id, kind=f"phase111_{key}", file_path=artifact_path)
            normalized_md = _phase111_artifact_path(artifacts, "normalized_md")
            if normalized_md:
                self.repos.documents.add(task_id=state.task_id, kind="phase111_normalized_md", file_path=normalized_md, file_hash="")

            summary = {
                **dict(pipeline.summary),
                "mode": PHASE111_PIPELINE_MODE,
                "phase111": dict(pipeline.summary),
                "deliverable": pipeline.status == "PASS",
                "delivery_status": "PASS" if pipeline.status == "PASS" else "BLOCKING",
                "delivery_message": (
                    "可交付：Phase111 AI-first 重建已通过结构与视觉 Gate"
                    if pipeline.status == "PASS"
                    else "不可交付：Phase111 AI-first 重建存在阻断或警告，请查看流水线报告"
                ),
                "formatted_docx": formatted_docx,
                "formatted_pdf": formatted_pdf,
                "phase111_pipeline_summary": str(report_json) if report_json.is_file() else None,
                "phase111_latest_output": str(latest_output) if latest_output.is_file() else None,
                "phase111_structural_qa": structural_qa,
                "phase111_visual_qa": visual_qa_path,
                "latest_deliverable": {
                    "formatted_docx": formatted_docx,
                    "formatted_pdf": formatted_pdf,
                    "latest_output_manifest": str(latest_output) if latest_output.is_file() else None,
                },
            }
            self.repos.json.add_report(
                task_id=state.task_id,
                report_json_path=str(report_json) if report_json.is_file() else None,
                report_html_path=None,
                summary=summary,
            )

            final_status = TaskStatus.COMPLETED if pipeline.status == "PASS" else TaskStatus.FAILED
            result_stage = TaskStage.COMPLETED if final_status == TaskStatus.COMPLETED else TaskStage.FAILED
            message = "Phase111 AI-first 重建完成" if final_status == TaskStatus.COMPLETED else "Phase111 AI-first 重建存在阻断问题"
            self.update_status(
                state.task_id,
                status=final_status,
                stage=result_stage,
                progress=100,
                error_message=None if final_status == TaskStatus.COMPLETED else summary["delivery_message"],
            )
            self._emit_progress(
                opts,
                message=message,
                progress=100,
                stage=result_stage,
                level="info" if final_status == TaskStatus.COMPLETED else "error",
                detail=summary["delivery_message"],
                artifact_path=task_output_dir,
            )
            task_state = self.get_task_state(state.task_id)
            outputs = task_state.outputs if task_state else {}
            manifest_path, latest_manifest_path = _write_delivery_manifest(
                task_id=state.task_id,
                mode=PHASE111_PIPELINE_MODE,
                task_output_dir=task_output_dir,
                output_root_dir=request.output_dir,
                status=final_status,
                stage=result_stage,
                message=message,
                summary=summary,
                outputs=outputs,
            )
            self.repos.documents.add(task_id=state.task_id, kind="delivery_manifest", file_path=manifest_path)
            self.repos.documents.add(task_id=state.task_id, kind="latest_output_manifest", file_path=latest_manifest_path)
            summary["delivery_manifest"] = str(manifest_path)
            summary["latest_output_manifest"] = str(latest_manifest_path)
            return WorkflowResult(
                task_id=state.task_id,
                status=final_status,
                stage=result_stage,
                formatted_docx=outputs.get("formatted_docx") or formatted_docx,
                review_docx=None,
                report_json=str(report_json) if report_json.is_file() else None,
                report_html=None,
                message=message,
                summary=summary,
            )
        except WorkflowCancelled:
            self._emit_progress(
                opts,
                message="任务已取消，原文件未被覆盖",
                progress=0,
                stage=TaskStage.FAILED,
                level="warning",
            )
            return self._cancelled_result(state.task_id)
        except Exception as exc:
            message = self._workflow_error_message(exc)
            self.update_status(
                state.task_id,
                status=TaskStatus.FAILED,
                stage=TaskStage.FAILED,
                progress=100,
                error_message=message,
            )
            self._emit_progress(
                opts,
                message=message,
                progress=100,
                stage=TaskStage.FAILED,
                level="error",
            )
            return WorkflowResult(
                task_id=state.task_id,
                status=TaskStatus.FAILED,
                stage=TaskStage.FAILED,
                formatted_docx=None,
                review_docx=None,
                report_json=None,
                report_html=None,
                message=message,
                summary={
                    "mode": PHASE111_PIPELINE_MODE,
                    "error_type": self._workflow_error_type(exc),
                    "original_file_preserved": True,
                },
            )

    def run_phase110_workflow(
        self,
        request: CreateTaskRequest,
        options: WorkflowOptions | None = None,
    ) -> WorkflowResult:
        """Run the Phase110 template-skeleton rebuild workflow through app state.

        Phase110 uses the reference template as the package/style/layout base,
        extracts a source semantic model, fills a clean template skeleton, then
        persists the same artifacts/reports the desktop and corpus QA expect.
        """

        opts = options or WorkflowOptions(phase110_rebuild=True)
        state = self.create_task(request)
        try:
            self._check_cancelled(state.task_id, opts, progress=0)
            task_output_dir = Path(request.output_dir) / state.task_id
            self.update_status(
                state.task_id,
                status=TaskStatus.RUNNING,
                stage=TaskStage.PROFILING_TEMPLATE,
                progress=15,
            )
            pipeline = run_phase110_pipeline(
                template_docx=request.template_path,
                source_docx=request.thesis_path,
                output_dir=task_output_dir,
                task_id=state.task_id,
                run_pdf=opts.phase110_pdf_gate,
                prefer_word_pdf=opts.phase110_prefer_word_pdf,
                converter=convert_docx_to_pdf,
                body_font_size_half_points=opts.phase110_body_font_size_half_points,
            )
            acceptance_report_path = task_output_dir / "phase110_acceptance_report.json"
            acceptance = Phase110AcceptanceBuilder().build(
                pipeline_summaries=[task_output_dir / "phase110_pipeline_summary.json"],
                output_json=acceptance_report_path,
                require_pdf_gate=opts.phase110_pdf_gate,
            )
            self._check_cancelled(state.task_id, opts, progress=88)
            self.update_status(
                state.task_id,
                status=TaskStatus.RUNNING,
                stage=TaskStage.REPORTING,
                progress=90,
            )
            self.repos.documents.add(task_id=state.task_id, kind="formatted", file_path=pipeline.formatted_docx)
            for artifact_kind, artifact_path in pipeline.artifacts.items():
                if artifact_path and Path(artifact_path).is_file():
                    self.repos.documents.add(task_id=state.task_id, kind=f"phase110_{artifact_kind}", file_path=artifact_path)
            if pipeline.pdf_preview and pipeline.pdf_preview.pdf_path and Path(pipeline.pdf_preview.pdf_path).is_file():
                self.repos.documents.add(task_id=state.task_id, kind="formatted_pdf", file_path=pipeline.pdf_preview.pdf_path)
            if acceptance_report_path.is_file():
                self.repos.documents.add(task_id=state.task_id, kind="phase110_acceptance_report", file_path=acceptance_report_path)
            self.repos.rebuild_artifacts.add_rebuild_run(
                task_id=state.task_id,
                rebuild_result_json_path=task_output_dir / "rebuild_result.json",
                result=pipeline.rebuild_result,
            )
            report_json = task_output_dir / "report.json"
            report_html = task_output_dir / "report.html"
            comparison_md = task_output_dir / "comparison.md"
            report = _phase110_verification_report(
                input_docx=request.thesis_path,
                formatted_docx=pipeline.formatted_docx,
                pipeline_summary=pipeline.summary,
                parity_checks=list(pipeline.parity_report.checks),
                pdf_gate_checks=list(pipeline.pdf_gate.checks) if pipeline.pdf_gate is not None else [],
            )
            report.summary["phase110_acceptance_report"] = str(acceptance_report_path)
            report.summary["acceptance_status"] = acceptance.status
            report.summary["acceptance_deliverable"] = acceptance.deliverable
            report.summary["acceptance_gate_status_counts"] = acceptance.summary.get("gate_status_counts", {})
            report.summary["section_judgment_complete"] = acceptance.summary.get("section_judgment_complete")
            report.summary["judged_section_node_count"] = acceptance.summary.get("judged_section_node_count")
            report.summary["missing_section_judgment_count"] = acceptance.summary.get("missing_section_judgment_count")
            report.summary["latest_deliverable"] = acceptance.summary.get("latest_deliverable")
            for key in (
                "source_package_parts_copied",
                "source_sidecar_relationships_copied",
                "source_package_part_remap_count",
                "source_package_part_relationship_remap_count",
            ):
                if key in pipeline.summary:
                    report.summary[key] = pipeline.summary.get(key)
            phase110_summary = report.summary.get("phase110") if isinstance(report.summary.get("phase110"), dict) else {}
            phase110_summary["acceptance_status"] = acceptance.status
            phase110_summary["acceptance_report"] = str(acceptance_report_path)
            report.summary["phase110"] = phase110_summary
            report.write_json(report_json)
            report.write_html(report_html)
            report.write_comparison_markdown(comparison_md)
            self.repos.json.add_report(
                task_id=state.task_id,
                report_json_path=str(report_json),
                report_html_path=str(report_html),
                summary=report.summary,
            )
            if (task_output_dir / "template_parity_report.html").exists():
                # Keep the Phase110-native HTML alongside the GUI-compatible report.
                shutil.copyfile(task_output_dir / "template_parity_report.html", task_output_dir / "phase110_template_parity_report.html")
            review_result = None
            if opts.review_docx:
                self._check_cancelled(state.task_id, opts, progress=94)
                position_index = DocumentPositionIndex(
                    schema_version=1,
                    document_id=state.task_id,
                    source_path=pipeline.formatted_docx,
                    positions=[],
                    summary={"position_count": 0, "mode": PHASE110_PIPELINE_MODE, "comment_source": "phase110_report"},
                )
                review_result = self.generate_review_docx(
                    state.task_id,
                    source_docx=pipeline.formatted_docx,
                    position_index=position_index,
                    patch_set=PatchSet(schema_version=1, task_id=state.task_id, patches=[], records=[], summary={}),
                    apply_result=ApplyResult.noop(input_path=pipeline.formatted_docx, reason="phase110_rebuild_report_only"),
                    report=report,
                )
            final_status = TaskStatus.COMPLETED if report.summary.get("deliverable", report.status in {"PASS", "WARNING"}) else TaskStatus.FAILED
            self.update_status(
                state.task_id,
                status=final_status,
                stage=TaskStage.COMPLETED if final_status == TaskStatus.COMPLETED else TaskStage.FAILED,
                progress=100,
                error_message=None if final_status == TaskStatus.COMPLETED else report.summary.get("delivery_message"),
            )
            task_state = self.get_task_state(state.task_id)
            outputs = task_state.outputs if task_state else {}
            summary = dict(report.summary)
            if review_result is not None:
                summary["review_comment_count"] = review_result.summary.get("comment_count", 0)
            result_status = task_state.status if task_state else final_status
            result_stage = task_state.stage if task_state else (TaskStage.COMPLETED if final_status == TaskStatus.COMPLETED else TaskStage.FAILED)
            message = "Phase110 模板骨架重建完成" if final_status == TaskStatus.COMPLETED else "Phase110 模板骨架重建存在阻断问题"
            manifest_path, latest_manifest_path = _write_delivery_manifest(
                task_id=state.task_id,
                mode=PHASE110_PIPELINE_MODE,
                task_output_dir=task_output_dir,
                output_root_dir=request.output_dir,
                status=result_status,
                stage=result_stage,
                message=message,
                summary=summary,
                outputs=outputs,
            )
            self.repos.documents.add(task_id=state.task_id, kind="delivery_manifest", file_path=manifest_path)
            self.repos.documents.add(task_id=state.task_id, kind="latest_output_manifest", file_path=latest_manifest_path)
            summary["delivery_manifest"] = str(manifest_path)
            summary["latest_output_manifest"] = str(latest_manifest_path)
            return WorkflowResult(
                task_id=state.task_id,
                status=result_status,
                stage=result_stage,
                formatted_docx=outputs.get("formatted_docx") or pipeline.formatted_docx,
                review_docx=outputs.get("review_docx"),
                report_json=str(report_json),
                report_html=outputs.get("report_html") or str(report_html),
                message=message,
                summary=summary,
            )
        except WorkflowCancelled:
            return self._cancelled_result(state.task_id)
        except Exception as exc:
            message = self._workflow_error_message(exc)
            self.update_status(
                state.task_id,
                status=TaskStatus.FAILED,
                stage=TaskStage.FAILED,
                progress=100,
                error_message=message,
            )
            return WorkflowResult(
                task_id=state.task_id,
                status=TaskStatus.FAILED,
                stage=TaskStage.FAILED,
                formatted_docx=None,
                review_docx=None,
                report_json=None,
                report_html=None,
                message=message,
                summary={
                    "mode": PHASE110_PIPELINE_MODE,
                    "error_type": self._workflow_error_type(exc),
                    "original_file_preserved": True,
                },
            )

    def run_template_first_workflow(
        self,
        request: CreateTaskRequest,
        options: WorkflowOptions | None = None,
    ) -> WorkflowResult:
        """Run the default Template-First Rebuild workflow.

        This path copies the template as the output base, extracts thesis
        content blocks, maps them into template slots, rebuilds a new DOCX, then
        runs PDF/visual/human-review gates. The legacy patch workflow remains
        available by setting ``template_first_rebuild=False``.
        """

        opts = options or WorkflowOptions(template_first_rebuild=True)
        state = self.create_task(request)
        try:
            self._check_cancelled(state.task_id, opts, progress=0)
            profile = self.profile_template(state.task_id)
            self._check_cancelled(state.task_id, opts, progress=30)
            structure = self.analyze_thesis(state.task_id)
            self._check_cancelled(state.task_id, opts, progress=50)
            position_index = self.build_position_index(state.task_id, structure)
            self._check_cancelled(state.task_id, opts, progress=60)
            content_blocks = self.extract_rebuild_content_blocks(state.task_id, structure)
            template_slots = self.detect_rebuild_template_slots(state.task_id, profile)
            migration_plan = self.plan_rebuild_migration(
                state.task_id,
                content_blocks=content_blocks,
                template_slots=template_slots,
            )
            self._check_cancelled(state.task_id, opts, progress=70)
            if _migration_plan_requires_review(migration_plan) and opts.require_review:
                self.update_status(
                    state.task_id,
                    status=TaskStatus.WAITING_REVIEW,
                    stage=TaskStage.HUMAN_REVIEW,
                    progress=72,
                    error_message="模板优先重建存在需要确认的迁移项",
                )
                return WorkflowResult(
                    task_id=state.task_id,
                    status=TaskStatus.WAITING_REVIEW,
                    stage=TaskStage.HUMAN_REVIEW,
                    formatted_docx=None,
                    review_docx=None,
                    report_json=None,
                    report_html=None,
                    message=f"模板优先重建发现 {migration_plan.summary.get('review_required_count', 0)} 个需要人工确认的迁移项",
                    summary={
                        "mode": "template_first_rebuild",
                        "review_required": migration_plan.summary.get("review_required_count", 0),
                        "content_block_count": content_blocks.summary.get("block_count", len(content_blocks.blocks)),
                        "template_slot_count": template_slots.summary.get("slot_count", len(template_slots.slots)),
                        "migration_action_count": migration_plan.summary.get("action_count", len(migration_plan.actions)),
                        "original_file_preserved": True,
                    },
                )
            review_items = _review_items_for_migration_plan(state.task_id, migration_plan, content_blocks)
            approved_migration_plan = self.approve_rebuild_migration_plan(
                state.task_id,
                migration_plan,
                ReviewQueue(
                    schema_version=1,
                    task_id=state.task_id,
                    items=review_items,
                    summary={
                        "total": len(review_items),
                        "pending": 0,
                    },
                ),
                [ReviewDecision(review_id=item.review_id, decision="accept") for item in review_items],
            )
            return self._finish_template_first_workflow(
                task_id=state.task_id,
                request=request,
                profile=profile,
                position_index=position_index,
                content_blocks=content_blocks,
                template_slots=template_slots,
                migration_plan=approved_migration_plan,
                options=opts,
            )
        except WorkflowCancelled:
            return self._cancelled_result(state.task_id)
        except Exception as exc:
            message = self._workflow_error_message(exc)
            self.update_status(
                state.task_id,
                status=TaskStatus.FAILED,
                stage=TaskStage.FAILED,
                progress=100,
                error_message=message,
            )
            return WorkflowResult(
                task_id=state.task_id,
                status=TaskStatus.FAILED,
                stage=TaskStage.FAILED,
                formatted_docx=None,
                review_docx=None,
                report_json=None,
                report_html=None,
                message=message,
                summary={
                    "mode": "template_first_rebuild",
                    "error_type": self._workflow_error_type(exc),
                    "original_file_preserved": True,
                },
            )

    def resume_after_review(
        self,
        task_id: str,
        decisions: list[ReviewDecision],
        options: WorkflowOptions | None = None,
    ) -> WorkflowResult:
        """Resume a task that paused at the Human Review Gate."""

        opts = options or WorkflowOptions()
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.output_dir:
            raise ValueError("Task is missing required workflow paths")
        try:
            if self._is_visual_review_only_resume(task_id, decisions):
                return self._complete_visual_review_only_resume(task_id, decisions, opts)
            if opts.template_first_rebuild:
                return self._resume_template_first_after_review(task_id, decisions, opts)
            if not record.template_path or not record.thesis_path:
                raise ValueError("Task is missing required workflow paths")
            self._check_cancelled(task_id, opts, progress=72)
            task_output_dir = Path(record.output_dir) / task_id
            profile = TemplateProfile.read_json(task_output_dir / "format_profile.json")
            position_index = DocumentPositionIndex.read_json(task_output_dir / "document_position_index.json")
            plan = FormatPlan.from_dict(json.loads((task_output_dir / "format_plan.json").read_text(encoding="utf-8")))
            queue = self.prepare_human_review(task_id, plan, position_index)
            self._check_cancelled(task_id, opts, progress=72)
            approved_plan = self.approve_format_plan(task_id, plan, queue, decisions)
            self._check_cancelled(task_id, opts, progress=78)
            return self._finish_approved_workflow(
                task_id=task_id,
                request=CreateTaskRequest(
                    template_path=Path(record.template_path),
                    thesis_path=Path(record.thesis_path),
                    output_dir=Path(record.output_dir),
                ),
                profile=profile,
                approved_plan=approved_plan,
                position_index=position_index,
                options=opts,
            )
        except WorkflowCancelled:
            return self._cancelled_result(task_id)

    def _resume_template_first_after_review(
        self,
        task_id: str,
        decisions: list[ReviewDecision],
        options: WorkflowOptions,
    ) -> WorkflowResult:
        self._check_cancelled(task_id, options, progress=72)
        request = self._request_for_task(task_id)
        task_output_dir = request.output_dir / task_id
        profile = TemplateProfile.read_json(task_output_dir / "format_profile.json")
        position_index = DocumentPositionIndex.read_json(task_output_dir / "document_position_index.json")
        content_blocks = ContentBlockSet.read_json(task_output_dir / "content_blocks.json")
        template_slots = TemplateSlotSet.read_json(task_output_dir / "template_slots.json")
        migration_plan = MigrationPlan.read_json(task_output_dir / "migration_plan.json")
        review_items = _review_items_for_migration_plan(task_id, migration_plan, content_blocks)
        queue = ReviewQueue(
            schema_version=1,
            task_id=task_id,
            items=review_items,
            summary={"total": migration_plan.summary.get("review_required_count", 0), "pending": 0},
        )
        approved_migration_plan = self.approve_rebuild_migration_plan(task_id, migration_plan, queue, decisions)
        self._check_cancelled(task_id, options, progress=78)
        return self._finish_template_first_workflow(
            task_id=task_id,
            request=request,
            profile=profile,
            position_index=position_index,
            content_blocks=content_blocks,
            template_slots=template_slots,
            migration_plan=approved_migration_plan,
            options=options,
        )

    def _is_visual_review_only_resume(self, task_id: str, decisions: list[ReviewDecision]) -> bool:
        if not decisions:
            return False
        visual_rows = [row for row in self.repos.review_items.list_visual_review_items(task_id) if not row.get("user_decision")]
        visual_ids = {_strip_task_review_prefix(str(row.get("review_id") or ""), task_id) for row in visual_rows}
        return bool(visual_ids) and all(decision.review_id in visual_ids for decision in decisions)

    def _complete_visual_review_only_resume(
        self,
        task_id: str,
        decisions: list[ReviewDecision],
        options: WorkflowOptions,
    ) -> WorkflowResult:
        self._check_cancelled(task_id, options, progress=98)
        self.repos.review_items.update_decisions(task_id=task_id, decisions=decisions)
        report = self._latest_report(task_id)
        status = TaskStatus.COMPLETED
        stage = TaskStage.COMPLETED
        progress = 100
        if report and not report.summary.get("deliverable", report.status in {"PASS", "WARNING"}):
            message = str(report.summary.get("delivery_message") or "视觉审核存在阻断问题，请根据报告处理后重新生成")
        else:
            message = "视觉审核人工确认已记录"
        self.update_status(task_id, status=status, stage=stage, progress=progress, error_message=None)
        state = self.get_task_state(task_id)
        outputs = state.outputs if state else {}
        return WorkflowResult(
            task_id=task_id,
            status=status,
            stage=stage,
            formatted_docx=outputs.get("formatted_docx"),
            review_docx=outputs.get("review_docx"),
            report_json=str(Path(outputs["report_html"]).with_suffix(".json")) if outputs.get("report_html") else None,
            report_html=outputs.get("report_html"),
            message=message,
            summary={
                **(report.summary if report else {}),
                "visual_review_decisions_recorded": len(decisions),
                "original_file_preserved": True,
            },
        )

    def _finish_template_first_workflow(
        self,
        *,
        task_id: str,
        request: CreateTaskRequest,
        profile: TemplateProfile,
        position_index: DocumentPositionIndex,
        content_blocks,
        template_slots,
        migration_plan: MigrationPlan,
        options: WorkflowOptions,
    ) -> WorkflowResult:
        self._check_cancelled(task_id, options, progress=78)
        task_output_dir = Path(request.output_dir) / task_id
        formatted_docx = task_output_dir / "formatted.docx"
        rebuild_result_json = task_output_dir / "rebuild_result.json"
        self.update_status(task_id, status=TaskStatus.APPLYING, stage=TaskStage.APPLYING, progress=82)
        rebuild_result = TemplateFirstRebuilder().rebuild(
            template_docx=request.template_path,
            output_docx=formatted_docx,
            content_blocks=content_blocks,
            template_slots=template_slots,
            migration_plan=migration_plan,
            result_json=rebuild_result_json,
        )
        self.repos.documents.add(task_id=task_id, kind="formatted", file_path=formatted_docx)
        self.repos.rebuild_artifacts.add_rebuild_run(
            task_id=task_id,
            rebuild_result_json_path=rebuild_result_json,
            result=rebuild_result,
        )
        self._check_cancelled(task_id, options, progress=88)
        patch_set, apply_result = _rebuild_report_inputs(task_id, request.thesis_path, formatted_docx, rebuild_result)
        patch_set.write_json(task_output_dir / "patch_set.json")
        apply_result.write_json(task_output_dir / "apply_result.json")
        report = self.verify_and_report(
            task_id,
            profile,
            patch_set,
            apply_result,
            position_index=None,
            run_ooxml_validation=options.run_ooxml_validation,
        )
        report = _with_template_first_summary(
            report,
            content_blocks=content_blocks,
            template_slots=template_slots,
            migration_plan=migration_plan,
            rebuild_result=rebuild_result,
        )
        report_json = task_output_dir / "report.json"
        report_html = task_output_dir / "report.html"
        report.write_json(report_json)
        report.write_html(report_html)
        report.write_comparison_markdown(task_output_dir / "comparison.md")
        self.repos.json.add_report(
            task_id=task_id,
            report_json_path=str(report_json),
            report_html_path=str(report_html),
            summary=report.summary,
        )
        self._check_cancelled(task_id, options, progress=92)
        pdf_gate_result = self._run_template_first_pdf_gate(
            task_id=task_id,
            formatted_docx=formatted_docx,
            output_dir=task_output_dir,
            converter=convert_docx_to_pdf,
        )
        report = self._merge_pdf_gate_into_report(
            task_id=task_id,
            report=report,
            pdf_gate_result=pdf_gate_result,
            report_json=report_json,
            report_html=report_html,
        )
        visual_review_result = None
        if options.visual_qa:
            self._check_cancelled(task_id, options, progress=94)
            pdf_path = _artifact_path(pdf_gate_result, "formatted_pdf")
            if pdf_gate_result.summary.get("ready_for_visual_qa") and pdf_path:
                visual_review_result = self.run_visual_review(
                    task_id,
                    pdf_path=pdf_path,
                    report=report,
                    report_json=report_json,
                    report_html=report_html,
                )
            else:
                visual_review_result = PdfVisualReviewResult.unavailable(
                    task_id=task_id,
                    pdf_path=pdf_path,
                    reason=str(pdf_gate_result.steps[0].message if pdf_gate_result.steps else "PDF 导出不可用，视觉审核已降级为人工评审"),
                    error_type=str(pdf_gate_result.summary.get("pdf_export_error_type") or "PDF_EXPORT_UNAVAILABLE"),
                )
                self.record_visual_review_result(
                    task_id,
                    result=visual_review_result,
                    report=report,
                    report_json=report_json,
                    report_html=report_html,
                )
            report = VerificationReport.read_json(report_json)
        review_result = None
        if options.review_docx:
            self._check_cancelled(task_id, options, progress=96)
            review_result = self.generate_review_docx(
                task_id,
                source_docx=formatted_docx,
                position_index=position_index,
                patch_set=patch_set,
                apply_result=apply_result,
                report=report,
            )
        if visual_review_result is not None and options.visual_qa_require_review and visual_review_result.items:
            self.update_status(
                task_id,
                status=TaskStatus.WAITING_REVIEW,
                stage=TaskStage.HUMAN_REVIEW,
                progress=98,
                error_message="视觉审核需要人工确认",
            )
        else:
            final_status = TaskStatus.COMPLETED if report.summary.get("deliverable", report.status in {"PASS", "WARNING"}) else TaskStatus.FAILED
            self.update_status(
                task_id,
                status=final_status,
                stage=TaskStage.COMPLETED if final_status == TaskStatus.COMPLETED else TaskStage.FAILED,
                progress=100,
                error_message=None if final_status == TaskStatus.COMPLETED else report.summary.get("delivery_message"),
            )
        task_state = self.get_task_state(task_id)
        outputs = task_state.outputs if task_state else {}
        summary = dict(report.summary)
        summary["mode"] = "template_first_rebuild"
        if review_result is not None:
            summary["review_comment_count"] = review_result.summary.get("comment_count", 0)
        if visual_review_result is not None:
            summary["visual_review_status"] = visual_review_result.status
            summary["visual_review_item_count"] = len(visual_review_result.items)
            summary["visual_review_pending"] = bool(options.visual_qa_require_review and visual_review_result.items)
        result_status = task_state.status if task_state else TaskStatus.COMPLETED
        result_stage = task_state.stage if task_state else TaskStage.COMPLETED
        if result_status == TaskStatus.WAITING_REVIEW and visual_review_result is not None:
            message = f"视觉审核发现 {len(visual_review_result.items)} 个需要人工确认的问题"
        else:
            message = "模板优先重建完成" if report.status in {"PASS", "WARNING"} else "模板优先重建存在阻断问题"
        return WorkflowResult(
            task_id=task_id,
            status=result_status,
            stage=result_stage,
            formatted_docx=outputs.get("formatted_docx"),
            review_docx=outputs.get("review_docx"),
            report_json=str(report_json),
            report_html=outputs.get("report_html"),
            message=message,
            summary=summary,
        )

    def _run_template_first_pdf_gate(
        self,
        *,
        task_id: str,
        formatted_docx: str | Path,
        output_dir: str | Path,
        converter=convert_docx_to_pdf,
    ) -> RebuildResult:
        gate_result_json = Path(output_dir) / "pdf_gate_result.json"
        result = _run_pdf_gate(
            task_id=task_id,
            formatted_docx=formatted_docx,
            output_dir=Path(output_dir) / "preview",
            result_json=gate_result_json,
            converter=converter,
        )
        self.repos.rebuild_artifacts.add_rebuild_run(
            task_id=task_id,
            rebuild_result_json_path=gate_result_json,
            result=result,
        )
        pdf_path = _artifact_path(result, "formatted_pdf")
        if pdf_path:
            self.repos.documents.add(task_id=task_id, kind="formatted_pdf", file_path=pdf_path)
        return result

    def _merge_pdf_gate_into_report(
        self,
        *,
        task_id: str,
        report: VerificationReport,
        pdf_gate_result: RebuildResult,
        report_json: str | Path,
        report_html: str | Path,
    ) -> VerificationReport:
        summary = dict(report.summary)
        summary["pdf_gate"] = {
            "status": pdf_gate_result.status,
            "deliverable": pdf_gate_result.deliverable,
            "summary": dict(pdf_gate_result.summary),
            "formatted_pdf": _artifact_path(pdf_gate_result, "formatted_pdf"),
        }
        summary["pdf_export_ok"] = bool(pdf_gate_result.summary.get("pdf_export_ok"))
        summary["ready_for_visual_qa"] = bool(pdf_gate_result.summary.get("ready_for_visual_qa"))
        if not summary["pdf_export_ok"]:
            summary["warning_count"] = int(summary.get("warning_count", 0)) + 1
            summary["delivery_message"] = "需人工确认：PDF 导出不可用，请人工打开 DOCX/PDF 验证后再交付"
            summary["deliverable"] = False
            summary["delivery_status"] = "not_deliverable"
        merged = VerificationReport(
            schema_version=report.schema_version,
            status="WARNING" if report.status == "PASS" and not summary["pdf_export_ok"] else report.status,
            generated_at=utc_now_iso(),
            input_docx=report.input_docx,
            formatted_docx=report.formatted_docx,
            issues=list(report.issues),
            summary=summary,
        )
        merged.write_json(report_json)
        merged.write_html(report_html)
        merged.write_comparison_markdown(Path(report_json).with_name("comparison.md"))
        self.repos.json.add_report(
            task_id=task_id,
            report_json_path=str(report_json),
            report_html_path=str(report_html),
            summary=merged.summary,
        )
        return merged

    def _finish_approved_workflow(
        self,
        *,
        task_id: str,
        request: CreateTaskRequest,
        profile: TemplateProfile,
        approved_plan: FormatPlan,
        position_index: DocumentPositionIndex,
        options: WorkflowOptions,
    ) -> WorkflowResult:
        self._check_cancelled(task_id, options, progress=80)
        patch_set = self.build_patches(task_id, approved_plan, position_index)
        self._check_cancelled(task_id, options, progress=82)
        if options.auto_fix and not options.check_only:
            self._check_cancelled(task_id, options, progress=84)
            apply_result = self.apply_format_patches(task_id, patch_set, position_index)
            if options.refresh_fields:
                self._check_cancelled(task_id, options, progress=90)
                apply_result = self._refresh_fields_for_output(task_id, apply_result)
            self._check_cancelled(task_id, options, progress=91)
        else:
            record = self.repos.tasks.get(task_id)
            if record is None or not record.thesis_path:
                raise KeyError(f"Task not found: {task_id}")
            apply_result = ApplyResult.noop(input_path=record.thesis_path, reason="check_only")
            if options.refresh_fields:
                apply_result = self._with_word_refresh_summary(
                    apply_result,
                    WordRefreshResult(
                        ok=False,
                        skipped=True,
                        target_path=apply_result.output_path,
                        message="仅检查模式不生成格式化副本，已跳过 Word 目录/域刷新",
                        error_type="CHECK_ONLY",
                    ),
                )
            self.update_status(
                task_id,
                status=TaskStatus.RUNNING,
                stage=TaskStage.VERIFYING,
                progress=90,
            )
            self._check_cancelled(task_id, options, progress=90)
        self._check_cancelled(task_id, options, progress=92)
        report = self.verify_and_report(
            task_id,
            profile,
            patch_set,
            apply_result,
            position_index=position_index,
            run_ooxml_validation=options.run_ooxml_validation,
        )
        visual_review_result = None
        if options.visual_qa and apply_result.output_path and Path(apply_result.output_path).suffix.lower() == ".docx":
            self._check_cancelled(task_id, options, progress=94)
            visual_review_result = self.run_visual_review_for_docx(
                task_id,
                docx_path=apply_result.output_path,
                report=report,
            )
            report = VerificationReport.read_json(Path(request.output_dir) / task_id / "report.json")
        review_result = None
        if options.review_docx:
            self._check_cancelled(task_id, options, progress=96)
            review_result = self.generate_review_docx(
                task_id,
                source_docx=apply_result.output_path,
                position_index=position_index,
                patch_set=patch_set,
                apply_result=apply_result,
                report=report,
            )
        if visual_review_result is not None and options.visual_qa_require_review and visual_review_result.items:
            self.update_status(
                task_id,
                status=TaskStatus.WAITING_REVIEW,
                stage=TaskStage.HUMAN_REVIEW,
                progress=98,
                error_message="视觉审核需要人工确认",
            )
        task_state = self.get_task_state(task_id)
        outputs = task_state.outputs if task_state else {}
        output_dir = Path(request.output_dir) / task_id
        mode_message = "格式检查完成" if options.check_only or not options.auto_fix else "格式处理完成"
        summary = dict(report.summary)
        summary["mode"] = "check_only" if options.check_only or not options.auto_fix else "auto_fix"
        if visual_review_result is not None:
            summary["visual_review_status"] = visual_review_result.status
            summary["visual_review_item_count"] = len(visual_review_result.items)
            summary["visual_review_pending"] = bool(options.visual_qa_require_review and visual_review_result.items)
        if review_result is not None:
            summary["review_comment_count"] = review_result.summary.get("comment_count", 0)
        result_status = task_state.status if task_state else TaskStatus.COMPLETED
        result_stage = task_state.stage if task_state else TaskStage.COMPLETED
        if result_status == TaskStatus.WAITING_REVIEW and visual_review_result is not None:
            message = f"视觉审核发现 {len(visual_review_result.items)} 个需要人工确认的问题"
        else:
            message = mode_message if report.status in {"PASS", "WARNING"} else "格式处理存在阻断问题"
        return WorkflowResult(
            task_id=task_id,
            status=result_status,
            stage=result_stage,
            formatted_docx=outputs.get("formatted_docx"),
            review_docx=outputs.get("review_docx"),
            report_json=str(output_dir / "report.json"),
            report_html=outputs.get("report_html"),
            message=message,
            summary=summary,
        )

    def _check_cancelled(self, task_id: str, options: WorkflowOptions, *, progress: int | None = None) -> None:
        if not options.cancel_check or not options.cancel_check():
            return
        self.update_status(
            task_id,
            status=TaskStatus.CANCELLED,
            stage=TaskStage.FAILED,
            progress=progress,
            error_message="用户取消任务",
        )
        raise WorkflowCancelled("用户取消任务")

    def _cancelled_result(self, task_id: str) -> WorkflowResult:
        state = self.get_task_state(task_id)
        return WorkflowResult(
            task_id=task_id,
            status=TaskStatus.CANCELLED,
            stage=state.stage if state else TaskStage.FAILED,
            formatted_docx=None,
            review_docx=None,
            report_json=None,
            report_html=None,
            message="任务已取消，原文件未被覆盖",
            summary={
                "cancelled": True,
                "original_file_preserved": True,
            },
        )

    def _refresh_fields_for_output(self, task_id: str, apply_result: ApplyResult) -> ApplyResult:
        self.update_status(
            task_id,
            status=TaskStatus.APPLYING,
            stage=TaskStage.APPLYING,
            progress=91,
        )
        try:
            refresh_result = refresh_docx_fields(apply_result.output_path, enabled=True)
        except Exception as exc:
            refresh_result = WordRefreshResult(
                ok=False,
                skipped=True,
                target_path=apply_result.output_path,
                message="Word 目录/域刷新异常，已跳过",
                error_type=exc.__class__.__name__,
            )
        updated_result = self._with_word_refresh_summary(apply_result, refresh_result)
        record = self.repos.tasks.get(task_id)
        if record is not None and record.output_dir:
            updated_result.write_json(Path(record.output_dir) / task_id / "apply_result.json")
        return updated_result

    @staticmethod
    def _with_word_refresh_summary(apply_result: ApplyResult, refresh_result: WordRefreshResult) -> ApplyResult:
        return replace(
            apply_result,
            summary={
                **apply_result.summary,
                "word_field_refresh": refresh_result.to_dict(),
            },
        )

    def _rollback_patch_set(
        self,
        *,
        task_id: str,
        patch_set: PatchSet,
        action_id: str | None = None,
    ) -> PatchSet:
        source_records = [
            patch
            for patch in patch_set.records
            if patch.operation == "apply_style"
            and patch.field == "style"
            and patch.review_status == "approved"
            and patch.apply_status in {"pending", "planned", "applied"}
        ]
        if action_id:
            source_records = [patch for patch in source_records if _matches_action_id(patch.action_id, action_id)]
            if not source_records:
                raise ValueError(f"可回滚 patch 不存在: {action_id}")
        rollback_records = []
        for patch in reversed(source_records):
            rollback_records.append(
                replace(
                    patch,
                    action_id=f"rollback-{_safe_artifact_name(patch.action_id)}",
                    before=dict(patch.after),
                    after=dict(patch.before),
                    source="rollback",
                    apply_status="pending",
                    error_message=None,
                )
            )
        if not rollback_records:
            raise ValueError("当前任务没有可回滚的已批准格式补丁")
        return PatchSet(
            schema_version=1,
            task_id=task_id,
            patches=list(rollback_records),
            records=list(rollback_records),
            summary={
                "rollback": True,
                "target_action_id": action_id,
                "patch_count": len(rollback_records),
                "record_count": len(rollback_records),
                "executable_patch_count": len(rollback_records),
                "operation_counts": {"apply_style": len(rollback_records)},
                "record_operation_counts": {"apply_style": len(rollback_records)},
                "executable_operation_counts": {"apply_style": len(rollback_records)},
            },
            warnings=[],
        )

    def generate_review_docx(
        self,
        task_id: str,
        *,
        source_docx: str | Path,
        position_index: DocumentPositionIndex,
        patch_set: PatchSet,
        apply_result: ApplyResult,
        report: VerificationReport,
        output_docx: str | Path | None = None,
        result_json: str | Path | None = None,
    ) -> ReviewDocxResult:
        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        task_output_dir = Path(record.output_dir or ".") / task_id
        output = Path(output_docx) if output_docx else task_output_dir / "review.docx"
        json_path = Path(result_json) if result_json else task_output_dir / "review_result.json"
        result = ReviewDocxGenerator().generate(
            source_docx=source_docx,
            output_docx=output,
            position_index=position_index,
            patch_set=patch_set,
            apply_result=apply_result,
            report=report,
            result_json=json_path,
            validate_output=False,
        )
        self.repos.documents.add(task_id=task_id, kind="review", file_path=output)
        return result

    def rollback_task(
        self,
        task_id: str,
        *,
        action_id: str | None = None,
        output_docx: str | Path | None = None,
        report: bool = True,
    ) -> RollbackResult:
        """Generate a rollback DOCX without overwriting the original or formatted output."""

        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.thesis_path or not record.output_dir:
            raise ValueError("Task is missing required workflow paths")
        output_dir = Path(record.output_dir) / task_id
        formatted_docx = output_dir / "formatted.docx"
        if not formatted_docx.is_file():
            raise FileNotFoundError("格式化 DOCX 不存在，无法生成回滚文件")
        position_index = DocumentPositionIndex.read_json(output_dir / "document_position_index.json")
        patch_set = PatchSet.read_json(output_dir / "patch_set.json")
        rollback_patch_set = self._rollback_patch_set(
            task_id=task_id,
            patch_set=patch_set,
            action_id=action_id,
        )
        rollback_path = Path(output_docx) if output_docx else output_dir / (
            f"rollback-{_safe_artifact_name(action_id)}.docx" if action_id else "rollback-all.docx"
        )
        apply_result_path = rollback_path.with_suffix(".apply_result.json")
        apply_result = FormatApplier().apply(
            input_docx=formatted_docx,
            output_docx=rollback_path,
            patch_set=rollback_patch_set,
            position_index=position_index,
            result_json=apply_result_path,
            validate_output=False,
        )
        self.repos.documents.add(task_id=task_id, kind="rollback", file_path=rollback_path)
        report_json = None
        report_html = None
        comparison_md = None
        verification = None
        if report:
            profile = TemplateProfile.read_json(output_dir / "format_profile.json")
            report_json_path = rollback_path.with_suffix(".report.json")
            report_html_path = rollback_path.with_suffix(".report.html")
            verification = FormatVerifier().verify(
                input_docx=record.thesis_path,
                formatted_docx=apply_result.output_path,
                template_profile=profile,
                patch_set=rollback_patch_set,
                apply_result=apply_result,
                report_json=report_json_path,
                report_html=report_html_path,
                run_ooxml_validation=False,
                position_index=position_index,
            )
            comparison_path = rollback_path.with_suffix(".comparison.md")
            verification.write_comparison_markdown(comparison_path)
            report_json = str(report_json_path)
            report_html = str(report_html_path)
            comparison_md = str(comparison_path)
        summary: dict[str, object] = {
            "rollback": True,
            "rollback_mode": "single_patch" if action_id else "full_task",
            "target_action_id": action_id,
            "reverted_patches": apply_result.summary.get("applied", 0),
            "failed": apply_result.summary.get("failed", 0),
            "skipped": apply_result.summary.get("skipped", 0),
            "original_file_preserved": True,
            "formatted_file_preserved": True,
        }
        if verification is not None:
            summary["verification_status"] = verification.status
            summary["deliverable"] = verification.summary.get("deliverable")
        return RollbackResult(
            task_id=task_id,
            rolled_back_docx=str(rollback_path),
            rollback_mode="single_patch" if action_id else "full_task",
            reverted_patches=int(apply_result.summary.get("applied", 0)),
            report_json=report_json,
            report_html=report_html,
            comparison_md=comparison_md,
            summary=summary,
        )

    def regenerate_from_history(
        self,
        task_id: str,
        *,
        output_dir: str | Path | None = None,
        options: WorkflowOptions | None = None,
    ) -> RegenerateResult:
        """Re-run a historical task from its persisted template/thesis paths."""

        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if not record.template_path or not record.thesis_path or not record.output_dir:
            raise ValueError("Task is missing required workflow paths")
        opts = options or WorkflowOptions(require_review=False, run_ooxml_validation=False)
        destination = Path(output_dir) if output_dir else Path(record.output_dir)
        result = self.run_workflow(
            CreateTaskRequest(
                template_path=Path(record.template_path),
                thesis_path=Path(record.thesis_path),
                output_dir=destination,
            ),
            opts,
        )
        return RegenerateResult(
            source_task_id=task_id,
            new_task_id=result.task_id,
            formatted_docx=result.formatted_docx,
            report_json=result.report_json,
            report_html=result.report_html,
            message=f"已从历史任务重新生成输出：{result.task_id}",
            summary={
                **result.summary,
                "regenerated_from_task_id": task_id,
                "original_file_preserved": True,
            },
        )

    def generate_pdf_preview(self, task_id: str) -> PreviewResult:
        """Generate or refresh a PDF preview for the current task output."""

        state = self.get_task_state(task_id)
        if state is None:
            raise KeyError(f"Task not found: {task_id}")
        source = state.outputs.get("formatted_docx") or state.outputs.get("review_docx")
        if not source:
            raise FileNotFoundError("当前任务没有可预览的 DOCX 输出")
        record = self.repos.tasks.get(task_id)
        if record is None or not record.output_dir:
            raise ValueError("Task is missing required workflow paths")
        preview_dir = Path(record.output_dir) / task_id / "preview"
        result = convert_docx_to_pdf(source, output_dir=preview_dir)
        if result.ok and result.pdf_path:
            self.repos.documents.add(task_id=task_id, kind="preview_pdf", file_path=result.pdf_path)
        return PreviewResult(
            task_id=task_id,
            source_docx=result.source_docx,
            pdf_path=result.pdf_path,
            ok=result.ok,
            skipped=result.skipped,
            message=result.message,
            summary=result.to_dict(),
        )

    def get_task_state(self, task_id: str) -> TaskState | None:
        record = self.repos.tasks.get(task_id)
        if record is None:
            return None
        output_dir = Path(record.output_dir or ".") / task_id if record.output_dir else None
        formatted_docx = output_dir / "formatted.docx" if output_dir else None
        formatted_pdf = output_dir / "formatted.pdf" if output_dir else None
        review_docx = output_dir / "review.docx" if output_dir else None
        report_html = output_dir / "report.html" if output_dir else None
        comparison = output_dir / "comparison.md" if output_dir else None
        preview_dir = output_dir / "preview" if output_dir else None
        delivery_manifest = output_dir / "delivery_manifest.json" if output_dir else None
        latest_output_manifest = Path(record.output_dir) / "latest-output.json" if record.output_dir else None
        pdf_visual_review = output_dir / "pdf_visual_review.json" if output_dir else None
        pdf_gate_result = output_dir / "pdf_gate_result.json" if output_dir else None
        phase110_pdf_gate = output_dir / "phase110_pdf_gate_report.json" if output_dir else None
        phase110_pipeline_summary = output_dir / "phase110_pipeline_summary.json" if output_dir else None
        phase110_template_parity = output_dir / "template_parity_report.json" if output_dir else None
        phase110_template_profile = output_dir / "template_profile.json" if output_dir else None
        phase110_source_semantic_model = output_dir / "source_semantic_model.json" if output_dir else None
        phase110_render_plan = output_dir / "render_plan.json" if output_dir else None
        phase110_template_skeleton = output_dir / "template_skeleton.docx" if output_dir else None
        phase110_acceptance_report = output_dir / "phase110_acceptance_report.json" if output_dir else None
        phase111_pipeline_summary = output_dir / "phase111_pipeline_summary.json" if output_dir else None
        phase111_latest_output = Path(record.output_dir) / "latest-output.json" if record.output_dir else None
        phase111_structural_qa = None
        phase111_visual_qa = None
        phase111_template_profile = None
        phase111_normalized_md = None
        phase111_cover_mapping = None
        phase111_cover_mapping_result = None
        if output_dir:
            phase111_structural_candidates = sorted(output_dir.glob("render_rounds/round_*/structural_qa.json"))
            phase111_visual_candidates = sorted(output_dir.glob("render_rounds/round_*/visual_qa/visual_qa.json"))
            phase111_structural_qa = phase111_structural_candidates[-1] if phase111_structural_candidates else None
            phase111_visual_qa = phase111_visual_candidates[-1] if phase111_visual_candidates else None
            phase111_template_profile = output_dir / "template_extracted" / "template_profile.json"
            phase111_normalized_md = output_dir / "normalized_md"
            phase111_cover_mapping = output_dir / "template_extracted" / "cover_mapping.json"
            phase111_cover_mapping_result = output_dir / "template_extracted" / "cover_mapping_result.json"
        preview_pdf = None
        if preview_dir and preview_dir.is_dir():
            preview_pdf = next(iter(sorted(preview_dir.glob("*.pdf"))), None)
        return TaskState(
            task_id=record.task_id,
            status=TaskStatus(record.status),
            stage=TaskStage(record.stage),
            progress=record.progress,
            message=record.error_message or self._message_for_stage(record.stage),
            outputs={
                "formatted_docx": str(formatted_docx) if formatted_docx and formatted_docx.exists() else None,
                "report_html": str(report_html) if report_html and report_html.exists() else None,
                "comparison_md": str(comparison) if comparison and comparison.exists() else None,
                "review_docx": str(review_docx) if review_docx and review_docx.exists() else None,
                "preview_pdf": str(preview_pdf) if preview_pdf and preview_pdf.exists() else None,
                "formatted_pdf": (
                    str(formatted_pdf)
                    if formatted_pdf and formatted_pdf.exists()
                    else (str(preview_pdf) if preview_pdf and preview_pdf.exists() else None)
                ),
                "delivery_manifest": str(delivery_manifest) if delivery_manifest and delivery_manifest.exists() else None,
                "latest_output_manifest": str(latest_output_manifest) if latest_output_manifest and latest_output_manifest.exists() else None,
                "pdf_gate_result": str(pdf_gate_result) if pdf_gate_result and pdf_gate_result.exists() else None,
                "pdf_visual_review": str(pdf_visual_review) if pdf_visual_review and pdf_visual_review.exists() else None,
                "phase110_pdf_gate_report": str(phase110_pdf_gate) if phase110_pdf_gate and phase110_pdf_gate.exists() else None,
                "phase110_pipeline_summary": str(phase110_pipeline_summary) if phase110_pipeline_summary and phase110_pipeline_summary.exists() else None,
                "phase110_template_parity_report": str(phase110_template_parity) if phase110_template_parity and phase110_template_parity.exists() else None,
                "phase110_template_profile": str(phase110_template_profile) if phase110_template_profile and phase110_template_profile.exists() else None,
                "phase110_source_semantic_model": str(phase110_source_semantic_model) if phase110_source_semantic_model and phase110_source_semantic_model.exists() else None,
                "phase110_render_plan": str(phase110_render_plan) if phase110_render_plan and phase110_render_plan.exists() else None,
                "phase110_template_skeleton": str(phase110_template_skeleton) if phase110_template_skeleton and phase110_template_skeleton.exists() else None,
                "phase110_acceptance_report": str(phase110_acceptance_report) if phase110_acceptance_report and phase110_acceptance_report.exists() else None,
                "phase111_pipeline_summary": str(phase111_pipeline_summary) if phase111_pipeline_summary and phase111_pipeline_summary.exists() else None,
                "phase111_latest_output": str(phase111_latest_output) if phase111_latest_output and phase111_latest_output.exists() else None,
                "phase111_structural_qa": str(phase111_structural_qa) if phase111_structural_qa and phase111_structural_qa.exists() else None,
                "phase111_visual_qa": str(phase111_visual_qa) if phase111_visual_qa and phase111_visual_qa.exists() else None,
                "phase111_template_profile": str(phase111_template_profile) if phase111_template_profile and phase111_template_profile.exists() else None,
                "phase111_normalized_md": str(phase111_normalized_md) if phase111_normalized_md and phase111_normalized_md.exists() else None,
                "phase111_content_lock_report": str(phase111_normalized_md / "content_lock_report.json") if phase111_normalized_md and (phase111_normalized_md / "content_lock_report.json").exists() else None,
                "phase111_structure_index": str(phase111_normalized_md / "structure_index.json") if phase111_normalized_md and (phase111_normalized_md / "structure_index.json").exists() else None,
                "phase111_front_section_evidence": str(output_dir / "front_section_evidence.json") if output_dir and (output_dir / "front_section_evidence.json").exists() else None,
                "phase111_cover_mapping": str(phase111_cover_mapping) if phase111_cover_mapping and phase111_cover_mapping.exists() else None,
                "phase111_cover_mapping_result": str(phase111_cover_mapping_result) if phase111_cover_mapping_result and phase111_cover_mapping_result.exists() else None,
            },
        )

    def list_history(self, limit: int = 20) -> list[HistoryTaskSummary]:
        records = self.repos.tasks.list_recent(limit=limit)
        return [
            HistoryTaskSummary(
                task_id=record.task_id,
                status=record.status,
                stage=record.stage,
                progress=record.progress,
                updated_at=record.updated_at,
                template_name=Path(record.template_path).name if record.template_path else None,
                thesis_name=Path(record.thesis_path).name if record.thesis_path else None,
                output_dir=record.output_dir,
            )
            for record in records
        ]

    def find_latest_waiting_review_task(self) -> HistoryTaskSummary | None:
        for task in self.list_history(limit=100):
            if task.status == TaskStatus.WAITING_REVIEW.value:
                return task
        return None

    def list_templates(self, limit: int = 20) -> list[TemplateSummary]:
        rows = self.repos.templates.list_recent(limit=limit)
        return [
            TemplateSummary(
                template_id=str(row["template_id"]),
                template_name=str(row["template_name"]),
                file_path=str(row["file_path"]),
                file_hash=row.get("file_hash"),
                last_used_at=row.get("last_used_at"),
                created_at=str(row["created_at"]),
            )
            for row in rows
        ]

    def list_diagnostics(self, limit: int = 20) -> list[DiagnosticSummary]:
        rows = self.repos.diagnostics.list_recent(limit=limit)
        summaries: list[DiagnosticSummary] = []
        for row in rows:
            path = Path(str(row["file_path"]))
            exists = path.is_file()
            size = path.stat().st_size if exists else None
            summaries.append(
                DiagnosticSummary(
                    diagnostic_id=str(row["diagnostic_id"]),
                    task_id=row.get("task_id"),
                    file_path=str(row["file_path"]),
                    redacted=bool(row.get("redacted")),
                    created_at=str(row["created_at"]),
                    file_exists=exists,
                    file_size=size,
                )
            )
        return summaries

    def refresh_provider_capabilities(
        self,
        *,
        output_dir: str | Path | None = None,
        task_id: str | None = None,
    ) -> ProviderCapabilityState:
        """Probe and persist the latest redacted provider/tool capability state."""

        snapshot = probe_provider_capabilities(output_dir=output_dir)
        self.repos.rebuild_artifacts.replace_provider_capabilities(
            capabilities=snapshot.capabilities,
            task_id=task_id,
        )
        return _provider_state_from_snapshot(snapshot)

    def latest_provider_capabilities(self, *, task_id: str | None = None) -> ProviderCapabilityState | None:
        rows = self.repos.rebuild_artifacts.list_latest_provider_capabilities(task_id=task_id)
        snapshot = snapshot_from_provider_rows(rows)
        return _provider_state_from_snapshot(snapshot) if snapshot is not None else None

    def get_workflow_snapshot(self, task_id: str) -> dict[str, object] | None:
        snapshot = self.repos.snapshots.get(task_id)
        if snapshot is None:
            return None
        state = self.get_task_state(task_id)
        if state is not None:
            snapshot = dict(snapshot)
            snapshot["outputs"] = dict(state.outputs)
        return snapshot

    def list_position_changes(self, task_id: str) -> list[PositionChangeSummary]:
        """Return GUI-safe per-position change summaries for review and edits."""

        snapshot = self.get_workflow_snapshot(task_id)
        if not snapshot:
            return []
        rows = snapshot.get("position_changes")
        if not isinstance(rows, list):
            return []
        summaries: list[PositionChangeSummary] = []
        seen: set[tuple[str, str | None, str | None]] = set()
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            position_id = str(raw.get("position_id") or "")
            if not position_id:
                continue
            action_id = _strip_task_prefix(str(raw.get("action_id") or "")) if raw.get("action_id") else None
            review_id = str(raw.get("review_id") or "") if raw.get("review_id") else None
            row_id = action_id or review_id or str(raw.get("position_created_at") or "")
            dedupe_key = (position_id, row_id, str(raw.get("operation") or ""))
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            before = raw.get("before_json")
            after = raw.get("after_json")
            final_action = raw.get("final_action_json")
            if not isinstance(before, dict) and isinstance(final_action, dict):
                before = final_action.get("before")
            if not isinstance(after, dict) and isinstance(final_action, dict):
                after = final_action.get("after")
            summaries.append(
                PositionChangeSummary(
                    position_id=position_id,
                    location=str(raw.get("user_location_label") or position_id),
                    object_type=str(raw.get("object_type") or "unknown"),
                    detected_role=raw.get("detected_role"),
                    risk_level=raw.get("position_risk_level") or raw.get("risk_level"),
                    operation=raw.get("operation"),
                    field=raw.get("field"),
                    before=before if isinstance(before, dict) else {},
                    after=after if isinstance(after, dict) else {},
                    review_decision=raw.get("user_decision") or raw.get("review_status"),
                    apply_status=raw.get("apply_status"),
                    reason=raw.get("review_issue") or raw.get("patch_error_message"),
                    text_preview=_safe_preview(raw.get("text_preview")),
                    source=raw.get("source"),
                )
            )
        return summaries

    def write_position_summary_markdown(self, task_id: str, output_path: str | Path | None = None) -> str:
        """Write a privacy-safe Markdown summary for per-position review."""

        record = self.repos.tasks.get(task_id)
        if record is None:
            raise KeyError(f"Task not found: {task_id}")
        if output_path is None:
            if not record.output_dir:
                raise ValueError("Task is missing required workflow paths")
            output_path = Path(record.output_dir) / task_id / "position-summary.md"
        output = Path(output_path)
        text = _render_position_summary_markdown(task_id, self.list_position_changes(task_id))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        return str(output)

    def create_position_edit_request(
        self,
        task_id: str,
        *,
        position_id: str,
        user_intent: str,
        target_style_id: str | None = None,
    ) -> PositionEditRequestResult:
        """Create and persist a reviewed-by-default edit plan for one position."""

        position_index = self._latest_position_index(task_id)
        position_row = self.repos.positions.get(task_id=task_id, position_id=position_id)
        if position_row is None:
            raise KeyError(f"position_id not found for task: {position_id}")
        position = next((item for item in position_index.positions if item.position_id == position_id), None)
        if position is None:
            raise KeyError(f"position_id not found in position index artifact: {position_id}")
        edit_request_id = self.repos.position_edits.create_request(
            task_id=task_id,
            position_id=position_id,
            user_intent=user_intent,
            status="pending_review",
            context={
                "position_id": position_id,
                "object_type": position.object_type,
                "detected_role": position.detected_role,
                "style_id": position.style_id,
                "risk_level": position.risk_level,
                "user_location_label": position.user_location_label,
                "text_preview": _safe_preview(position.text_preview),
            },
        )
        plan = PositionEditPlanner().create_plan(
            task_id=task_id,
            edit_request_id=edit_request_id,
            position=position,
            user_intent=user_intent,
            target_style_id=target_style_id,
        )
        task_output_dir = self._task_output_dir(task_id)
        edit_dir = task_output_dir / "position_edits" / edit_request_id
        plan_path = edit_dir / "position_edit_plan.json"
        plan.write_json(plan_path)
        edit_plan_id = self.repos.position_edits.add_plan(
            edit_request_id=edit_request_id,
            task_id=task_id,
            position_id=position_id,
            plan_json_path=plan_path,
            plan=plan,
            status="pending_review",
        )
        review_item = ReviewItem(
            review_id=f"position-edit-{edit_request_id}",
            task_id=task_id,
            action_id=edit_plan_id,
            position_id=position_id,
            issue="特定位置修改需要人工确认",
            suggested_action={
                "source": "position_edit",
                "operation": "confirm_position_edit_plan",
                "edit_request_id": edit_request_id,
                "edit_plan_id": edit_plan_id,
                "plan_json_path": str(plan_path),
                "parameters": plan.operations[0].parameters,
                "expected_effect": plan.expected_effect,
                "risk_level": plan.operations[0].risk_level,
            },
            text_preview=_safe_preview(position.text_preview),
            user_location_label=position.user_location_label,
            risk_level=plan.operations[0].risk_level,
            reason=plan.intent_summary,
        )
        existing_review_items = self.repos.review_items.list_for_task(task_id)
        # Insert without deleting prior review history; use the repository's
        # visual-safe direct DB path to avoid changing existing replacement
        # semantics used by workflow review queues.
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO review_items(
                    review_id, task_id, position_id, issue,
                    suggested_action_json, user_decision, final_action_json,
                    decided_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"{task_id}:{review_item.review_id}",
                    task_id,
                    review_item.position_id,
                    review_item.issue,
                    json.dumps(review_item.suggested_action, ensure_ascii=False, sort_keys=True),
                    None,
                    None,
                    None,
                    utc_now_iso(),
                ),
            )
        return PositionEditRequestResult(
            edit_request_id=edit_request_id,
            task_id=task_id,
            position_id=position_id,
            status="pending_review",
            plan_json_path=str(plan_path),
            requires_review=True,
            summary={
                **plan.summary,
                "edit_plan_id": edit_plan_id,
                "review_item_count_before": len(existing_review_items),
                "review_item_created": review_item.review_id,
            },
        )

    def _position_edit_plan_is_approved(self, *, task_id: str, edit_plan_id: str) -> bool:
        for row in self.repos.review_items.list_for_task(task_id):
            action = row.get("suggested_action_json")
            if not isinstance(action, dict):
                continue
            if action.get("source") != "position_edit":
                continue
            if str(action.get("edit_plan_id") or "") != edit_plan_id:
                continue
            return row.get("user_decision") in {"accept", "apply_similar"}
        return False

    def apply_position_edit_plan(
        self,
        edit_plan_id: str,
        *,
        approved: bool = False,
        run_pdf_gate: bool = False,
        run_visual_qa: bool = False,
        visual_client: ZaGeminiVisualQaClient | None = None,
    ) -> PositionEditRunResult:
        """Apply an approved position edit plan to a new DOCX output."""

        row = self.repos.position_edits.get_plan(edit_plan_id)
        if row is None:
            raise KeyError(f"position edit plan not found: {edit_plan_id}")
        task_id = str(row["task_id"])
        if not approved and not self._position_edit_plan_is_approved(task_id=task_id, edit_plan_id=edit_plan_id):
            raise ValueError("position edit plan must be explicitly approved before execution")
        plan = PositionEditPlan.read_json(str(row["plan_json_path"]))
        position_index = self._latest_position_index(task_id)
        source_docx = self._latest_edit_input_docx(task_id)
        edit_dir = Path(str(row["plan_json_path"])).parent
        output_docx = edit_dir / "edited.docx"
        apply_result_json = edit_dir / "position_edit_apply_result.json"
        executor = PositionEditExecutor()
        patch_set = executor.build_patch_set(plan=plan, position_index=position_index)
        (edit_dir / "position_edit_patch_set.json").write_text(
            json.dumps(patch_set.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        apply_result = executor.execute(
            plan=plan,
            input_docx=source_docx,
            output_docx=output_docx,
            position_index=position_index,
            result_json=apply_result_json,
        )
        status = "applied" if apply_result.summary.get("failed", 0) == 0 else "failed"
        self.repos.patches.append_records(task_id=task_id, records=patch_set.records, default_apply_status="pending")
        for patch_result in apply_result.patch_results:
            self.repos.patches.update_apply_status(
                task_id=task_id,
                action_id=patch_result.action_id,
                apply_status=patch_result.status,
                error_message=None if patch_result.status == "applied" else patch_result.message,
                applied_at=patch_result.applied_at,
        )
        self.repos.documents.add(task_id=task_id, kind="position_edit_docx", file_path=output_docx)
        pdf_gate_path: Path | None = None
        visual_path: Path | None = None
        if run_pdf_gate or run_visual_qa:
            pdf_gate_path = edit_dir / "position_edit_pdf_gate_result.json"
            pdf_gate_result = _run_pdf_gate(
                task_id=task_id,
                formatted_docx=output_docx,
                output_dir=edit_dir / "preview",
                result_json=pdf_gate_path,
                converter=convert_docx_to_pdf,
            )
            self.repos.rebuild_artifacts.add_rebuild_run(
                task_id=task_id,
                rebuild_result_json_path=pdf_gate_path,
                result=pdf_gate_result,
            )
            pdf_path = _artifact_path(pdf_gate_result, "formatted_pdf")
            if pdf_path:
                self.repos.documents.add(task_id=task_id, kind="position_edit_pdf", file_path=pdf_path)
            if run_visual_qa:
                if pdf_path:
                    visual_result = (visual_client or ZaGeminiVisualQaClient()).review_pdf(
                        pdf_path,
                        task_id=task_id,
                        out_json=edit_dir / "position_edit_visual_review.json",
                    )
                else:
                    visual_result = PdfVisualReviewResult.unavailable(
                        task_id=task_id,
                        pdf_path=None,
                        reason="局部修改 PDF 导出不可用，视觉审核已降级为人工确认",
                        error_type=str(pdf_gate_result.summary.get("pdf_export_error_type") or "PDF_EXPORT_UNAVAILABLE"),
                    )
                    visual_result.write_json(edit_dir / "position_edit_visual_review.json")
                visual_path = edit_dir / "position_edit_visual_review.json"
                self.repos.rebuild_artifacts.add_visual_review_run(
                    task_id=task_id,
                    visual_review_json_path=visual_path,
                    result=visual_result,
                )
        edit_run_id = self.repos.position_edits.add_run(
            edit_plan_id=edit_plan_id,
            edit_request_id=str(row["edit_request_id"]),
            task_id=task_id,
            position_id=str(row["position_id"]),
            status=status,
            input_docx_path=source_docx,
            output_docx_path=output_docx,
            apply_result_json_path=apply_result_json,
            pdf_gate_result_json_path=pdf_gate_path,
            visual_review_json_path=visual_path,
            summary={
                "applied": apply_result.summary.get("applied", 0),
                "failed": apply_result.summary.get("failed", 0),
                "source_docx": str(source_docx),
                "output_docx": str(output_docx),
            },
        )
        run = PositionEditRun(
            schema_version=POSITION_EDIT_RUN_SCHEMA_VERSION,
            edit_run_id=edit_run_id,
            edit_plan_id=edit_plan_id,
            edit_request_id=str(row["edit_request_id"]),
            task_id=task_id,
            position_id=str(row["position_id"]),
            status=status,
            input_docx_path=str(source_docx),
            output_docx_path=str(output_docx),
            apply_result_json_path=str(apply_result_json),
            pdf_gate_result_json_path=str(pdf_gate_path) if pdf_gate_path else None,
            visual_review_json_path=str(visual_path) if visual_path else None,
            summary=apply_result.summary,
        )
        run.write_json(edit_dir / "position_edit_run.json")
        self.write_position_summary_markdown(task_id)
        return PositionEditRunResult(
            edit_run_id=edit_run_id,
            edit_plan_id=edit_plan_id,
            edit_request_id=str(row["edit_request_id"]),
            task_id=task_id,
            position_id=str(row["position_id"]),
            status=status,
            output_docx=str(output_docx) if output_docx.exists() else None,
            apply_result_json=str(apply_result_json) if apply_result_json.exists() else None,
            summary={
                **apply_result.summary,
                "pdf_gate_result_json": str(pdf_gate_path) if pdf_gate_path else None,
                "visual_review_json": str(visual_path) if visual_path else None,
            },
        )

    def clear_history(self) -> int:
        return self.repos.tasks.clear_history()

    def clear_templates(self) -> int:
        return self.repos.templates.clear()

    def clear_diagnostics(self) -> DiagnosticCleanupResult:
        rows = self.repos.diagnostics.list_recent(limit=100000)
        deletable_ids: list[str] = []
        files_deleted = 0
        files_missing = 0
        files_failed = 0
        for row in rows:
            path = Path(str(row["file_path"]))
            if path.is_file():
                try:
                    path.unlink()
                except OSError:
                    files_failed += 1
                    continue
                files_deleted += 1
                deletable_ids.append(str(row["diagnostic_id"]))
            else:
                files_missing += 1
                deletable_ids.append(str(row["diagnostic_id"]))
        records_deleted = self.repos.diagnostics.delete_records(deletable_ids)
        return DiagnosticCleanupResult(
            records_deleted=records_deleted,
            files_deleted=files_deleted,
            files_missing=files_missing,
            files_failed=files_failed,
        )

    def clear_cache_files(self, cache_root: str | Path | None = None) -> CacheCleanupResult:
        root = Path(cache_root) if cache_root else self.db.db_path.parent
        root = root.expanduser().resolve()
        data_root = DATA_DIR.expanduser().resolve()
        db_root = self.db.db_path.parent.expanduser().resolve()
        if root != data_root and root != db_root and data_root not in root.parents:
            raise ValueError("缓存清理目录必须位于应用数据目录内")
        if not root.exists():
            return CacheCleanupResult(roots_scanned=0, files_deleted=0, dirs_deleted=0, bytes_deleted=0, failures=0)

        cache_roots = [path for path in root.iterdir() if path.is_dir() and _is_cache_dir(path.name)]
        files_deleted = 0
        dirs_deleted = 0
        bytes_deleted = 0
        failures = 0
        for cache_dir in cache_roots:
            for child in sorted(cache_dir.rglob("*"), key=lambda item: len(item.parts), reverse=True):
                try:
                    if child.is_file() or child.is_symlink():
                        size = child.stat().st_size
                        child.unlink()
                        files_deleted += 1
                        bytes_deleted += size
                    elif child.is_dir():
                        child.rmdir()
                        dirs_deleted += 1
                except OSError:
                    failures += 1
            try:
                cache_dir.rmdir()
                dirs_deleted += 1
            except OSError:
                failures += 1
        return CacheCleanupResult(
            roots_scanned=len(cache_roots),
            files_deleted=files_deleted,
            dirs_deleted=dirs_deleted,
            bytes_deleted=bytes_deleted,
            failures=failures,
        )

    def export_diagnostic_bundle(
        self,
        output_dir: str | Path | None = None,
        *,
        task_id: str | None = None,
    ) -> DiagnosticBundleResult:
        export_dir = Path(output_dir) if output_dir else self.db.db_path.parent / "diagnostics"
        return DiagnosticBundleExporter(db=self.db).export(output_dir=export_dir, task_id=task_id)

    def _validate_create_request(self, request: CreateTaskRequest) -> None:
        if not request.template_path.is_file():
            raise FileNotFoundError(f"模板文件不存在: {request.template_path}")
        if request.template_path.suffix.lower() != ".docx":
            raise ValueError("模板文件必须是 .docx")
        if not request.thesis_path.is_file():
            raise FileNotFoundError(f"论文文件不存在: {request.thesis_path}")
        if request.thesis_path.suffix.lower() != ".docx":
            raise ValueError("论文文件必须是 .docx")
        request.output_dir.mkdir(parents=True, exist_ok=True)
        if not request.output_dir.is_dir():
            raise NotADirectoryError(f"输出目录不可用: {request.output_dir}")

    def _workflow_error_type(self, exc: Exception) -> str:
        if isinstance(exc, BadZipFile):
            return ErrorType.DOCX_CORRUPTION_RISK.value
        if isinstance(exc, TimeoutError):
            return ErrorType.RETRYABLE_ERROR.value
        message = str(exc).lower()
        if "chat model" in message or "model" in message or "openai" in message or "llm" in message:
            return ErrorType.MODEL_ERROR.value
        if isinstance(exc, (FileNotFoundError, NotADirectoryError, ValueError)):
            return ErrorType.USER_ACTION_REQUIRED.value
        return ErrorType.SYSTEM_ERROR.value

    def _workflow_error_message(self, exc: Exception) -> str:
        if isinstance(exc, BadZipFile):
            return "DOCX 文件无法读取或已损坏，原文件未被覆盖"
        if isinstance(exc, TimeoutError):
            return "处理超时，可重试；原文件未被覆盖"
        if self._workflow_error_type(exc) == ErrorType.MODEL_ERROR.value:
            return "模型调用失败或输出不合法，可重试或改用规则模式；原文件未被覆盖"
        if isinstance(exc, ValueError) and ".docx" in str(exc):
            return f"{exc}，原文件未被覆盖"
        if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            return f"{exc}，原文件未被覆盖"
        return "处理失败，原文件未被覆盖"

    def _message_for_stage(self, stage: str) -> str:
        messages = {
            TaskStage.CREATED.value: "任务已创建",
            TaskStage.PROFILING_TEMPLATE.value: "正在读取模板",
            TaskStage.ANALYZING_THESIS.value: "正在分析论文",
            TaskStage.INDEXING_POSITIONS.value: "正在建立位置索引",
            TaskStage.PLANNING.value: "正在生成修订方案",
            TaskStage.HUMAN_REVIEW.value: "等待人工评审",
            TaskStage.APPLYING.value: "正在应用格式",
            TaskStage.VERIFYING.value: "正在校验结果",
            TaskStage.REPORTING.value: "正在生成报告",
            TaskStage.COMPLETED.value: "任务完成",
            TaskStage.FAILED.value: "任务失败",
        }
        return messages.get(stage, "任务状态已更新")
