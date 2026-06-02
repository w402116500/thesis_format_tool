"""Internal CLI for development, tests, batch checks, and issue reproduction.

The desktop GUI remains the product entry point. This module intentionally
exposes only developer-facing commands that produce structured artifacts without
printing thesis full text, prompts, API keys, or raw OOXML.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


if __package__ in {None, ""}:  # pragma: no cover - script-path execution support
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.app.models import CreateTaskRequest, WorkflowOptions
from tools.app.task_service import TaskService
from tools.core.format_applier import ApplyResult, FormatApplier
from tools.core.format_planner import FormatPlan
from tools.core.format_verifier import FormatVerifier
from tools.core.global_format_scan import GlobalFormatScanner
from tools.core.human_review import HumanReviewGate, ReviewDecision
from tools.core.ooxml_package import OoxmlPackage
from tools.core.patch_builder import PatchBuilder, PatchSet
from tools.core.position_indexer import DocumentPositionIndex, PositionIndexer
from tools.core.template_profile import TemplateProfile, TemplateProfiler
from tools.core.thesis_analyzer import ThesisAnalyzer, ThesisStructure
from tools.db.database import initialize_database
from tools.rebuild.caption_reference_corpus_audit import CaptionReferenceCorpusAuditor
from tools.rebuild.object_package_corpus_audit import ObjectPackageCorpusAuditor
from tools.rebuild.openxml_inventory import OpenXmlInventoryScanner
from tools.rebuild.phase110_acceptance import Phase110AcceptanceBuilder
from tools.rebuild.render_planner import RenderPlanner, RenderPlan
from tools.rebuild.semantic_candidate_extractor import SemanticCandidateExtractor
from tools.rebuild.skeleton_builder import TemplateSkeletonBuilder
from tools.rebuild.skeleton_filler import SkeletonFiller
from tools.rebuild.template_parity import TemplateParityChecker
from tools.rebuild.template_profile_extractor import TemplateProfileExtractor
from tools.rebuild.phase110_pipeline import phase110_pipeline_status, run_phase110_pipeline
from tools.phase111.pipeline import run_phase111_pipeline


def _print_result(kind: str, **payload: Any) -> None:
    print(f"{kind} " + json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _cmd_format_extract(args: argparse.Namespace) -> int:
    profile = TemplateProfiler().extract(args.template, args.out)
    _print_result(
        "FORMAT_EXTRACT_OK",
        output=str(args.out),
        style_count=profile.summary.get("style_count", 0),
        template_hash=profile.template_hash,
    )
    return 0


def _cmd_format_scan(args: argparse.Namespace) -> int:
    scan = GlobalFormatScanner().scan(args.input, args.out)
    _print_result(
        "FORMAT_SCAN_OK",
        output=str(args.out),
        defined_style_count=scan.coverage.get("defined_style_count", 0),
        used_style_count=scan.coverage.get("used_style_count", 0),
        paragraph_count=scan.coverage.get("paragraph_count", 0),
        direct_format_paragraph_property_kinds=scan.coverage.get("direct_format_paragraph_property_kinds", 0),
        direct_format_run_property_kinds=scan.coverage.get("direct_format_run_property_kinds", 0),
    )
    return 0


def _cmd_format_analyze(args: argparse.Namespace) -> int:
    structure = ThesisAnalyzer().analyze(args.input, args.out)
    _print_result(
        "FORMAT_ANALYZE_OK",
        output=str(args.out),
        paragraph_count=structure.summary.get("paragraph_count", 0),
        object_count=structure.summary.get("object_count", 0),
    )
    return 0


def _cmd_format_index(args: argparse.Namespace) -> int:
    structure = ThesisStructure.read_json(args.structure)
    index = PositionIndexer().build(structure, document_id=args.document_id, out_json=args.out)
    _print_result(
        "FORMAT_INDEX_OK",
        output=str(args.out),
        position_count=index.summary.get("position_count", len(index.positions)),
    )
    return 0


def _cmd_format_plan(args: argparse.Namespace) -> int:
    profile = TemplateProfile.read_json(args.profile)
    structure = ThesisStructure.read_json(args.structure)
    position_index = DocumentPositionIndex.read_json(args.positions)
    plan = TaskService(db=initialize_database(args.db)).plan_format(
        args.task_id,
        profile=profile,
        structure=structure,
        position_index=position_index,
        output_path=args.out,
        use_llm=args.use_llm,
    ) if args.persist else _plan_without_db(args, profile, structure, position_index)
    _print_result(
        "FORMAT_PLAN_OK",
        output=str(args.out),
        action_count=plan.summary.get("action_count", len(plan.actions)),
        manual_review_count=plan.summary.get("manual_review_count", 0),
    )
    return 0


def _plan_without_db(
    args: argparse.Namespace,
    profile: TemplateProfile,
    structure: ThesisStructure,
    position_index: DocumentPositionIndex,
) -> FormatPlan:
    from tools.agents.format_planning_agent import FormatPlanningAgent

    return FormatPlanningAgent().run(
        task_id=args.task_id,
        profile=profile,
        structure=structure,
        position_index=position_index,
        output_path=args.out,
        use_llm=args.use_llm,
    )


def _cmd_format_build_patches(args: argparse.Namespace) -> int:
    plan = FormatPlan.from_dict(json.loads(Path(args.plan).read_text(encoding="utf-8")))
    position_index = DocumentPositionIndex.read_json(args.positions)
    patch_set = PatchBuilder().build(plan=plan, position_index=position_index, out_json=args.out)
    _print_result(
        "FORMAT_PATCH_OK",
        output=str(args.out),
        executable_patch_count=patch_set.summary.get("executable_patch_count", len(patch_set.patches)),
        record_count=patch_set.summary.get("record_count", len(patch_set.records)),
        skipped_count=patch_set.summary.get("skipped_count", 0),
    )
    return 0


def _cmd_format_approve(args: argparse.Namespace) -> int:
    plan = FormatPlan.from_dict(json.loads(Path(args.plan).read_text(encoding="utf-8")))
    position_index = DocumentPositionIndex.read_json(args.positions)
    gate = HumanReviewGate()
    queue = gate.build_queue(
        task_id=plan.task_id,
        plan=plan,
        text_previews={position.position_id: position.text_preview for position in position_index.positions},
    )
    if args.accept_all:
        decisions = [ReviewDecision(review_id=item.review_id, decision="accept") for item in queue.items]
    else:
        decisions = []
    approved = gate.apply_decisions(plan=plan, queue=queue, decisions=decisions, output_path=args.out)
    _print_result(
        "FORMAT_APPROVE_OK",
        output=str(args.out),
        review_items=len(queue.items),
        accepted=len(decisions),
        action_count=approved.summary.get("action_count", len(approved.actions)),
    )
    return 0


def _cmd_format_apply(args: argparse.Namespace) -> int:
    patch_set = PatchSet.read_json(args.patch_set)
    position_index = DocumentPositionIndex.read_json(args.positions)
    result = FormatApplier().apply(
        input_docx=args.input,
        output_docx=args.output,
        patch_set=patch_set,
        position_index=position_index,
        result_json=args.result_json,
        validate_output=args.validate_output,
    )
    _print_result(
        "FORMAT_APPLY_OK",
        output=str(args.output),
        result_json=str(args.result_json) if args.result_json else None,
        applied=result.summary.get("applied", 0),
        failed=result.summary.get("failed", 0),
        skipped=result.summary.get("skipped", 0),
    )
    return 0 if result.summary.get("failed", 0) == 0 else 2


def _cmd_format_verify(args: argparse.Namespace) -> int:
    profile = TemplateProfile.read_json(args.profile)
    patch_set = PatchSet.read_json(args.patch_set)
    position_index = DocumentPositionIndex.read_json(args.positions) if args.positions else None
    apply_result = _read_apply_result(args.apply_result, fallback_docx=args.input)
    report = FormatVerifier().verify(
        input_docx=args.input,
        formatted_docx=args.formatted,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=apply_result,
        position_index=position_index,
        report_json=args.report_json,
        report_html=args.report_html,
        run_ooxml_validation=args.run_ooxml_validation,
    )
    _print_result(
        "FORMAT_VERIFY_OK",
        status=report.status,
        report_json=str(args.report_json) if args.report_json else None,
        report_html=str(args.report_html) if args.report_html else None,
        warning_count=report.summary.get("warning_count", 0),
        blocking_count=report.summary.get("blocking_count", 0),
    )
    return 0 if report.status in {"PASS", "WARNING"} else 2


def _read_apply_result(path: Path | None, *, fallback_docx: Path) -> ApplyResult:
    if path is None:
        return ApplyResult.noop(input_path=fallback_docx, reason="cli_verify")
    return ApplyResult.read_json(path)


def _cmd_workflow_check(args: argparse.Namespace) -> int:
    service = TaskService(db=initialize_database(args.db))
    if args.phase111:
        result = service.run_workflow(
            CreateTaskRequest(
                template_path=args.template,
                thesis_path=args.input,
                output_dir=args.output_dir,
            ),
            WorkflowOptions(
                auto_fix=True,
                check_only=False,
                review_docx=args.review_docx,
                require_review=False,
                phase111_rebuild=True,
                phase111_ai_mode=args.phase111_ai_mode,
                phase111_cover_mapping_mode=args.phase111_cover_mapping_mode,
                phase111_collect_vision_evidence=not args.phase111_no_vision_evidence,
                phase111_render_extraction_pages=not args.phase111_no_extraction_page_images,
                phase111_gemini_visual_qa=not args.phase111_no_gemini_visual_qa,
                phase111_max_repair_rounds=args.phase111_max_repair_rounds,
                phase111_prefer_word_pdf=not args.no_word_pdf,
                phase111_export_pdf=not args.phase111_no_pdf,
                visual_qa=not args.phase111_no_visual_qa,
                run_ooxml_validation=args.run_ooxml_validation,
            ),
        )
        task_state = service.get_task_state(result.task_id)
        outputs = task_state.outputs if task_state else {}
        _print_result(
            "WORKFLOW_PHASE111_OK",
            task_id=result.task_id,
            status=result.status.value,
            formatted_docx=result.formatted_docx,
            formatted_pdf=outputs.get("formatted_pdf"),
            report_json=result.report_json,
            report_html=result.report_html,
            review_docx=result.review_docx,
            phase111_pipeline_summary=outputs.get("phase111_pipeline_summary"),
            phase111_latest_output=outputs.get("phase111_latest_output"),
            phase111_structural_qa=outputs.get("phase111_structural_qa"),
            phase111_visual_qa=outputs.get("phase111_visual_qa"),
            delivery_manifest=outputs.get("delivery_manifest"),
            latest_output_manifest=outputs.get("latest_output_manifest"),
            message=result.message,
        )
        return 0 if result.status.value == "completed" else 2

    if args.phase110:
        result = service.run_workflow(
            CreateTaskRequest(
                template_path=args.template,
                thesis_path=args.input,
                output_dir=args.output_dir,
            ),
            WorkflowOptions(
                auto_fix=True,
                check_only=False,
                review_docx=args.review_docx,
                require_review=False,
                phase110_rebuild=True,
                phase110_pdf_gate=not args.no_pdf_gate,
                phase110_prefer_word_pdf=not args.no_word_pdf,
                phase110_body_font_size_half_points=args.body_font_size_half_points,
                visual_qa=False,
                run_ooxml_validation=args.run_ooxml_validation,
            ),
        )
        outputs = service.get_task_state(result.task_id).outputs if service.get_task_state(result.task_id) else {}
        _print_result(
            "WORKFLOW_PHASE110_OK",
            task_id=result.task_id,
            status=result.status.value,
            formatted_docx=result.formatted_docx,
            report_json=result.report_json,
            report_html=result.report_html,
            review_docx=result.review_docx,
            preview_pdf=outputs.get("preview_pdf"),
            phase110_acceptance_report=outputs.get("phase110_acceptance_report"),
            phase110_pipeline_summary=outputs.get("phase110_pipeline_summary"),
            delivery_manifest=outputs.get("delivery_manifest"),
            latest_output_manifest=outputs.get("latest_output_manifest"),
            message=result.message,
        )
        return 0 if result.status.value == "completed" else 2

    result = service.run_workflow(
        CreateTaskRequest(
            template_path=args.template,
            thesis_path=args.input,
            output_dir=args.output_dir,
        ),
        WorkflowOptions(
            auto_fix=False,
            check_only=True,
            review_docx=args.review_docx,
            require_review=False,
            use_llm=args.use_llm,
            run_ooxml_validation=args.run_ooxml_validation,
        ),
    )
    _print_result(
        "WORKFLOW_CHECK_OK",
        task_id=result.task_id,
        status=result.status.value,
        report_json=result.report_json,
        report_html=result.report_html,
        review_docx=result.review_docx,
        message=result.message,
    )
    return 0 if result.status.value == "completed" else 2


def _cmd_workflow_rollback(args: argparse.Namespace) -> int:
    service = TaskService(db=initialize_database(args.db))
    result = service.rollback_task(
        args.task_id,
        action_id=args.action_id,
        output_docx=args.output_docx,
        report=not args.no_report,
    )
    _print_result(
        "WORKFLOW_ROLLBACK_OK",
        task_id=result.task_id,
        rolled_back_docx=result.rolled_back_docx,
        rollback_mode=result.rollback_mode,
        reverted_patches=result.reverted_patches,
        report_json=result.report_json,
        report_html=result.report_html,
        comparison_md=result.comparison_md,
        message=result.message,
    )
    return 0 if result.summary.get("failed", 0) == 0 else 2


def _cmd_workflow_regenerate(args: argparse.Namespace) -> int:
    service = TaskService(db=initialize_database(args.db))
    result = service.regenerate_from_history(
        args.task_id,
        output_dir=args.output_dir,
        options=WorkflowOptions(
            auto_fix=not args.check_only,
            check_only=args.check_only,
            review_docx=args.review_docx,
            refresh_fields=args.refresh_fields,
            require_review=False,
            use_llm=args.use_llm,
            run_ooxml_validation=args.run_ooxml_validation,
        ),
    )
    _print_result(
        "WORKFLOW_REGENERATE_OK",
        source_task_id=result.source_task_id,
        new_task_id=result.new_task_id,
        formatted_docx=result.formatted_docx,
        report_json=result.report_json,
        report_html=result.report_html,
        message=result.message,
    )
    return 0 if result.report_json else 2


def _cmd_workflow_preview(args: argparse.Namespace) -> int:
    service = TaskService(db=initialize_database(args.db))
    result = service.generate_pdf_preview(args.task_id)
    _print_result(
        "WORKFLOW_PREVIEW_OK" if result.ok else "WORKFLOW_PREVIEW_SKIPPED",
        task_id=result.task_id,
        source_docx=result.source_docx,
        pdf_path=result.pdf_path,
        skipped=result.skipped,
        message=result.message,
        error_type=result.summary.get("error_type"),
    )
    return 0 if result.ok else (0 if result.skipped else 2)


def _cmd_ooxml_validate(args: argparse.Namespace) -> int:
    result = OoxmlPackage().validate(
        args.target,
        original_docx=args.original,
        auto_repair=args.auto_repair,
        verbose=args.verbose,
    )
    _print_result(
        "OOXML_VALIDATE_OK" if result.ok else "OOXML_VALIDATE_FAIL",
        target=result.target,
        returncode=result.returncode,
        message=result.message[:500],
    )
    return 0 if result.ok else 2


def _cmd_phase110_inventory(args: argparse.Namespace) -> int:
    inventory = OpenXmlInventoryScanner().scan(args.input, document_id=args.document_id, out_json=args.out)
    _print_result(
        "PHASE110_INVENTORY_OK",
        output=str(args.out),
        document_id=inventory.document_id,
        docx_hash=inventory.docx_hash,
        body_child_count=inventory.coverage.get("body_child_count", 0),
        paragraph_count=inventory.coverage.get("paragraph_count", 0),
        table_count=inventory.coverage.get("table_count", 0),
        section_count=inventory.coverage.get("section_count", 0),
        style_count=inventory.coverage.get("style_count", 0),
        relationship_count=inventory.coverage.get("relationship_count", 0),
        header_footer_part_count=inventory.coverage.get("header_footer_part_count", 0),
        media_part_count=inventory.coverage.get("media_part_count", 0),
    )
    return 0


def _cmd_phase110_template_profile(args: argparse.Namespace) -> int:
    profile, style_atlas, slots = TemplateProfileExtractor().extract(
        args.inventory,
        template_document_id=args.document_id,
        profile_out=args.profile_out,
        style_atlas_out=args.style_atlas_out,
        slots_out=args.slots_out,
    )
    _print_result(
        "PHASE110_TEMPLATE_PROFILE_OK",
        profile_out=str(args.profile_out),
        style_atlas_out=str(args.style_atlas_out),
        slots_out=str(args.slots_out),
        document_id=profile.template_document_id,
        slot_count=profile.summary.get("slot_count", 0),
        style_count=style_atlas.summary.get("style_count", 0),
        used_style_count=style_atlas.summary.get("used_style_count", 0),
        section_count=profile.summary.get("section_count", 0),
        header_footer_part_count=profile.summary.get("header_footer_part_count", 0),
        required_slot_count=slots.get("summary", {}).get("required_slot_count", 0),
    )
    return 0


def _cmd_phase110_source_semantics(args: argparse.Namespace) -> int:
    candidates, model = SemanticCandidateExtractor().extract(
        args.inventory,
        source_document_id=args.document_id,
        candidates_out=args.candidates_out,
        model_out=args.model_out,
    )
    _print_result(
        "PHASE110_SOURCE_SEMANTICS_OK",
        candidates_out=str(args.candidates_out),
        model_out=str(args.model_out),
        document_id=model.source_document_id,
        candidate_count=candidates.summary.get("candidate_count", 0),
        chapter_count=model.summary.get("chapter_count", 0),
        section_node_count=model.summary.get("section_node_count", 0),
        empty_section_node_count=model.summary.get("empty_section_node_count", 0),
        section_content_warning_count=model.summary.get("section_content_warning_count", 0),
        object_count=model.summary.get("object_count", 0),
        reference_item_count=model.summary.get("reference_item_count", 0),
        risky_object_count=model.summary.get("risky_object_count", 0),
        risky_object_policy_status=model.summary.get("risky_object_policy_status"),
        low_confidence_count=model.summary.get("low_confidence_count", 0),
    )
    return 0


def _cmd_phase110_skeleton(args: argparse.Namespace) -> int:
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=args.template,
        output_docx=args.output,
        template_profile=args.template_profile,
        template_document_id=args.document_id,
        out_map=args.map_out,
        validate_output=not args.no_validate,
    )
    _print_result(
        "PHASE110_SKELETON_OK",
        output=str(args.output),
        map_out=str(args.map_out),
        document_id=skeleton_map.template_document_id,
        slot_count=len(skeleton_map.slots),
        placeholder_count=skeleton_map.summary.get("placeholder_count", 0),
        skeleton_hash=skeleton_map.skeleton_hash,
        validation_ok=(skeleton_map.summary.get("validation") or {}).get("ok"),
    )
    return 0


def _cmd_phase110_render_plan(args: argparse.Namespace) -> int:
    plan = RenderPlanner().plan(
        source_semantic_model=args.source_model,
        template_profile=args.template_profile,
        skeleton_map=args.skeleton_map,
        task_id=args.task_id,
        out_json=args.out,
    )
    _print_result(
        "PHASE110_RENDER_PLAN_OK",
        output=str(args.out),
        task_id=plan.task_id,
        operation_count=plan.summary.get("operation_count", 0),
        chapter_count=plan.summary.get("chapter_count", 0),
        skeleton_slot_count=plan.summary.get("skeleton_slot_count", 0),
    )
    return 0


def _cmd_phase110_fill_skeleton(args: argparse.Namespace) -> int:
    result = SkeletonFiller().fill(
        skeleton_docx=args.skeleton,
        output_docx=args.output,
        render_plan=args.render_plan,
        source_semantic_model=args.source_model,
        template_profile=args.template_profile,
        result_json=args.result_json,
        validate_output=not args.no_validate,
    )
    _print_result(
        "PHASE110_FILL_SKELETON_OK",
        output=str(args.output),
        result_json=str(args.result_json) if args.result_json else None,
        status=result.status,
        deliverable=result.deliverable,
        body_child_count=result.summary.get("body_child_count", 0),
        render_operation_count=result.summary.get("render_operation_count", 0),
    )
    return 0 if result.deliverable else 2


def _cmd_phase110_template_parity(args: argparse.Namespace) -> int:
    report = TemplateParityChecker().check(
        template_inventory=args.template_inventory,
        source_semantic_model=args.source_model,
        formatted_docx=args.formatted,
        rebuild_result=args.rebuild_result,
        template_profile=args.template_profile,
        report_json=args.report_json,
        report_html=args.report_html,
    )
    _print_result(
        "PHASE110_TEMPLATE_PARITY_OK",
        status=report.status,
        report_json=str(args.report_json) if args.report_json else None,
        report_html=str(args.report_html) if args.report_html else None,
        blocking_count=report.summary.get("blocking_count", 0),
        warning_count=report.summary.get("warning_count", 0),
        check_count=report.summary.get("check_count", 0),
    )
    return 0 if report.status in {"PASS", "WARNING"} else 2


def _cmd_phase110_pipeline(args: argparse.Namespace) -> int:
    result = run_phase110_pipeline(
        template_docx=args.template,
        source_docx=args.input,
        output_dir=args.output_dir,
        task_id=args.task_id,
        validate_skeleton=not args.no_validate_skeleton,
        validate_fill=not args.no_validate_fill,
        run_pdf=not args.no_pdf,
        prefer_word_pdf=not args.no_word_pdf,
        body_font_size_half_points=args.body_font_size_half_points,
    )
    _print_result("PHASE110_PIPELINE_OK", **result.summary)
    return 0 if result.status in {"PASS", "WARNING"} else 2


def _cmd_phase110_caption_corpus_audit(args: argparse.Namespace) -> int:
    report = CaptionReferenceCorpusAuditor().audit(args.input, report_json=args.report)
    summary = dict(report.summary)
    summary.pop("status", None)
    _print_result(
        "PHASE110_CAPTION_CORPUS_AUDIT_OK",
        report=str(args.report) if args.report else None,
        status=report.status,
        **summary,
    )
    return 0 if report.status in {"PASS", "WARNING"} else 2


def _cmd_phase110_object_package_corpus_audit(args: argparse.Namespace) -> int:
    report = ObjectPackageCorpusAuditor().audit(args.input, report_json=args.report)
    summary = dict(report.summary)
    summary.pop("status", None)
    _print_result(
        "PHASE110_OBJECT_PACKAGE_CORPUS_AUDIT_OK",
        report=str(args.report) if args.report else None,
        status=report.status,
        **summary,
    )
    return 0 if report.status in {"PASS", "WARNING"} else 2


def _cmd_phase110_acceptance(args: argparse.Namespace) -> int:
    report = Phase110AcceptanceBuilder().build(
        pipeline_dirs=args.pipeline_dir,
        pipeline_summaries=args.pipeline_summary,
        caption_corpus_reports=args.caption_corpus_report,
        object_package_corpus_reports=args.object_package_corpus_report,
        corpus_qa_reports=args.corpus_qa_report,
        output_json=args.report,
        require_pdf_gate=args.require_pdf_gate,
    )
    summary = dict(report.summary)
    summary.pop("status", None)
    summary.pop("deliverable", None)
    _print_result(
        "PHASE110_ACCEPTANCE_OK",
        report=str(args.report) if args.report else None,
        status=report.status,
        deliverable=report.deliverable,
        **summary,
    )
    return 0 if report.status in {"PASS", "WARNING"} else 2


def _cmd_phase111_pipeline(args: argparse.Namespace) -> int:
    result = run_phase111_pipeline(
        source_docx=args.input,
        template_docx=args.template,
        output_dir=args.output_dir,
        task_id=args.task_id,
        refresh_fields=args.refresh_fields,
        export_pdf=not args.no_pdf,
        prefer_word_pdf=not args.no_word_pdf,
        visual_qa=not args.no_visual_qa,
        ai_mode=args.ai_mode,
        collect_vision_evidence=args.collect_vision_evidence,
        render_extraction_pages=not args.no_extraction_page_images,
        cover_strategy=args.cover_strategy,
        cover_mapping_mode=args.cover_mapping_mode,
        max_repair_rounds=args.max_repair_rounds,
        gemini_visual_qa=args.gemini_visual_qa,
    )
    _print_result("PHASE111_PIPELINE_OK", **result.summary, latest_output=str(args.output_dir / "latest-output.json"))
    return 0 if result.status in {"PASS", "WARN"} else 2


_phase110_pipeline_status = phase110_pipeline_status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Internal Thesis Format Tool CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("format-extract", help="Extract template format profile.")
    p.add_argument("--template", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=_cmd_format_extract)

    p = sub.add_parser("format-scan", help="Read-only global DOCX format scan.")
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=_cmd_format_scan)

    p = sub.add_parser("format-analyze", help="Analyze thesis structure.")
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=_cmd_format_analyze)

    p = sub.add_parser("format-index", help="Build position index from thesis structure JSON.")
    p.add_argument("--structure", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--document-id", default="cli")
    p.set_defaults(func=_cmd_format_index)

    p = sub.add_parser("format-plan", help="Build structured format plan.")
    p.add_argument("--profile", type=Path, required=True)
    p.add_argument("--structure", type=Path, required=True)
    p.add_argument("--positions", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--task-id", default="cli-task")
    p.add_argument("--use-llm", action="store_true")
    p.add_argument("--persist", action="store_true", help="Persist through TaskService using --db.")
    p.add_argument("--db", type=Path, default=Path("data") / "cli.sqlite")
    p.set_defaults(func=_cmd_format_plan)

    p = sub.add_parser("format-build-patches", help="Build executable patch set from an approved plan.")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--positions", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=_cmd_format_build_patches)

    p = sub.add_parser("format-approve", help="Apply internal review decisions to a format plan.")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--positions", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--accept-all", action="store_true", help="Internal/dev only: accept every queued review item.")
    p.set_defaults(func=_cmd_format_approve)

    p = sub.add_parser("format-apply", help="Apply a patch set to a DOCX.")
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--positions", type=Path, required=True)
    p.add_argument("--patch-set", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--result-json", type=Path)
    p.add_argument("--validate-output", action="store_true")
    p.set_defaults(func=_cmd_format_apply)

    p = sub.add_parser("format-verify", help="Verify a formatted/check-only DOCX and emit reports.")
    p.add_argument("--profile", type=Path, required=True)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--formatted", type=Path, required=True)
    p.add_argument("--patch-set", type=Path, required=True)
    p.add_argument("--positions", type=Path)
    p.add_argument("--apply-result", type=Path)
    p.add_argument("--report-json", type=Path)
    p.add_argument("--report-html", type=Path)
    p.add_argument("--run-ooxml-validation", action="store_true")
    p.set_defaults(func=_cmd_format_verify)

    p = sub.add_parser("workflow-check", help="Run full check-only workflow for one DOCX.")
    p.add_argument("--template", type=Path, required=True)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--db", type=Path, default=Path("data") / "cli.sqlite")
    p.add_argument("--review-docx", action="store_true")
    p.add_argument("--use-llm", action="store_true")
    p.add_argument("--run-ooxml-validation", action="store_true")
    p.add_argument("--phase111", action="store_true", help="Run Phase111 AI-first Markdown rebuild instead of check-only mode.")
    p.add_argument("--phase111-ai-mode", choices=["deterministic_fallback", "gemini"], default="gemini", help="With --phase111, select Markdown package generation mode.")
    p.add_argument("--phase111-cover-mapping-mode", choices=["deterministic_fallback", "gemini"], default="gemini", help="With --phase111, select cover slot mapping mode.")
    p.add_argument("--phase111-no-vision-evidence", action="store_true", help="With --phase111, skip PDF/page evidence collection for AI prompts.")
    p.add_argument("--phase111-no-extraction-page-images", action="store_true", help="With --phase111, collect page text but skip rendered extraction images.")
    p.add_argument("--phase111-no-visual-qa", action="store_true", help="With --phase111, skip local Phase111 visual QA gate.")
    p.add_argument("--phase111-no-gemini-visual-qa", action="store_true", help="With --phase111, skip optional Gemini visual QA diagnostics.")
    p.add_argument("--phase111-no-pdf", action="store_true", help="With --phase111, skip PDF export.")
    p.add_argument("--phase111-max-repair-rounds", type=int, default=2, help="With --phase111, run bounded deterministic repair rounds.")
    p.add_argument("--phase110", action="store_true", help="Run Phase110 template-skeleton rebuild instead of check-only mode.")
    p.add_argument("--no-pdf-gate", action="store_true", help="With --phase110, skip Phase110 PDF Gate.")
    p.add_argument("--no-word-pdf", action="store_true", help="With --phase110/--phase111, do not prefer Word COM for PDF export.")
    p.add_argument("--body-font-size-half-points", type=int, default=28, help="With --phase110, override body run font size in OOXML half-points; 四号=28, 小四=24.")
    p.set_defaults(func=_cmd_workflow_check)

    p = sub.add_parser("workflow-rollback", help="Generate rollback DOCX for a historical task.")
    p.add_argument("--task-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data") / "cli.sqlite")
    p.add_argument("--action-id", help="Optional single patch/action id to roll back.")
    p.add_argument("--output-docx", type=Path, help="Optional rollback DOCX output path.")
    p.add_argument("--no-report", action="store_true", help="Skip rollback report/comparison artifacts.")
    p.set_defaults(func=_cmd_workflow_rollback)

    p = sub.add_parser("workflow-regenerate", help="Re-run a historical task into a fresh task/output.")
    p.add_argument("--task-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data") / "cli.sqlite")
    p.add_argument("--output-dir", type=Path)
    p.add_argument("--check-only", action="store_true")
    p.add_argument("--review-docx", action="store_true")
    p.add_argument("--refresh-fields", action="store_true")
    p.add_argument("--use-llm", action="store_true")
    p.add_argument("--run-ooxml-validation", action="store_true")
    p.set_defaults(func=_cmd_workflow_regenerate)

    p = sub.add_parser("workflow-preview", help="Generate PDF preview for a task output using LibreOffice.")
    p.add_argument("--task-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data") / "cli.sqlite")
    p.set_defaults(func=_cmd_workflow_preview)

    p = sub.add_parser("ooxml-validate", help="Run bundled docx_tool validation.")
    p.add_argument("--target", type=Path, required=True)
    p.add_argument("--original", type=Path)
    p.add_argument("--auto-repair", action="store_true")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=_cmd_ooxml_validate)

    p = sub.add_parser("phase110-inventory", help="Generate read-only Phase110 OpenXML inventory.")
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--document-id", default="phase110-document")
    p.set_defaults(func=_cmd_phase110_inventory)

    p = sub.add_parser("phase110-template-profile", help="Build Phase110 template_profile/style_atlas/template_slots from inventory.")
    p.add_argument("--inventory", type=Path, required=True)
    p.add_argument("--profile-out", type=Path, required=True)
    p.add_argument("--style-atlas-out", type=Path, required=True)
    p.add_argument("--slots-out", type=Path, required=True)
    p.add_argument("--document-id", default=None)
    p.set_defaults(func=_cmd_phase110_template_profile)

    p = sub.add_parser("phase110-source-semantics", help="Build Phase110 semantic candidates and source semantic model from inventory.")
    p.add_argument("--inventory", type=Path, required=True)
    p.add_argument("--candidates-out", type=Path, required=True)
    p.add_argument("--model-out", type=Path, required=True)
    p.add_argument("--document-id", default=None)
    p.set_defaults(func=_cmd_phase110_source_semantics)

    p = sub.add_parser("phase110-skeleton", help="Build a template_skeleton.docx and template_skeleton_map.json.")
    p.add_argument("--template", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--map-out", type=Path, required=True)
    p.add_argument("--template-profile", type=Path)
    p.add_argument("--document-id", default="phase110-template")
    p.add_argument("--no-validate", action="store_true")
    p.set_defaults(func=_cmd_phase110_skeleton)

    p = sub.add_parser("phase110-render-plan", help="Build a render_plan.json from source model/template profile/skeleton map.")
    p.add_argument("--source-model", type=Path, required=True)
    p.add_argument("--template-profile", type=Path, required=True)
    p.add_argument("--skeleton-map", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--task-id", default="phase110-render")
    p.set_defaults(func=_cmd_phase110_render_plan)

    p = sub.add_parser("phase110-fill-skeleton", help="Fill template_skeleton.docx into formatted.docx.")
    p.add_argument("--skeleton", type=Path, required=True)
    p.add_argument("--render-plan", type=Path, required=True)
    p.add_argument("--source-model", type=Path, required=True)
    p.add_argument("--template-profile", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--result-json", type=Path)
    p.add_argument("--no-validate", action="store_true")
    p.set_defaults(func=_cmd_phase110_fill_skeleton)

    p = sub.add_parser("phase110-template-parity", help="Generate deterministic Phase110 template parity report.")
    p.add_argument("--template-inventory", type=Path, required=True)
    p.add_argument("--source-model", type=Path, required=True)
    p.add_argument("--formatted", type=Path, required=True)
    p.add_argument("--rebuild-result", type=Path)
    p.add_argument("--template-profile", type=Path)
    p.add_argument("--report-json", type=Path)
    p.add_argument("--report-html", type=Path)
    p.set_defaults(func=_cmd_phase110_template_parity)

    p = sub.add_parser("phase110-pipeline", help="Run Phase110 experimental skeleton-fill pipeline end-to-end.")
    p.add_argument("--template", type=Path, required=True)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--task-id", default="phase110-pipeline")
    p.add_argument("--no-validate-skeleton", action="store_true")
    p.add_argument("--no-validate-fill", action="store_true")
    p.add_argument("--no-pdf", action="store_true")
    p.add_argument("--no-word-pdf", action="store_true")
    p.add_argument("--body-font-size-half-points", type=int, default=28, help="Override Phase110 body run font size in OOXML half-points, e.g. 四号=28, 小四=24.")
    p.set_defaults(func=_cmd_phase110_pipeline)

    p = sub.add_parser("phase110-caption-corpus-audit", help="Audit figure/table caption labels and body references across DOCX files.")
    p.add_argument("--input", type=Path, action="append", required=True)
    p.add_argument("--report", type=Path)
    p.set_defaults(func=_cmd_phase110_caption_corpus_audit)

    p = sub.add_parser("phase110-object-package-corpus-audit", help="Audit DOCX media/chart/diagram/embedding package-part chains.")
    p.add_argument("--input", type=Path, action="append", required=True)
    p.add_argument("--report", type=Path)
    p.set_defaults(func=_cmd_phase110_object_package_corpus_audit)

    p = sub.add_parser("phase110-acceptance", help="Build a compact Phase110 acceptance rollup from existing artifacts.")
    p.add_argument("--pipeline-dir", type=Path, action="append", help="Directory containing phase110_pipeline_summary.json.")
    p.add_argument("--pipeline-summary", type=Path, action="append", help="Explicit phase110_pipeline_summary.json path.")
    p.add_argument("--caption-corpus-report", type=Path, action="append", help="Optional caption/reference corpus audit report.")
    p.add_argument("--object-package-corpus-report", type=Path, action="append", help="Optional object package-part corpus audit report.")
    p.add_argument("--corpus-qa-report", type=Path, action="append", help="Optional DOCX Corpus QA report.")
    p.add_argument("--report", type=Path)
    p.add_argument("--require-pdf-gate", action="store_true", help="Treat missing PDF Gate evidence as BLOCKING.")
    p.set_defaults(func=_cmd_phase110_acceptance)

    p = sub.add_parser("phase111-pipeline", help="Run Phase111 AI-first Markdown experimental pipeline end-to-end.")
    p.add_argument("--template", type=Path, required=True)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--task-id", default=None)
    p.add_argument("--refresh-fields", action="store_true")
    p.add_argument("--no-pdf", action="store_true", help="Experimental only: skip PDF export. Real Phase111 regression should not use this.")
    p.add_argument("--no-word-pdf", action="store_true")
    p.add_argument("--no-visual-qa", action="store_true", help="Experimental only: skip Phase111 PDF/text visual QA gate.")
    p.add_argument("--ai-mode", choices=["deterministic_fallback", "gemini"], default="gemini")
    p.add_argument("--collect-vision-evidence", action="store_true", help="Convert source/template DOCX to PDF and include page text/image references in the AI package request.")
    p.add_argument("--no-extraction-page-images", action="store_true", help="When collecting vision evidence, extract page text but skip rendered PNG page images.")
    p.add_argument("--cover-strategy", choices=["reference_cover_ai_mapped", "source_before_cn_abstract"], default="reference_cover_ai_mapped")
    p.add_argument("--cover-mapping-mode", choices=["deterministic_fallback", "gemini"], default="gemini", help="Generate cover_mapping.json deterministically or through Gemini with deterministic fallback.")
    p.add_argument("--max-repair-rounds", type=int, default=2, help="Run bounded Phase111 repair/rerender rounds after initial QA.")
    p.add_argument("--gemini-visual-qa", action="store_true", help="Enable optional Gemini visual QA enhancement after local PDF/text visual QA.")
    p.set_defaults(func=_cmd_phase111_pipeline)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
