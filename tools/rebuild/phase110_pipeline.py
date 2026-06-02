from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from tools.core.pdf_preview import PdfPreviewResult, convert_docx_to_pdf

from .openxml_inventory import OpenXmlInventoryScanner
from .phase110_acceptance import Phase110AcceptanceBuilder
from .phase110_pdf_gate import Phase110PdfGate, Phase110PdfGateResult
from .render_planner import RenderPlanner
from .schemas import RebuildResult
from .semantic_candidate_extractor import SemanticCandidateExtractor
from .skeleton_builder import TemplateSkeletonBuilder
from .skeleton_filler import SkeletonFiller
from .template_parity import TemplateParityChecker, TemplateParityReport
from .template_profile_extractor import Phase110TemplateProfile, TemplateProfileExtractor

PHASE110_PIPELINE_MODE = "phase110_template_skeleton"
PHASE110_PIPELINE_SUMMARY_NAME = "phase110_pipeline_summary.json"

PdfConverter = Callable[..., PdfPreviewResult]


@dataclass(frozen=True)
class Phase110PipelineResult:
    """Structured result returned by the reusable Phase110 pipeline."""

    task_id: str
    status: str
    output_dir: str
    formatted_docx: str
    template_skeleton: str
    rebuild_result: RebuildResult
    parity_report: TemplateParityReport
    pdf_preview: PdfPreviewResult | None = None
    pdf_gate: Phase110PdfGateResult | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, str | None] = field(default_factory=dict)

    @property
    def deliverable(self) -> bool:
        return self.status in {"PASS", "WARNING"}


