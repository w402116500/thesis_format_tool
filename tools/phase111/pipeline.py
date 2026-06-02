"""Phase111 end-to-end experimental pipeline service."""

from __future__ import annotations

import json
import re
import shutil
import uuid
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from .ai_package_generator import Phase111AiPackageGenerator, Phase111AiPackageGeneratorOptions
from .cover_mapper import Phase111CoverMapper
from .cover_mapping_generator import Phase111CoverMappingGenerator, Phase111CoverMappingGeneratorOptions
from .extractor import Phase111Extractor
from .field_refresher import Phase111FieldRefreshOptions, Phase111FieldRefresher
from .package import create_task_workspace
from .qa import Phase111RepairExecutor, Phase111StructuralQaChecker
from .renderer import Phase111Renderer
from .schemas import Phase111RepairPlan, RepairAction
from .source_front import Phase111SourceFrontMatterExtractor
from .template_analyzer import Phase111TemplateAnalyzer
from .visual_qa import Phase111VisualQaChecker, Phase111VisualQaOptions


@dataclass(frozen=True)
class Phase111PipelineResult:
    status: str
    task_id: str
    output_dir: str
    summary: dict[str, Any]
    artifacts: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def run_phase111_pipeline(
    *,
    source_docx: str | Path,
    template_docx: str | Path,
    output_dir: str | Path,
    task_id: str | None = None,
    refresh_fields: bool = False,
    export_pdf: bool = True,
    prefer_word_pdf: bool = True,
    visual_qa: bool = True,
    ai_mode: str = "deterministic_fallback",
    collect_vision_evidence: bool = False,
    render_extraction_pages: bool = True,
    cover_strategy: str = "reference_cover_ai_mapped",
    cover_mapping_mode: str = "deterministic_fallback",
    max_repair_rounds: int = 0,
    gemini_visual_qa: bool = False,
    progress_callback: Any | None = None,
) -> Phase111PipelineResult:
    """Run the Phase111 experimental chain and write latest-output.json."""

    def _progress(
        message: str,
        progress: int,
        stage: str,
        *,
        level: str = "info",
        detail: str | None = None,
        artifact_path: str | Path | None = None,
    ) -> None:
        if progress_callback is None:
            return
        progress_callback(
            {
                "message": message,
                "progress": progress,
                "stage": stage,
                "level": level,
                "detail": detail,
                "artifact_path": str(artifact_path) if artifact_path is not None else None,
            }
        )

    task_id = task_id or f"phase111_{uuid.uuid4().hex}"
    workspace = create_task_workspace(output_dir, task_id=task_id)
    _progress("Phase111 工作区已创建", 12, "profiling_template", artifact_path=workspace.root)
    inputs = workspace.inputs
    source_copy = inputs / "source.docx"
    template_copy = inputs / "template.docx"
    shutil.copyfile(source_docx, source_copy)
    shutil.copyfile(template_docx, template_copy)

    _progress("正在抽取源论文文本、图片、表格和公式资源", 18, "analyzing_thesis", artifact_path=workspace.source_extracted)
    source_extract = Phase111Extractor().extract_docx(
        source_copy,
        workspace.source_extracted,
        document_id="source",
        convert_pdf=collect_vision_evidence,
        render_pages=collect_vision_evidence and render_extraction_pages,
        prefer_word=prefer_word_pdf,
    )
    _progress("源论文抽取完成", 25, "analyzing_thesis", detail=f"paragraphs={source_extract.summary.get('paragraph_count', 0)}")
    _progress("正在抽取参考模板并建立模板画像", 30, "profiling_template", artifact_path=workspace.template_extracted)
    template_extract = Phase111Extractor().extract_docx(
        template_copy,
        workspace.template_extracted,
        document_id="template",
        convert_pdf=collect_vision_evidence,
        render_pages=collect_vision_evidence and render_extraction_pages,
        prefer_word=prefer_word_pdf,
    )
    template_profile = Phase111TemplateAnalyzer().analyze(template_copy, workspace.template_extracted)
    _progress("模板画像已生成", 36, "profiling_template", artifact_path=workspace.template_extracted / "template_profile.json")
    source_front = Phase111SourceFrontMatterExtractor().extract(
        source_docx=source_copy,
        source_raw_text_json=source_extract.artifacts["docx_raw_text"],
        output_dir=workspace.source_extracted,
    )
    template_profile_path = workspace.template_extracted / "template_profile.json"
    profile_payload = json.loads(template_profile_path.read_text(encoding="utf-8"))
    content_overrides = _merge_content_overrides(
        _header_footer_content_overrides(source_copy, template_copy),
        _front_matter_date_overrides(source_extract, template_extract),
    )
    if content_overrides.get("text_replacements"):
        profile_payload["content_overrides"] = {
            **(profile_payload.get("content_overrides") if isinstance(profile_payload.get("content_overrides"), dict) else {}),
            **content_overrides,
        }
        template_profile_path.write_text(json.dumps(profile_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    cover_mapping_path = workspace.template_extracted / "cover_mapping.json"
    cover_result_path = workspace.template_extracted / "cover_mapping_result.json"
    cover_result: dict[str, Any] = {"status": "SKIP", "summary": {"reason": "cover_strategy_disabled"}}
    mapped_cover = workspace.template_extracted / "reference_cover_mapped.docx"
    reference_front = Path(str((profile_payload.get("front_template") or {}).get("path") or ""))
    cover_mapping_generation: dict[str, Any] = {"status": "SKIP", "mode": cover_mapping_mode, "mapping_source": "none"}
    if cover_strategy == "reference_cover_ai_mapped" and reference_front.is_file():
        _progress("正在生成封面字段映射", 42, "planning", detail=f"mode={cover_mapping_mode}")
        deterministic_cover_mapping = _default_cover_mapping(source_extract, template_extract)
        cover_mapping_generation = Phase111CoverMappingGenerator().generate(
            source_extract=source_extract,
            template_extract=template_extract,
            deterministic_mapping=deterministic_cover_mapping,
            output_json=cover_mapping_path,
            prompt_json=workspace.ai / "prompts" / "cover_mapping_request.json",
            response_json=workspace.ai / "responses" / "cover_mapping_ai_response.json",
            options=Phase111CoverMappingGeneratorOptions(mode=cover_mapping_mode),
        )
        cover_result = Phase111CoverMapper().apply(
            reference_front_docx=reference_front,
            mapping_json=cover_mapping_path,
            output_docx=mapped_cover,
            out_json=cover_result_path,
        )
        _progress("封面字段映射处理完成", 46, "planning", detail=str(cover_result.get("status") or "UNKNOWN"), artifact_path=cover_result_path)
    use_mapped_cover = cover_result.get("status") in {"PASS", "WARN"} and Path(str(cover_result.get("output_docx") or "")).is_file()
    if use_mapped_cover:
        profile_payload["front_template"] = {
            **(profile_payload.get("front_template") if isinstance(profile_payload.get("front_template"), dict) else {}),
            "mode": "reference_cover_ai_mapped",
            "path": str(cover_result["output_docx"]),
            "source": "template_docx",
            "cover_mapping": str(cover_mapping_path),
            "cover_mapping_result": str(cover_result_path),
            "preserve": True,
        }
        template_profile_path.write_text(json.dumps(profile_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    elif Path(str(source_front.get("front_matter_docx") or "")).is_file():
        profile_payload["front_template"] = {
            **(profile_payload.get("front_template") if isinstance(profile_payload.get("front_template"), dict) else {}),
            "mode": "source_before_cn_abstract",
            "path": str(source_front["front_matter_docx"]),
            "source": "source_docx",
            "fallback_reason": "reference_cover_mapping_unavailable_or_failed",
            "preserve": True,
        }
        template_profile_path.write_text(json.dumps(profile_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    ai_result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=source_extract.artifacts["docx_raw_text"],
        template_profile_json=template_profile_path,
        output_dir=workspace.normalized_md,
        source_extracted_dir=workspace.source_extracted,
        template_extracted_dir=workspace.template_extracted,
        prompt_dir=workspace.ai / "prompts",
        response_dir=workspace.ai / "responses",
        options=Phase111AiPackageGeneratorOptions(mode=ai_mode, allow_fallback_on_ai_failure=(ai_mode == "gemini")),
    )
    _progress(
        "规范化 Markdown 包已生成",
        58,
        "planning",
        detail=f"status={ai_result.get('status')}; mode={ai_mode}",
        artifact_path=workspace.normalized_md,
    )
    if ai_result.get("status") != "PASS":
        return _finish_failed_package_pipeline(
            workspace=workspace,
            output_dir=Path(output_dir),
            task_id=task_id,
            ai_result=ai_result,
            profile_payload=profile_payload,
            cover_mapping_path=cover_mapping_path,
            cover_mapping_generation=cover_mapping_generation,
            cover_result=cover_result,
            cover_result_path=cover_result_path,
            source_extract=source_extract,
            template_extract=template_extract,
            ai_mode=ai_mode,
            collect_vision_evidence=collect_vision_evidence,
            cover_strategy=cover_strategy,
            cover_mapping_mode=cover_mapping_mode,
            max_repair_rounds=max_repair_rounds,
            gemini_visual_qa=gemini_visual_qa,
            progress_callback=_progress,
        )
    max_rounds = max(1, int(max_repair_rounds or 0) + 1)
    rounds: list[dict[str, Any]] = []
    repair_results: list[dict[str, Any]] = []
    final_docx = workspace.root / "formatted.docx"
    final_pdf = None
    formatted_docx = workspace.render_rounds / "round_1" / "formatted.docx"
    render_result: dict[str, Any] = {}
    field_result: dict[str, Any] = {}
    structural_qa: dict[str, Any] = {}
    visual_result: dict[str, Any] = {"status": "SKIP", "summary": {"blocking_count": 0, "warning_count": 0}}
    final_round_dir = workspace.render_rounds / "round_1"

    for round_index in range(1, max_rounds + 1):
        round_dir = workspace.render_rounds / f"round_{round_index}"
        round_dir.mkdir(parents=True, exist_ok=True)
        formatted_docx = round_dir / "formatted.docx"
        round_base = min(60 + (round_index - 1) * 8, 76)
        _progress(f"正在渲染 DOCX（第 {round_index} 轮）", round_base, "applying", artifact_path=round_dir)
        render_result = Phase111Renderer().render(
            package_dir=workspace.normalized_md,
            template_profile_json=template_profile_path,
            output_docx=formatted_docx,
        )
        _progress(f"DOCX 渲染完成（第 {round_index} 轮）", round_base + 3, "applying", detail=str(render_result.get("status") or "UNKNOWN"), artifact_path=formatted_docx)
        _progress(f"正在刷新域并导出 PDF（第 {round_index} 轮）", round_base + 5, "applying", artifact_path=formatted_docx)
        field_result = Phase111FieldRefresher().refresh_and_export(
            formatted_docx,
            round_dir,
            options=Phase111FieldRefreshOptions(
                refresh_fields=refresh_fields,
                export_pdf=export_pdf,
                prefer_word_pdf=prefer_word_pdf,
            ),
        )
        pdf_export = field_result.get("pdf_export") if isinstance(field_result.get("pdf_export"), dict) else {}
        _progress(
            f"PDF 导出完成（第 {round_index} 轮）",
            round_base + 7,
            "applying",
            detail=f"provider={pdf_export.get('provider') or 'none'}; status={field_result.get('status')}",
            artifact_path=(field_result.get("summary") or {}).get("pdf_path"),
        )
        _progress(f"正在执行结构 QA（第 {round_index} 轮）", round_base + 9, "verifying", artifact_path=round_dir / "structural_qa.json")
        structural_qa = Phase111StructuralQaChecker().check(
            package_dir=workspace.normalized_md,
            formatted_docx=formatted_docx,
            template_profile_json=template_profile_path,
            field_refresh_result_json=round_dir / "field_refresh_result.json",
            out_json=round_dir / "structural_qa.json",
        )
        _progress(
            f"结构 QA 完成（第 {round_index} 轮）",
            round_base + 11,
            "verifying",
            detail=str(structural_qa.get("status") or "UNKNOWN"),
            artifact_path=round_dir / "structural_qa.json",
        )

        shutil.copyfile(formatted_docx, final_docx)
        pdf_path = (field_result.get("summary") or {}).get("pdf_path")
        final_pdf = None
        if pdf_path and Path(str(pdf_path)).is_file():
            final_pdf = workspace.root / "formatted.pdf"
            shutil.copyfile(str(pdf_path), final_pdf)
        visual_result = Phase111VisualQaChecker().check(
            formatted_docx=final_docx,
            formatted_pdf=final_pdf,
            source_docx=source_copy,
            output_dir=round_dir / "visual_qa",
            options=Phase111VisualQaOptions(enabled=visual_qa, prefer_word_pdf=prefer_word_pdf, gemini_enabled=gemini_visual_qa),
        )
        _progress(
            f"视觉 QA 完成（第 {round_index} 轮）",
            round_base + 13,
            "verifying",
            detail=str(visual_result.get("status") or "UNKNOWN"),
            artifact_path=round_dir / "visual_qa" / "visual_qa.json",
        )
        round_record = {
            "round": round_index,
            "dir": str(round_dir),
            "formatted_docx": str(formatted_docx),
            "render_result": str(round_dir / "render_result.json"),
            "field_refresh_result": str(round_dir / "field_refresh_result.json"),
            "structural_qa": str(round_dir / "structural_qa.json"),
            "visual_qa": str(round_dir / "visual_qa" / "visual_qa.json"),
            "render_status": render_result.get("status"),
            "field_refresh_status": field_result.get("status"),
            "structural_qa_status": structural_qa.get("status"),
            "visual_qa_status": visual_result.get("status"),
        }
        rounds.append(round_record)
        final_round_dir = round_dir
        if structural_qa.get("status") == "PASS" and visual_result.get("status") == "PASS":
            break
        if round_index >= max_rounds:
            break
        _progress(f"正在根据 QA 问题生成修复计划（第 {round_index} 轮）", round_base + 14, "planning")
        repair_plan = _deterministic_repair_plan(round_index, structural_qa, visual_result)
        repair_plan_path = round_dir / "repair_plan.json"
        repair_plan.write_json(repair_plan_path)
        repair_result = Phase111RepairExecutor().apply(
            repair_plan_json=repair_plan_path,
            package_dir=workspace.normalized_md,
            template_profile_json=template_profile_path,
            out_json=round_dir / "repair_execution.json",
        )
        repair_results.append(repair_result)
        round_record["repair_plan"] = str(repair_plan_path)
        round_record["repair_plan_source"] = "deterministic_qa_issue_mapping"
        round_record["repair_execution"] = str(round_dir / "repair_execution.json")
        round_record["repair_status"] = repair_result.get("status")
        round_record["repair_applied_count"] = (repair_result.get("summary") or {}).get("applied_count", 0)
        _progress(
            f"修复执行完成（第 {round_index} 轮）",
            round_base + 15,
            "applying",
            detail=f"applied={(repair_result.get('summary') or {}).get('applied_count', 0)}",
            artifact_path=round_dir / "repair_execution.json",
        )
        if (repair_result.get("summary") or {}).get("applied_count", 0) <= 0:
            break

    package_summary = ai_result.get("summary") if isinstance(ai_result.get("summary"), dict) else {}
    official_gate_status = "PASS" if structural_qa.get("status") == "PASS" and ai_result.get("status") == "PASS" and visual_result.get("status") == "PASS" else "WARN"
    if visual_result.get("status") == "SKIP":
        official_gate_status = "VISUAL_QA_SKIPPED"
    status = "PASS" if official_gate_status == "PASS" else "WARN"
    if visual_result.get("status") == "FAIL":
        status = "FAIL"
        official_gate_status = "FAIL"
    content_lock_path = workspace.normalized_md / "content_lock_report.json"
    structure_index_path = workspace.normalized_md / "structure_index.json"
    front_section_evidence = _front_section_evidence(
        workspace=workspace,
        manifest_path=workspace.normalized_md / "manifest.json",
        profile_payload=profile_payload,
        render_result=render_result,
    )
    front_section_evidence_path = workspace.root / "front_section_evidence.json"
    front_section_evidence_path.write_text(json.dumps(front_section_evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    field_summary = field_result.get("summary") if isinstance(field_result.get("summary"), dict) else {}
    pdf_export = field_result.get("pdf_export") if isinstance(field_result.get("pdf_export"), dict) else {}
    pdf_attempts = pdf_export.get("attempts") if isinstance(pdf_export.get("attempts"), list) else []
    artifacts = {
        "workspace": workspace.to_dict(),
        "source_extraction_result": str(workspace.source_extracted / "extraction_result.json"),
        "source_front_matter_result": str(workspace.source_extracted / "source_front_matter_result.json"),
        "cover_mapping": str(cover_mapping_path) if cover_mapping_path.is_file() else None,
        "cover_mapping_generation": cover_mapping_generation,
        "cover_mapping_result": str(cover_result_path) if cover_result_path.is_file() else None,
        "template_extraction_result": str(workspace.template_extracted / "extraction_result.json"),
        "template_profile": str(workspace.template_extracted / "template_profile.json"),
        "front_matter_template": str((profile_payload.get("front_template") or {}).get("path")),
        "normalized_md": str(workspace.normalized_md),
        "ai_package_result": str(workspace.normalized_md / "ai_package_result.json"),
        "content_lock_report": str(content_lock_path) if content_lock_path.is_file() else None,
        "structure_index": str(structure_index_path) if structure_index_path.is_file() else None,
        "front_section_evidence": str(front_section_evidence_path),
        "formatted_docx": str(final_docx),
        "formatted_pdf": str(final_pdf) if final_pdf else None,
        "round_formatted_docx": str(formatted_docx),
        "render_result": str(final_round_dir / "render_result.json"),
        "field_refresh_result": str(final_round_dir / "field_refresh_result.json"),
        "structural_qa": str(final_round_dir / "structural_qa.json"),
        "visual_qa": str(final_round_dir / "visual_qa" / "visual_qa.json"),
        "rounds": rounds,
    }
    summary = {
        "status": status,
        "official_gate_status": official_gate_status,
        "visual_qa_required_for_pass": True,
        "task_id": task_id,
        "package_validation_status": ai_result.get("status"),
        "content_lock_status": package_summary.get("content_lock_status"),
        "content_lock_source_status": package_summary.get("content_lock_source_status"),
        "content_lock_fallback_used": package_summary.get("content_lock_fallback_used"),
        "content_lock_issue_count": package_summary.get("content_lock_issue_count"),
        "structure_index_status": package_summary.get("structure_index_status"),
        "structure_heading_count": package_summary.get("structure_heading_count"),
        "structure_index_recorded": structure_index_path.is_file(),
        "render_status": render_result.get("status"),
        "field_refresh_status": field_result.get("status"),
        "structural_qa_status": structural_qa.get("status"),
        "visual_qa_status": visual_result.get("status"),
        "structural_blocking_count": (structural_qa.get("summary") or {}).get("blocking_count", 0),
        "structural_warning_count": (structural_qa.get("summary") or {}).get("warning_count", 0),
        "visual_blocking_count": (visual_result.get("summary") or {}).get("blocking_count", 0),
        "visual_warning_count": (visual_result.get("summary") or {}).get("warning_count", 0),
        "formatted_page_count": (visual_result.get("summary") or {}).get("formatted_page_count", 0),
        "source_page_count": (visual_result.get("summary") or {}).get("source_page_count", 0),
        "chapter_count": (render_result.get("summary") or {}).get("chapter_count", 0),
        "front_slot_count": (((profile_payload.get("front_slot_profile") or {}).get("summary") or {}).get("slot_count", 0)),
        "front_slot_roles": (((profile_payload.get("front_slot_profile") or {}).get("summary") or {}).get("detected_roles", [])),
        "front_slot_cover_detected": (((profile_payload.get("front_slot_profile") or {}).get("summary") or {}).get("cover_detected", False)),
        "front_slot_toc_detected": (((profile_payload.get("front_slot_profile") or {}).get("summary") or {}).get("toc_detected", False)),
        "toc_static_entry_count": (render_result.get("summary") or {}).get("toc_static_entry_count", 0),
        "toc_static_pageref_count": (render_result.get("summary") or {}).get("toc_static_pageref_count", 0),
        "toc_bookmark_target_count": (render_result.get("summary") or {}).get("toc_bookmark_target_count", 0),
        "toc_page_materialization_status": (field_result.get("summary") or {}).get("toc_page_materialization_status"),
        "toc_page_materialization_changed": (field_result.get("summary") or {}).get("toc_page_materialization_changed", False),
        "toc_page_materialization_updated_count": (field_result.get("summary") or {}).get("toc_page_materialization_updated_count", 0),
        "toc_page_materialization_unresolved_count": (field_result.get("summary") or {}).get("toc_page_materialization_unresolved_count", 0),
        "front_slot_boundary_pass": (structural_qa.get("summary") or {}).get("front_slot_boundary_pass", False),
        "front_slot_roles_rendered": (structural_qa.get("summary") or {}).get("front_slot_roles_rendered", []),
        "front_slot_missing_roles": (structural_qa.get("summary") or {}).get("front_slot_missing_roles", []),
        "front_matter_boundary_policy": (render_result.get("summary") or {}).get("front_matter_boundary_policy"),
        "after_cn_abstract_boundary_policy": (render_result.get("summary") or {}).get("after_cn_abstract_boundary_policy"),
        "after_en_abstract_boundary_policy": (render_result.get("summary") or {}).get("after_en_abstract_boundary_policy"),
        "body_start_break_policy": (render_result.get("summary") or {}).get("body_start_break_policy"),
        "between_chapters_boundary_policy": (render_result.get("summary") or {}).get("between_chapters_boundary_policy"),
        "reference_start_break_policy": (render_result.get("summary") or {}).get("reference_start_break_policy"),
        "table_count": (render_result.get("summary") or {}).get("table_count", 0),
        "image_count": (render_result.get("summary") or {}).get("image_count", 0),
        "equation_count": (render_result.get("summary") or {}).get("equation_count", 0),
        "pdf_export_ok": (field_result.get("summary") or {}).get("pdf_export_ok", False),
        "pdf_export_provider": pdf_export.get("provider"),
        "pdf_export_attempts": [str(item.get("provider") or "") for item in pdf_attempts if isinstance(item, dict)],
        "pdf_export_message": pdf_export.get("message"),
        "pdf_path": field_summary.get("pdf_path"),
        "ai_mode": ai_mode,
        "vision_evidence_collected": collect_vision_evidence,
        "source_extraction_pdf_page_count": source_extract.summary.get("pdf_page_count", 0),
        "template_extraction_pdf_page_count": template_extract.summary.get("pdf_page_count", 0),
        "cover_strategy": cover_strategy,
        "cover_mapping_status": cover_result.get("status"),
        "cover_mapping_mode": cover_mapping_mode,
        "cover_mapping_generation_status": cover_mapping_generation.get("status"),
        "cover_mapping_source": cover_mapping_generation.get("mapping_source"),
        "cover_mapping_ai_status": cover_mapping_generation.get("ai_status"),
        "front_template_mode": (profile_payload.get("front_template") or {}).get("mode"),
        "front_section_evidence_status": front_section_evidence.get("status"),
        "front_section_evidence_recorded": True,
        "front_section_policy_source": front_section_evidence.get("section_policy_source"),
        "front_section_donor_modes": front_section_evidence.get("donor_modes"),
        "repair_loop_enabled": max_repair_rounds > 0,
        "repair_plan_source": "deterministic_qa_issue_mapping",
        "gemini_repair_plan_enabled": False,
        "repair_rounds_requested": int(max_repair_rounds or 0),
        "render_round_count": len(rounds),
        "repair_execution_count": len(repair_results),
        "repair_applied_count": sum(int((item.get("summary") or {}).get("applied_count", 0) or 0) for item in repair_results),
        "gemini_visual_qa_enabled": gemini_visual_qa,
        "gemini_visual_qa_status": (((visual_result.get("artifacts") or {}).get("gemini_visual_qa") or {}).get("status")),
    }
    result = Phase111PipelineResult(status=status, task_id=task_id, output_dir=str(workspace.root), summary=summary, artifacts=artifacts)
    pipeline_summary = _write_pipeline_result(result, Path(output_dir))
    _progress("Phase111 总结和 latest-output 已写入", 88, "reporting", artifact_path=pipeline_summary)
    return result


def _front_section_evidence(
    *,
    workspace: Any,
    manifest_path: Path,
    profile_payload: dict[str, Any],
    render_result: dict[str, Any],
) -> dict[str, Any]:
    manifest_payload = _read_json_path(manifest_path)
    section_policy = manifest_payload.get("section_policy") if isinstance(manifest_payload.get("section_policy"), dict) else {}
    front_slot_profile = profile_payload.get("front_slot_profile") if isinstance(profile_payload.get("front_slot_profile"), dict) else {}
    section_profiles = profile_payload.get("section_profiles") if isinstance(profile_payload.get("section_profiles"), dict) else {}
    render_summary = render_result.get("summary") if isinstance(render_result.get("summary"), dict) else {}
    donor_modes = {
        "cover": "reference_cover_ai_mapped_or_source_front_docx",
        "abstract_cn": "template_style_boundary_only",
        "abstract_en": "template_style_boundary_only",
        "toc": "template_style_boundary_only+word_toc_field",
        "body": str(((section_policy.get("body") if isinstance(section_policy.get("body"), dict) else {}) or {}).get("header_footer_donor") or "template_first_chapter_section"),
    }
    return {
        "schema_version": "phase111_front_section_evidence.v1",
        "status": "PASS",
        "task_dir": str(workspace.root),
        "section_policy_source": "manifest.section_policy",
        "section_policy": section_policy,
        "front_template": profile_payload.get("front_template") if isinstance(profile_payload.get("front_template"), dict) else {},
        "front_slot_summary": front_slot_profile.get("summary") if isinstance(front_slot_profile.get("summary"), dict) else {},
        "section_profile_anchors": {
            key: value.get("anchors") if isinstance(value, dict) and isinstance(value.get("anchors"), dict) else {}
            for key, value in section_profiles.items()
            if isinstance(value, dict)
        },
        "donor_modes": donor_modes,
        "render_boundary_policy": {
            "front_matter": render_summary.get("front_matter_boundary_policy"),
            "after_cn_abstract": render_summary.get("after_cn_abstract_boundary_policy"),
            "after_en_abstract": render_summary.get("after_en_abstract_boundary_policy"),
            "body_start": render_summary.get("body_start_break_policy"),
            "between_chapters": render_summary.get("between_chapters_boundary_policy"),
            "references": render_summary.get("reference_start_break_policy"),
        },
        "notes": [
            "Abstract and TOC sections inherit template styles and boundary policy; relationship donor rewrite remains body-owned.",
            "Body header/footer/numbering donor is recorded separately from front-matter style inheritance.",
        ],
    }


def _write_pipeline_result(result: Phase111PipelineResult, output_dir: Path) -> Path:
    pipeline_summary = Path(result.output_dir) / "phase111_pipeline_summary.json"
    pipeline_summary.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    latest = output_dir / "latest-output.json"
    latest.parent.mkdir(parents=True, exist_ok=True)
    latest.write_text(json.dumps({**result.to_dict(), "pipeline_summary": str(pipeline_summary)}, ensure_ascii=False, indent=2), encoding="utf-8")
    return pipeline_summary


def _package_blocking_issue_summary(ai_result: dict[str, Any]) -> list[dict[str, Any]]:
    validation = _read_json_path(ai_result.get("package_validation"))
    issues = validation.get("issues") if isinstance(validation.get("issues"), list) else []
    blocking: list[dict[str, Any]] = []
    for issue in issues:
        if not isinstance(issue, dict) or str(issue.get("severity") or "") != "blocking":
            continue
        blocking.append({"code": issue.get("code"), "path": issue.get("path"), "message": issue.get("message")})
    return blocking


def _finish_failed_package_pipeline(
    *,
    workspace: Any,
    output_dir: Path,
    task_id: str,
    ai_result: dict[str, Any],
    profile_payload: dict[str, Any],
    cover_mapping_path: Path,
    cover_mapping_generation: dict[str, Any],
    cover_result: dict[str, Any],
    cover_result_path: Path,
    source_extract: Any,
    template_extract: Any,
    ai_mode: str,
    collect_vision_evidence: bool,
    cover_strategy: str,
    cover_mapping_mode: str,
    max_repair_rounds: int,
    gemini_visual_qa: bool,
    progress_callback: Any,
) -> Phase111PipelineResult:
    content_lock_path = workspace.normalized_md / "content_lock_report.json"
    structure_index_path = workspace.normalized_md / "structure_index.json"
    validation_path = workspace.normalized_md / "package_validation.json"
    blocking_issues = _package_blocking_issue_summary(ai_result)
    issue_detail = "; ".join(
        f"{item.get('code') or 'blocking'}:{item.get('path') or ''}".rstrip(":")
        for item in blocking_issues[:5]
    )
    progress_callback(
        "规范化 Markdown 包验证失败，已停止渲染",
        60,
        "planning",
        level="error",
        detail=issue_detail or "package_validation_failed",
        artifact_path=validation_path if validation_path.is_file() else workspace.normalized_md,
    )

    front_section_evidence = {
        "schema_version": "phase111_front_section_evidence.v1",
        "status": "SKIP",
        "reason": "package_validation_failed_before_render",
        "front_template": profile_payload.get("front_template") if isinstance(profile_payload.get("front_template"), dict) else {},
        "donor_modes": {},
    }
    front_section_evidence_path = workspace.root / "front_section_evidence.json"
    front_section_evidence_path.write_text(json.dumps(front_section_evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    artifacts = {
        "workspace": workspace.to_dict(),
        "source_extraction_result": str(workspace.source_extracted / "extraction_result.json"),
        "source_front_matter_result": str(workspace.source_extracted / "source_front_matter_result.json"),
        "cover_mapping": str(cover_mapping_path) if cover_mapping_path.is_file() else None,
        "cover_mapping_generation": cover_mapping_generation,
        "cover_mapping_result": str(cover_result_path) if cover_result_path.is_file() else None,
        "template_extraction_result": str(workspace.template_extracted / "extraction_result.json"),
        "template_profile": str(workspace.template_extracted / "template_profile.json"),
        "front_matter_template": str((profile_payload.get("front_template") or {}).get("path")),
        "normalized_md": str(workspace.normalized_md),
        "ai_package_result": str(workspace.normalized_md / "ai_package_result.json"),
        "package_validation": str(validation_path) if validation_path.is_file() else None,
        "content_lock_report": str(content_lock_path) if content_lock_path.is_file() else None,
        "structure_index": str(structure_index_path) if structure_index_path.is_file() else None,
        "front_section_evidence": str(front_section_evidence_path),
        "formatted_docx": None,
        "formatted_pdf": None,
        "round_formatted_docx": None,
        "render_result": None,
        "field_refresh_result": None,
        "structural_qa": None,
        "visual_qa": None,
        "rounds": [],
    }
    package_summary = ai_result.get("summary") if isinstance(ai_result.get("summary"), dict) else {}
    summary = {
        "status": "FAIL",
        "official_gate_status": "FAIL",
        "failure_stage": "package_validation",
        "failure_reason": "normalized_markdown_package_validation_failed",
        "package_blocking_issues": blocking_issues,
        "package_blocking_issue_count": len(blocking_issues),
        "visual_qa_required_for_pass": True,
        "task_id": task_id,
        "package_validation_status": ai_result.get("status"),
        "content_lock_status": package_summary.get("content_lock_status"),
        "content_lock_source_status": package_summary.get("content_lock_source_status"),
        "content_lock_fallback_used": package_summary.get("content_lock_fallback_used"),
        "content_lock_issue_count": package_summary.get("content_lock_issue_count"),
        "structure_index_status": package_summary.get("structure_index_status"),
        "structure_heading_count": package_summary.get("structure_heading_count"),
        "structure_index_recorded": structure_index_path.is_file(),
        "render_status": "SKIP",
        "field_refresh_status": "SKIP",
        "structural_qa_status": "SKIP",
        "visual_qa_status": "SKIP",
        "structural_blocking_count": 0,
        "structural_warning_count": 0,
        "visual_blocking_count": 0,
        "visual_warning_count": 0,
        "formatted_page_count": 0,
        "source_page_count": 0,
        "chapter_count": 0,
        "front_slot_count": (((profile_payload.get("front_slot_profile") or {}).get("summary") or {}).get("slot_count", 0)),
        "front_slot_roles": (((profile_payload.get("front_slot_profile") or {}).get("summary") or {}).get("detected_roles", [])),
        "front_slot_cover_detected": (((profile_payload.get("front_slot_profile") or {}).get("summary") or {}).get("cover_detected", False)),
        "front_slot_toc_detected": (((profile_payload.get("front_slot_profile") or {}).get("summary") or {}).get("toc_detected", False)),
        "toc_static_entry_count": 0,
        "toc_static_pageref_count": 0,
        "toc_bookmark_target_count": 0,
        "toc_page_materialization_status": "SKIP",
        "toc_page_materialization_changed": False,
        "toc_page_materialization_updated_count": 0,
        "toc_page_materialization_unresolved_count": 0,
        "front_slot_boundary_pass": False,
        "front_slot_roles_rendered": [],
        "front_slot_missing_roles": [],
        "front_matter_boundary_policy": None,
        "after_cn_abstract_boundary_policy": None,
        "after_en_abstract_boundary_policy": None,
        "body_start_break_policy": None,
        "between_chapters_boundary_policy": None,
        "reference_start_break_policy": None,
        "table_count": 0,
        "image_count": 0,
        "equation_count": 0,
        "pdf_export_ok": False,
        "pdf_export_provider": None,
        "pdf_export_attempts": [],
        "pdf_export_message": None,
        "pdf_path": None,
        "ai_mode": ai_mode,
        "vision_evidence_collected": collect_vision_evidence,
        "source_extraction_pdf_page_count": source_extract.summary.get("pdf_page_count", 0),
        "template_extraction_pdf_page_count": template_extract.summary.get("pdf_page_count", 0),
        "cover_strategy": cover_strategy,
        "cover_mapping_status": cover_result.get("status"),
        "cover_mapping_mode": cover_mapping_mode,
        "cover_mapping_generation_status": cover_mapping_generation.get("status"),
        "cover_mapping_source": cover_mapping_generation.get("mapping_source"),
        "cover_mapping_ai_status": cover_mapping_generation.get("ai_status"),
        "front_template_mode": (profile_payload.get("front_template") or {}).get("mode"),
        "front_section_evidence_status": "SKIP",
        "front_section_evidence_recorded": True,
        "front_section_policy_source": "not_applied_package_failed",
        "front_section_donor_modes": {},
        "repair_loop_enabled": max_repair_rounds > 0,
        "repair_plan_source": "deterministic_qa_issue_mapping",
        "gemini_repair_plan_enabled": False,
        "repair_rounds_requested": int(max_repair_rounds or 0),
        "render_round_count": 0,
        "repair_execution_count": 0,
        "repair_applied_count": 0,
        "gemini_visual_qa_enabled": gemini_visual_qa,
        "gemini_visual_qa_status": "SKIP",
    }
    result = Phase111PipelineResult(status="FAIL", task_id=task_id, output_dir=str(workspace.root), summary=summary, artifacts=artifacts)
    pipeline_summary = _write_pipeline_result(result, output_dir)
    progress_callback("Phase111 总结和 latest-output 已写入", 88, "reporting", artifact_path=pipeline_summary)
    return result


def _deterministic_repair_plan(round_index: int, structural_qa: dict[str, Any], visual_qa: dict[str, Any]) -> Phase111RepairPlan:
    """Build a conservative repair plan from repairable QA issues.

    This first RP7 loop intentionally avoids content or object edits.  It only
    targets the existing Phase111 repair whitelist and uses issue-provided
    suggested targets where possible.
    """

    repairs: list[RepairAction] = []
    seen: set[tuple[str, str]] = set()
    for issue in [*(structural_qa.get("issues") or []), *(visual_qa.get("issues") or [])]:
        if not isinstance(issue, dict) or not issue.get("repairable"):
            continue
        target = str(issue.get("suggested_target") or "")
        action_value = _repair_action_for_issue(str(issue.get("code") or ""), target)
        if action_value is None:
            continue
        action, value = action_value
        key = (target, action)
        if key in seen:
            continue
        seen.add(key)
        repairs.append(
            RepairAction(
                issue=str(issue.get("message") or issue.get("code") or "Phase111 QA repair"),
                target=target,
                action=action,
                value=value,
                severity=str(issue.get("severity") or "warning"),
                reason="deterministic_phase111_repair_loop",
            )
        )
    return Phase111RepairPlan(round=round_index, repairs=repairs)


def _repair_action_for_issue(code: str, target: str) -> tuple[str, Any] | None:
    if not target or target.startswith(("content", "body_text", "title_text", "abstract_text")):
        return None
    if code == "front_slot_render_missing" or target == "section_policy.front_slots":
        return "set", {
            "mode": "template_profile_order",
            "render_expected_roles": True,
            "boundary_policy": "page_or_section_break_between_slots",
            "repair_hint": "rebuild front slots from template_profile.front_slot_profile without editing thesis text",
        }
    if code == "front_slot_boundary_order_invalid" or target == "pagination_policy.front_matter":
        return "set", "page_break"
    if code in {"field_refresh_updatefields_missing", "updatefields_missing"} or target == "word_field_refresh_options.update_fields":
        return "set", True
    if code in {"toc_field_missing", "dirty_field_missing"} or target in {"toc.render_mode", "toc_policy.render_mode"}:
        return "set", "word_toc_field"
    if code == "body_section_break_missing" or target == "section_policy.body.start_break":
        return "set", "section_break_next_page"
    if code == "heading_missing" or target == "heading_style_profile":
        return "set", {"repair_hint": "use_markdown_heading_styles"}
    if code in {"section_reference_unresolved", "section_reference_part_missing"} or target == "section_policy.body.header_footer_donor":
        return "set", "template_first_chapter_section"
    if target.startswith(("pagination_policy", "table_policy", "section_policy", "toc", "toc_policy")):
        return "set", True
    return None


def _default_cover_mapping(source_extract: Any, template_extract: Any) -> dict[str, Any]:
    """Build a deterministic first-pass cover mapping.

    This is a safe bootstrap before the Gemini cover mapper in RP4 is expanded:
    match exact source/template title-like fields where possible and let
    `Phase111CoverMapper` preserve formatting.  It does not invent or translate
    fields.
    """

    source_raw = _read_json_path((source_extract.artifacts or {}).get("docx_raw_text"))
    template_raw = _read_json_path((template_extract.artifacts or {}).get("docx_raw_text"))
    source_fields = _cover_source_fields(source_raw)
    source_title = str((source_fields.get("title_cn") or {}).get("value") or "")
    template_title = _cover_title_text(template_raw)
    template_english_title = _cover_english_title_text(template_raw)
    forbidden = []
    if template_title:
        forbidden.append(template_title)
    if template_english_title:
        forbidden.append(template_english_title)
    forbidden.extend(["模板演示", "ExampleFramework", "Template Demo"])
    return {
        "schema_version": "phase111_cover_mapping.v1",
        "strategy": "use_reference_cover" if source_title and template_title else "use_source_cover",
        "confidence": 0.7 if source_title and template_title else 0.0,
        "decision": {
            "reference_has_cover": bool(template_title),
            "source_has_cover": bool(source_title),
            "fallback_strategy": "use_source_cover_if_mapping_invalid",
        },
        "source_fields": source_fields,
        "reference_slots": [
            item for item in [
                {
                "slot_id": "title_cn",
                "slot_type": "title",
                "slot_location": "paragraph",
                "label": "中文题目",
                "current_text": template_title,
                "replacement_source_field": "title_cn",
                "replace_mode": "paragraph_text",
                "required": True,
                "confidence": 0.7,
                } if source_title and template_title else None,
                {
                "slot_id": "title_en",
                "slot_type": "title",
                "slot_location": "paragraph",
                "label": "英文题目",
                "current_text": template_english_title,
                "replacement_source_field": "title_en",
                "replace_mode": "paragraph_text",
                "required": False,
                "confidence": 0.6,
                } if source_fields.get("title_en") and template_english_title else None,
                *[
                    {
                        "slot_id": field_name,
                        "slot_type": "metadata",
                        "slot_location": "table_cell",
                        "label": label,
                        "current_text": "",
                        "replacement_source_field": field_name,
                        "replace_mode": "table_cell_text",
                        "required": False,
                        "confidence": 0.7,
                    }
                    for field_name, label in [
                        ("college", "学    院"),
                        ("major_class", "专    业"),
                        ("major_class", "班    级"),
                        ("student_id", "学    号"),
                        ("student_name", "学生姓名"),
                        ("advisor", "指导教师"),
                        ("date", "完成日期"),
                    ]
                    if source_fields.get(field_name)
                ],
            ] if item is not None
        ],
        "safety_checks": {
            "forbidden_text_after_replace": [item for item in forbidden if item],
            "required_text_after_replace": [str(field.get("value") or "") for field in source_fields.values() if str(field.get("value") or "")],
        },
        "notes": ["deterministic bootstrap mapping; Gemini cover mapping can replace this artifact later"],
    }


def _read_json_path(path: Any) -> dict[str, Any]:
    if not path:
        return {}
    p = Path(str(path))
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _header_footer_content_overrides(source_docx: str | Path, template_docx: str | Path) -> dict[str, Any]:
    """Create safe text overrides for template header/footer identity strings.

    The formatted thesis uses the reference document's layout, but identity
    strings such as institution name and document type are source content.  The
    values here are copied only when they are present verbatim in source
    header/footer/body evidence; no name or document type is invented.
    """

    source_parts = _docx_identity_text_evidence(source_docx)
    template_parts = _docx_identity_text_evidence(template_docx)
    source_school = _extract_school_name_from_parts(source_parts)
    template_school = _extract_school_name_from_parts(template_parts)
    source_doc_type = _extract_document_type_from_parts(source_parts)
    template_doc_type = _extract_document_type_from_parts(template_parts)
    source_header = _identity_header_line(source_parts, source_school, source_doc_type)
    template_header = _identity_header_line(template_parts, template_school, template_doc_type)

    replacements: list[dict[str, Any]] = []

    def add(old: str, new: str, reason: str) -> None:
        old = str(old or "").strip()
        new = str(new or "").strip()
        if not old or not new or old == new:
            return
        if any(item["old_text"] == old and item["new_text"] == new for item in replacements):
            return
        replacements.append({"old_text": old, "new_text": new, "reason": reason})

    add(template_header, source_header, "source_header_footer_identity")
    add(template_school, source_school, "source_institution_name")
    add(template_doc_type, source_doc_type, "source_document_type")
    if source_doc_type == "毕业论文（设计）":
        add("毕业设计（论文）", source_doc_type, "source_document_type_variant")

    replacements.sort(key=lambda item: len(str(item.get("old_text") or "")), reverse=True)
    return {
        "source": "source_header_footer_identity",
        "text_replacements": replacements,
        "evidence": {
            "source_school_present": bool(source_school),
            "template_school_present": bool(template_school),
            "source_document_type_present": bool(source_doc_type),
            "template_document_type_present": bool(template_doc_type),
            "source_header_present": bool(source_header),
            "template_header_present": bool(template_header),
        },
    }


def _front_matter_date_overrides(source_extract: Any, template_extract: Any) -> dict[str, Any]:
    source_raw = _read_json_path((source_extract.artifacts or {}).get("docx_raw_text"))
    template_raw = _read_json_path((template_extract.artifacts or {}).get("docx_raw_text"))
    source_fields = _cover_source_fields(source_raw)
    source_date = str((source_fields.get("date") or {}).get("value") or "").strip()
    if not source_date:
        return {"source": "source_cover_date", "text_replacements": [], "evidence": {"source_date_present": False}}
    template_dates = _template_front_matter_dates(template_raw)
    replacements = [
        {"old_text": item, "new_text": source_date, "reason": "source_cover_date"}
        for item in template_dates
        if item and item != source_date
    ]
    return {
        "source": "source_cover_date",
        "text_replacements": replacements,
        "evidence": {
            "source_date_present": True,
            "source_date": source_date,
            "template_date_count": len(template_dates),
        },
    }


def _template_front_matter_dates(raw: dict[str, Any]) -> list[str]:
    dates: list[str] = []
    items = raw.get("items", []) if isinstance(raw.get("items"), list) else []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("role_hint") == "cn_abstract_title":
            break
        text = str(item.get("text") or "")
        for match in re.findall(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日", text):
            normalized = re.sub(r"\s+", " ", match).strip()
            if normalized not in dates:
                dates.append(normalized)
        for match in re.findall(r"[二〇零一二三四五六七八九十]{4}\s*年\s*[一二三四五六七八九十]{1,2}\s*月(?:\s*[一二三四五六七八九十]{1,3}\s*日)?", text):
            normalized = re.sub(r"\s+", "", match).strip()
            if normalized not in dates:
                dates.append(normalized)
    return dates


def _merge_content_overrides(*overrides: dict[str, Any]) -> dict[str, Any]:
    replacements: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {}
    for payload in overrides:
        if not isinstance(payload, dict):
            continue
        for item in payload.get("text_replacements", []) if isinstance(payload.get("text_replacements"), list) else []:
            if not isinstance(item, dict):
                continue
            old_text = str(item.get("old_text") or "").strip()
            new_text = str(item.get("new_text") or "").strip()
            if not old_text or not new_text or old_text == new_text:
                continue
            if any(existing.get("old_text") == old_text and existing.get("new_text") == new_text for existing in replacements):
                continue
            replacements.append(item)
        if isinstance(payload.get("evidence"), dict):
            evidence.update(payload["evidence"])
    replacements.sort(key=lambda item: len(str(item.get("old_text") or "")), reverse=True)
    return {"source": "source_identity_and_front_matter_fields", "text_replacements": replacements, "evidence": evidence}


def _docx_identity_text_evidence(docx_path: str | Path) -> list[dict[str, str]]:
    path = Path(docx_path)
    result: list[dict[str, str]] = []
    if not path.is_file():
        return result
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = sorted(zf.namelist())
            priority_names = [
                name
                for name in names
                if re.fullmatch(r"word/(header|footer)\d*\.xml", name)
            ]
            if "word/document.xml" in names:
                priority_names.append("word/document.xml")
            for name in priority_names:
                try:
                    root = etree.fromstring(zf.read(name))
                except Exception:
                    continue
                text = "".join(root.xpath(".//w:t/text()", namespaces={"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}))
                text = re.sub(r"\s+", "", text)
                if text:
                    result.append({"part": name, "text": text[:2000]})
    except Exception:
        return result
    return result


def _extract_school_name(text: str) -> str:
    compact = re.sub(r"\s+", "", str(text or ""))
    matches = re.findall(r"[\u4e00-\u9fff]{2,30}(?:大学|学院|学校)", compact)
    if not matches:
        return ""
    # Prefer the shortest plausible institution token, e.g. avoid swallowing
    # surrounding declaration text before "学院".
    matches = sorted(set(matches), key=lambda item: (len(item), item))
    for item in matches:
        if 4 <= len(item) <= 16:
            return item
    return matches[0]


def _extract_school_name_from_parts(parts: list[dict[str, str]]) -> str:
    header_footer = [item for item in parts if re.fullmatch(r"word/(header|footer)\d*\.xml", str(item.get("part") or ""))]
    for group in [header_footer, parts]:
        for item in group:
            found = _extract_school_name(str(item.get("text") or ""))
            if found:
                return found
    return ""


def _extract_document_type(text: str) -> str:
    compact = re.sub(r"\s+", "", str(text or ""))
    for pattern in ["本科毕业设计（论文）", "毕业论文（设计）", "毕业设计（论文）", "毕业论文", "毕业设计"]:
        if pattern in compact:
            return pattern
    return ""


def _extract_document_type_from_parts(parts: list[dict[str, str]]) -> str:
    header_footer = [item for item in parts if re.fullmatch(r"word/(header|footer)\d*\.xml", str(item.get("part") or ""))]
    for group in [header_footer, parts]:
        for item in group:
            found = _extract_document_type(str(item.get("text") or ""))
            if found:
                return found
    return ""


def _identity_header_line(parts: list[dict[str, str]], school: str, document_type: str) -> str:
    if not school or not document_type:
        return ""
    for item in parts:
        text = str(item.get("text") or "")
        if school in text and document_type in text:
            start = max(0, text.find(school))
            end = text.find(document_type, start) + len(document_type)
            return text[start:end]
    return ""


def _cover_title_text(raw: dict[str, Any]) -> str:
    fields = _cover_source_fields(raw)
    if fields.get("title_cn"):
        return str(fields["title_cn"].get("value") or "")
    candidates: list[tuple[int, str]] = []
    for item in raw.get("items", []) if isinstance(raw.get("items"), list) else []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role_hint") or "")
        text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        if not text:
            continue
        if role == "cn_abstract_title" or re.fullmatch(r"摘\s*要|Abstract|目\s*录", text, flags=re.IGNORECASE):
            break
        combined_title = _title_from_combined_cover_text(text)
        if combined_title:
            candidates.append((100, combined_title))
            continue
        score = _cover_title_score(text)
        if score > 0:
            candidates.append((score, text))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _cover_english_title_text(raw: dict[str, Any]) -> str:
    fields = _cover_source_fields(raw)
    if fields.get("title_en"):
        return str(fields["title_en"].get("value") or "")
    for item in raw.get("items", []) if isinstance(raw.get("items"), list) else []:
        if not isinstance(item, dict):
            continue
        text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        if not text:
            continue
        if str(item.get("role_hint") or "") == "cn_abstract_title" or re.fullmatch(r"摘\s*要|Abstract|目\s*录", text, flags=re.IGNORECASE):
            break
        compact = re.sub(r"\s+", "", text)
        letters = re.findall(r"[A-Za-z]", compact)
        if letters and len(letters) >= max(6, int(len(compact) * 0.45)) and re.search(r"\b(Design|Implementation|System|Based|Research|Analysis)\b", text, flags=re.IGNORECASE) and _cover_title_score(text) > 0:
            return text
    return ""


def _title_from_combined_cover_text(text: str) -> str:
    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    if not normalized:
        return ""
    patterns = [
        r"毕业论文（设计）\s*(?P<title>.+?)\s*学\s*院\s*[：:]",
        r"毕业论文\s*(?P<title>.+?)\s*学\s*院\s*[：:]",
        r"Graduation\s+Thesis\s*\(Project\)\s*(?P<title>.+?)\s*School\s*[：:]",
    ]
    for pattern in patterns:
        match = re.search(pattern, normalized, flags=re.IGNORECASE)
        if match:
            return match.group("title").strip(" ：:")
    return ""


def _cover_source_fields(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    fields: dict[str, dict[str, Any]] = {}
    items = raw.get("items", []) if isinstance(raw.get("items"), list) else []
    paragraph_title_candidates: list[tuple[int, str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("role_hint") == "cn_abstract_title":
            break
        if item.get("type") == "table":
            rows = item.get("rows") if isinstance(item.get("rows"), list) else []
            parsed = _fields_from_cover_rows(rows)
            for key, value in parsed.items():
                if value.get("value") and key not in fields:
                    fields[key] = value
            continue
        text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        if not text:
            continue
        combined_title = _title_from_combined_cover_text(text)
        if combined_title:
            paragraph_title_candidates.append((100, combined_title, "source cover combined paragraph"))
            continue
        score = _cover_title_score(text)
        if score > 0:
            paragraph_title_candidates.append((score, text, "source cover paragraph"))
    if "title_cn" not in fields:
        cn_candidates = [
            (score, text, evidence)
            for score, text, evidence in paragraph_title_candidates
            if _looks_like_chinese_title(text)
        ]
        if cn_candidates:
            score, text, evidence = sorted(cn_candidates, key=lambda item: item[0], reverse=True)[0]
            fields["title_cn"] = {"value": text, "confidence": 0.75 if score < 100 else 0.85, "evidence": evidence}
    if "title_en" not in fields:
        en_candidates = [
            (score, text, evidence)
            for score, text, evidence in paragraph_title_candidates
            if _looks_like_english_title(text)
        ]
        if en_candidates:
            score, text, evidence = sorted(en_candidates, key=lambda item: item[0], reverse=True)[0]
            fields["title_en"] = {"value": text, "confidence": 0.7 if score < 100 else 0.8, "evidence": evidence}
    return fields


def _fields_from_cover_rows(rows: list[Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    title_candidates: list[str] = []
    expanded_rows: list[list[str]] = []
    for row in rows:
        cells = [str(cell or "").strip() for cell in row] if isinstance(row, list) else []
        non_empty = [cell for cell in cells if cell]
        if len(non_empty) == 1 and "\n" in non_empty[0]:
            expanded_rows.extend([[line.strip()] for line in non_empty[0].splitlines() if line.strip()])
        else:
            expanded_rows.append(cells)
    for cells in expanded_rows:
        non_empty = [cell for cell in cells if cell]
        if len(non_empty) == 1:
            text = non_empty[0]
            if _looks_like_cover_date(text):
                result.setdefault("date", {"value": text, "confidence": 0.75, "evidence": "source cover table date row"})
                continue
            if not _is_cover_form_title(text):
                title_candidates.append(text)
            continue
        label_values = _label_values_from_cells(cells)
        for field_name, value in label_values.items():
            result.setdefault(field_name, {"value": value, "confidence": 0.75, "evidence": "source cover table"})
    title_cn = next((item for item in title_candidates if _looks_like_chinese_title(item)), "")
    title_en = next((item for item in title_candidates if _looks_like_english_title(item)), "")
    if title_cn:
        result.setdefault("title_cn", {"value": title_cn, "confidence": 0.85, "evidence": "source cover table title row"})
    if title_en:
        result.setdefault("title_en", {"value": title_en, "confidence": 0.8, "evidence": "source cover table title row"})
    return result


def _label_values_from_cells(cells: list[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    label_map = [
        ("college", ["学院", "School"]),
        ("major_class", ["专业班级", "专业", "班级", "MajorandClass", "Major"]),
        ("student_id", ["学号", "StudentID", "StudentIDNo"]),
        ("student_name", ["学生姓名", "姓名", "StudentName"]),
        ("advisor", ["指导教师", "Advisor", "Supervisor"]),
        ("date", ["完成日期", "日期", "Date"]),
    ]
    for index, cell in enumerate(cells):
        compact = re.sub(r"[\s:：]", "", cell)
        if not compact:
            continue
        for field_name, markers in label_map:
            if any(marker.lower() in compact.lower() for marker in markers):
                value = _next_cover_value(cells, index + 1)
                if value:
                    fields[field_name] = value
                break
    return fields


def _next_cover_value(cells: list[str], start: int) -> str:
    label_cells = {
        "学院",
        "专业",
        "专业班级",
        "班级",
        "学号",
        "学生姓名",
        "姓名",
        "指导教师",
        "导师职称",
        "完成日期",
        "日期",
        "school",
        "major",
        "majorandclass",
        "class",
        "studentid",
        "studentidno",
        "studentname",
        "advisor",
        "supervisor",
        "date",
    }
    for cell in cells[start:]:
        text = str(cell or "").strip()
        compact = re.sub(r"[\s:：]", "", text)
        if not compact:
            continue
        if compact in {":", "："}:
            continue
        if compact.lower() in label_cells:
            continue
        return text
    return ""


def _is_cover_form_title(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    return bool(re.fullmatch(r"(毕业论文（设计）|毕业论文|毕业设计|GraduationThesis\(Project\)|GraduationThesis\s*\(Project\))", compact, flags=re.IGNORECASE))


def _looks_like_chinese_title(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    return bool(re.search(r"[\u4e00-\u9fff]", compact) and _cover_title_score(text) > 0 and len(compact) >= 8)


def _looks_like_english_title(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    if not compact:
        return False
    if re.search(r"[\u4e00-\u9fff]", compact):
        return False
    letters = re.findall(r"[A-Za-z]", compact)
    return bool(letters and len(letters) >= max(6, int(len(compact) * 0.45)))


def _looks_like_cover_date(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    return bool(re.fullmatch(r"[二〇零一二三四五六七八九十\d]{4}年[一二三四五六七八九十\d]{1,2}月", compact))


def _cover_title_score(text: str) -> int:
    compact = re.sub(r"\s+", "", text)
    if not compact or len(compact) < 8:
        return 0
    lower = text.lower()
    metadata_markers = [
        "学院：",
        "学院:",
        "专业",
        "班级",
        "学号",
        "学生姓名",
        "指导教师",
        "完成日期",
        "本人签名",
    ]
    title_markers = [
        "设计与实现",
        "系统",
        "研究",
        "分析",
        "design and implementation",
        "based on",
    ]
    score = 0
    score += sum(30 for marker in title_markers if marker in lower or marker in text)
    score -= sum(25 for marker in metadata_markers if marker in text)
    if re.search(r"毕业论文|毕业设计|本科毕业", text):
        score -= 20
    if 12 <= len(compact) <= 80:
        score += 20
    elif len(compact) > 120:
        score -= 35
    if re.search(r"[：:]{2,}|： ：", text):
        score -= 20
    if re.search(r"(—|-)$", compact):
        score += 5
    return score