def run_phase110_pipeline(
    *,
    template_docx: str | Path,
    source_docx: str | Path,
    output_dir: str | Path,
    task_id: str = "phase110-pipeline",
    validate_skeleton: bool = True,
    validate_fill: bool = True,
    run_pdf: bool = True,
    prefer_word_pdf: bool = True,
    converter: PdfConverter = convert_docx_to_pdf,
    body_font_size_half_points: int | None = None,
) -> Phase110PipelineResult:
    """Run the Phase110 template-skeleton pipeline and write all artifacts.

    This is the service-safe version of the CLI implementation.  It keeps the
    same artifact names so existing smoke output remains reproducible, while
    allowing TaskService/Corpus QA/GUI to call the same deterministic pipeline.
    """

    template_path = Path(template_docx)
    source_path = Path(source_docx)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    paths = phase110_artifact_paths(out)

    source_inventory = OpenXmlInventoryScanner().scan(source_path, document_id="source", out_json=paths["source_inventory"])
    template_inventory = OpenXmlInventoryScanner().scan(template_path, document_id="template", out_json=paths["template_inventory"])
    profile, _, _ = TemplateProfileExtractor().extract(
        template_inventory,
        template_document_id="template",
        profile_out=paths["template_profile"],
        style_atlas_out=paths["style_atlas"],
        slots_out=paths["template_slots"],
    )
    if body_font_size_half_points is not None:
        profile_data = _profile_with_body_font_size_override(profile.to_dict(), int(body_font_size_half_points))
        paths["template_profile"].write_text(json.dumps(profile_data, ensure_ascii=False, indent=2), encoding="utf-8")
        profile = Phase110TemplateProfile.from_dict(profile_data)
    _, model = SemanticCandidateExtractor().extract(
        source_inventory,
        source_document_id="source",
        candidates_out=paths["semantic_candidates"],
        model_out=paths["source_semantic_model"],
    )
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template_path,
        output_docx=paths["template_skeleton"],
        template_profile=profile.to_dict(),
        template_document_id="template",
        out_map=paths["template_skeleton_map"],
        validate_output=validate_skeleton,
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        task_id=task_id,
        out_json=paths["render_plan"],
    )
    rebuild_result = SkeletonFiller().fill(
        skeleton_docx=paths["template_skeleton"],
        output_docx=paths["formatted_docx"],
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=paths["rebuild_result"],
        validate_output=validate_fill,
    )

    pdf_preview: PdfPreviewResult | None = None
    pdf_gate: Phase110PdfGateResult | None = None
    if run_pdf:
        pdf_preview = _call_pdf_converter(
            converter,
            paths["formatted_docx"],
            output_dir=paths["preview_dir"],
            prefer_word=prefer_word_pdf,
        )
        Path(paths["pdf_gate_result"]).write_text(
            json.dumps(pdf_preview.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        pdf_gate = Phase110PdfGate().check(
            formatted_docx=paths["formatted_docx"],
            preview_result=pdf_preview,
            source_semantic_model=model.to_dict(),
            report_json=paths["phase110_pdf_gate_report"],
        )

    parity = TemplateParityChecker().check(
        template_inventory=template_inventory.to_dict(),
        source_semantic_model=model.to_dict(),
        formatted_docx=paths["formatted_docx"],
        rebuild_result=rebuild_result.to_dict(),
        template_profile=profile.to_dict(),
        report_json=paths["template_parity_report"],
        report_html=paths["template_parity_report_html"],
    )

    summary = _phase110_summary(
        task_id=task_id,
        paths=paths,
        model_summary=model.summary,
        model_metadata=model.metadata,
        rebuild_result=rebuild_result,
        parity=parity,
        pdf_preview=pdf_preview,
        pdf_gate=pdf_gate,
    )
    Path(paths["phase110_pipeline_summary"]).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    acceptance = Phase110AcceptanceBuilder().build(
        pipeline_summaries=[paths["phase110_pipeline_summary"]],
        output_json=paths["phase110_acceptance_report"],
        require_pdf_gate=run_pdf,
    )
    summary["phase110_acceptance_report"] = str(paths["phase110_acceptance_report"])
    summary["acceptance_status"] = acceptance.status
    summary["acceptance_deliverable"] = acceptance.deliverable
    summary["acceptance_gate_status_counts"] = acceptance.summary.get("gate_status_counts", {})
    summary["section_judgment_complete"] = acceptance.summary.get("section_judgment_complete")
    summary["judged_section_node_count"] = acceptance.summary.get("judged_section_node_count")
    summary["missing_section_judgment_count"] = acceptance.summary.get("missing_section_judgment_count")
    summary["latest_deliverable"] = acceptance.summary.get("latest_deliverable")
    phase110_summary = summary.get("phase110") if isinstance(summary.get("phase110"), dict) else {}
    phase110_summary["acceptance_status"] = acceptance.status
    phase110_summary["acceptance_report"] = str(paths["phase110_acceptance_report"])
    summary["phase110"] = phase110_summary
    Path(paths["phase110_pipeline_summary"]).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return Phase110PipelineResult(
        task_id=task_id,
        status=str(summary["status"]),
        output_dir=str(out),
        formatted_docx=str(paths["formatted_docx"]),
        template_skeleton=str(paths["template_skeleton"]),
        rebuild_result=rebuild_result,
        parity_report=parity,
        pdf_preview=pdf_preview,
        pdf_gate=pdf_gate,
        summary=summary,
        artifacts={key: str(value) if value is not None else None for key, value in paths.items() if key != "preview_dir"},
    )



def _profile_with_body_font_size_override(profile: dict[str, Any], size_half_points: int) -> dict[str, Any]:
    patched = json.loads(json.dumps(profile, ensure_ascii=False))
    effective = ((patched.setdefault("observed_structure", {})).setdefault("effective_formats", {})).setdefault("body", {})
    run = effective.setdefault("run", {})
    previous = run.get("size_half_points")
    run["size_half_points"] = size_half_points
    summary = patched.setdefault("summary", {})
    summary["body_font_size_override_half_points"] = size_half_points
    summary["body_font_size_override_previous_half_points"] = previous
    return patched

def phase110_artifact_paths(output_dir: str | Path) -> dict[str, Path]:
    out = Path(output_dir)
    return {
        "source_inventory": out / "openxml_inventory.source.json",
        "template_inventory": out / "openxml_inventory.template.json",
        "template_profile": out / "template_profile.json",
        "style_atlas": out / "style_atlas.json",
        "template_slots": out / "template_slots.json",
        "semantic_candidates": out / "semantic_candidates.json",
        "source_semantic_model": out / "source_semantic_model.json",
        "template_skeleton": out / "template_skeleton.docx",
        "template_skeleton_map": out / "template_skeleton_map.json",
        "render_plan": out / "render_plan.json",
        "formatted_docx": out / "formatted.docx",
        "rebuild_result": out / "rebuild_result.json",
        "template_parity_report": out / "template_parity_report.json",
        "template_parity_report_html": out / "template_parity_report.html",
        "preview_dir": out / "preview",
        "pdf_gate_result": out / "pdf_gate_result.json",
        "phase110_pdf_gate_report": out / "phase110_pdf_gate_report.json",
        "phase110_pipeline_summary": out / PHASE110_PIPELINE_SUMMARY_NAME,
        "phase110_acceptance_report": out / "phase110_acceptance_report.json",
    }


def phase110_pipeline_status(parity_status: str, pdf_status: str | None) -> str:
    statuses = [parity_status]
    if pdf_status:
        statuses.append(pdf_status)
    if "BLOCKING" in statuses:
        return "BLOCKING"
    if "WARNING" in statuses:
        return "WARNING"
    return "PASS"


def _call_pdf_converter(
    converter: PdfConverter,
    formatted_docx: Path,
    *,
    output_dir: Path,
    prefer_word: bool,
) -> PdfPreviewResult:
    try:
        return converter(formatted_docx, output_dir=output_dir, prefer_word=prefer_word)
    except TypeError as exc:
        if "prefer_word" not in str(exc):
            raise
        return converter(formatted_docx, output_dir=output_dir)


def _phase110_summary(
    *,
    task_id: str,
    paths: dict[str, Path],
    model_summary: dict[str, Any],
    model_metadata: dict[str, Any] | None = None,
    rebuild_result: RebuildResult,
    parity: TemplateParityReport,
    pdf_preview: PdfPreviewResult | None,
    pdf_gate: Phase110PdfGateResult | None,
) -> dict[str, Any]:
    status = phase110_pipeline_status(parity.status, pdf_gate.status if pdf_gate else None)
    deliverable = status in {"PASS", "WARNING"}
    summary: dict[str, Any] = {
        "task_id": task_id,
        "mode": PHASE110_PIPELINE_MODE,
        "status": status,
        "deliverable": deliverable,
        "delivery_status": "deliverable" if deliverable else "not_deliverable",
        "delivery_message": _delivery_message(status),
        "formatted_docx": str(paths["formatted_docx"]),
        "template_skeleton": str(paths["template_skeleton"]),
        "template_parity_report": str(paths["template_parity_report"]),
        "template_parity_report_html": str(paths["template_parity_report_html"]),
        "phase110_pipeline_summary": str(paths["phase110_pipeline_summary"]),
        "pdf_gate_result": str(paths["pdf_gate_result"]) if pdf_preview is not None else None,
        "phase110_pdf_gate_report": str(paths["phase110_pdf_gate_report"]) if pdf_gate is not None else None,
        "preview_pdf": pdf_preview.pdf_path if pdf_preview is not None else None,
        "formatted_pdf": pdf_preview.pdf_path if pdf_preview is not None else None,
        "pdf_ok": pdf_preview.ok if pdf_preview is not None else None,
        "pdf_export_ok": pdf_preview.ok if pdf_preview is not None else None,
        "pdf_gate_status": pdf_gate.status if pdf_gate is not None else None,
        "pdf_gate_warning_count": pdf_gate.summary.get("warning_count", 0) if pdf_gate is not None else None,
        "pdf_gate_blocking_count": pdf_gate.summary.get("blocking_count", 0) if pdf_gate is not None else None,
        "chapter_count": model_summary.get("chapter_count", 0),
        "section_node_count": model_summary.get("section_node_count", 0),
        "empty_section_node_count": model_summary.get("empty_section_node_count", 0),
        "section_content_warning_count": model_summary.get("section_content_warning_count", 0),
        "section_content_scope_counts": model_summary.get("section_content_scope_counts", {}),
        "section_content_judgment_status_counts": model_summary.get("section_content_judgment_status_counts", {}),
        "object_count": model_summary.get("object_count", 0),
        "risky_object_count": model_summary.get("risky_object_count", 0),
        "risky_object_policy_status": model_summary.get("risky_object_policy_status"),
        "risky_object_policy_action": model_summary.get("risky_object_policy_action"),
        "risky_object_counts": model_summary.get("risky_object_counts", {}),
        "skipped_risky_objects": rebuild_result.summary.get("skipped_risky_objects", {}),
        "note_comment_parts_merged": rebuild_result.summary.get("note_comment_parts_merged", {}),
        "reference_anchor_policy": rebuild_result.summary.get("reference_anchor_policy", {}),
        "list_numbering_policy": rebuild_result.summary.get("list_numbering_policy", {}),
        "list_numbering_paragraph_count": model_summary.get("list_numbering_paragraph_count", 0),
        "list_numbering_num_ids": model_summary.get("list_numbering_num_ids", []),
        "list_numbering_role_counts": model_summary.get("list_numbering_role_counts", {}),
        "caption_reference_policy": _caption_reference_summary_policy((model_metadata or {}).get("caption_reference_policy", {})),
        "caption_field_policy": rebuild_result.summary.get("caption_field_policy", {}),
        "figure_caption_label_count": model_summary.get("figure_caption_label_count", 0),
        "table_caption_label_count": model_summary.get("table_caption_label_count", 0),
        "body_figure_reference_count": model_summary.get("body_figure_reference_count", 0),
        "body_table_reference_count": model_summary.get("body_table_reference_count", 0),
        "caption_sequence_field_count": model_summary.get("caption_sequence_field_count", 0),
        "unresolved_caption_reference_count": model_summary.get("unresolved_caption_reference_count", 0),
        "objects_migrated": rebuild_result.summary.get("objects_migrated", {}),
        "source_package_parts_copied": rebuild_result.summary.get("source_package_parts_copied", 0),
        "source_sidecar_relationships_copied": rebuild_result.summary.get("source_sidecar_relationships_copied", 0),
        "source_package_part_remap_count": len(rebuild_result.summary.get("source_package_part_remap", {}) or {}),
        "source_package_part_relationship_remap_count": sum(
            len(item or {})
            for item in (rebuild_result.summary.get("source_package_part_relationship_remap", {}) or {}).values()
            if isinstance(item, dict)
        ),
        "parity_blocking_count": parity.summary.get("blocking_count", 0),
        "parity_warning_count": parity.summary.get("warning_count", 0),
        "blocking_count": int(parity.summary.get("blocking_count", 0))
        + int(pdf_gate.summary.get("blocking_count", 0) if pdf_gate is not None else 0),
        "warning_count": int(parity.summary.get("warning_count", 0))
        + int(pdf_gate.summary.get("warning_count", 0) if pdf_gate is not None else 0),
        "cover_source_transfer": next((item for item in parity.checks if item.get("check_id") == "cover_source_transfer"), None),
        "section_content_coverage": next((item for item in parity.checks if item.get("check_id") == "source_section_content_coverage"), None),
        "section_content_assignment": next((item for item in parity.checks if item.get("check_id") == "source_section_content_assignment"), None),
        "risky_object_policy": next((item for item in parity.checks if item.get("check_id") == "source_risky_object_policy"), None),
        "list_numbering_parity": next((item for item in parity.checks if item.get("check_id") == "source_list_numbering_policy"), None),
        "caption_reference_parity": next((item for item in parity.checks if item.get("check_id") == "source_caption_reference_policy"), None),
        "phase110": {
            "rebuild_status": rebuild_result.status,
            "rebuild_deliverable": rebuild_result.deliverable,
            "parity_status": parity.status,
            "pdf_gate_status": pdf_gate.status if pdf_gate else None,
            "artifact_count": len([value for value in paths.values() if value is not None]),
            "acceptance_report": str(paths["phase110_acceptance_report"]),
        },
    }
    return summary


def _delivery_message(status: str) -> str:
    if status == "PASS":
        return "可交付：Phase110 模板骨架重建未发现阻断问题"
    if status == "WARNING":
        return "可交付但需关注：Phase110 模板骨架重建存在警告项"
    return "不可交付：Phase110 模板骨架重建存在阻断问题"


def _caption_reference_summary_policy(policy: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(policy, dict) or not policy:
        return {}
    return {
        "status": policy.get("status"),
        "figure_caption_label_count": policy.get("figure_caption_label_count", 0),
        "table_caption_label_count": policy.get("table_caption_label_count", 0),
        "body_figure_reference_count": policy.get("body_figure_reference_count", 0),
        "body_table_reference_count": policy.get("body_table_reference_count", 0),
        "body_figure_reference_label_count": policy.get("body_figure_reference_label_count", 0),
        "body_table_reference_label_count": policy.get("body_table_reference_label_count", 0),
        "caption_sequence_field_count": policy.get("caption_sequence_field_count", 0),
        "caption_sequence_paragraph_count": policy.get("caption_sequence_paragraph_count", 0),
        "unresolved_caption_reference_count": policy.get("unresolved_caption_reference_count", 0),
        "figure_caption_labels": list(policy.get("figure_caption_labels") or [])[:100],
        "table_caption_labels": list(policy.get("table_caption_labels") or [])[:100],
        "body_figure_reference_labels": list(policy.get("body_figure_reference_labels") or [])[:100],
        "body_table_reference_labels": list(policy.get("body_table_reference_labels") or [])[:100],
        "unresolved_figure_reference_labels": list(policy.get("unresolved_figure_reference_labels") or [])[:100],
        "unresolved_table_reference_labels": list(policy.get("unresolved_table_reference_labels") or [])[:100],
    }
