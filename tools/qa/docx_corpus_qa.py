"""Batch QA runner for local real-world DOCX corpora.

The runner is intentionally local-first: callers provide a template DOCX and a
directory of thesis DOCX files on their own machine. It writes a redacted JSON
summary with hashes, counts, statuses, and report paths, but never stores thesis
full text, prompts, API keys, or raw OOXML.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


if __package__ in {None, ""}:  # pragma: no cover - script-path execution support
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.app.models import CreateTaskRequest, TaskStatus, WorkflowOptions
from tools.app.task_service import TaskService
from tools.core.global_format_scan import GlobalFormatScanner
from tools.db.database import initialize_database, utc_now_iso
from tools.db.repositories import sha256_file
from tools.rebuild.phase110_acceptance import Phase110AcceptanceBuilder


DEFAULT_EXCLUDE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
}


@dataclass(frozen=True)
class CorpusQaOptions:
    template_path: Path
    output_dir: Path
    report_path: Path
    corpus_dir: Path | None = None
    db_path: Path | None = None
    recursive: bool = False
    max_files: int | None = None
    fail_fast: bool = False
    review_docx: bool = False
    run_ooxml_validation: bool = False
    input_paths: tuple[Path, ...] = ()
    template_first_rebuild: bool = False
    phase110_rebuild: bool = False
    phase110_pdf_gate: bool = True
    phase110_prefer_word_pdf: bool = True
    phase111_rebuild: bool = False
    phase111_ai_mode: str = "gemini"
    phase111_cover_mapping_mode: str = "gemini"
    phase111_collect_vision_evidence: bool = True
    phase111_render_extraction_pages: bool = True
    phase111_visual_qa: bool = True
    phase111_gemini_visual_qa: bool = True
    phase111_max_repair_rounds: int = 2
    phase111_prefer_word_pdf: bool = True
    phase111_export_pdf: bool = True
    visual_qa: bool = False
    visual_qa_require_review: bool = True
    export_diagnostic_bundle: bool = False


def discover_docx_files(
    corpus_dir: Path | None,
    *,
    recursive: bool = False,
    max_files: int | None = None,
) -> list[Path]:
    """Return user-supplied DOCX files, excluding temporary Office lock files."""

    corpus_dir = corpus_dir.resolve()
    if not corpus_dir.is_dir():
        raise NotADirectoryError(f"Corpus directory not found: {corpus_dir}")
    iterator = corpus_dir.rglob("*.docx") if recursive else corpus_dir.glob("*.docx")
    files: list[Path] = []
    for path in sorted(iterator, key=lambda item: str(item).lower()):
        if not path.is_file():
            continue
        if path.name.startswith("~$"):
            continue
        if any(part in DEFAULT_EXCLUDE_DIRS for part in path.relative_to(corpus_dir).parts[:-1]):
            continue
        files.append(path)
        if max_files is not None and len(files) >= max_files:
            break
    return files


def run_corpus_qa(options: CorpusQaOptions) -> dict[str, Any]:
    """Run redacted QA workflows over local DOCX samples."""

    template_path = options.template_path.resolve()
    corpus_dir = options.corpus_dir.resolve() if options.corpus_dir is not None else None
    output_dir = options.output_dir.resolve()
    report_path = options.report_path.resolve()
    if not template_path.is_file():
        raise FileNotFoundError(f"Template DOCX not found: {template_path}")
    if template_path.suffix.lower() != ".docx":
        raise ValueError("Template path must be a .docx file")
    enabled_modes = [
        name
        for name, enabled in (
            ("template_first_rebuild", options.template_first_rebuild),
            ("phase110_rebuild", options.phase110_rebuild),
            ("phase111_rebuild", options.phase111_rebuild),
        )
        if enabled
    ]
    if len(enabled_modes) > 1:
        raise ValueError(f"Only one rebuild mode can be enabled: {', '.join(enabled_modes)}")
    files = _resolve_input_files(options, corpus_dir=corpus_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = (options.db_path or (output_dir / "corpus-qa.sqlite")).resolve()
    db = initialize_database(db_path)
    service = TaskService(db=db)

    rebuild_enabled = bool(options.phase111_rebuild or options.phase110_rebuild or options.template_first_rebuild)
    workflow_options = WorkflowOptions(
        auto_fix=rebuild_enabled,
        check_only=not rebuild_enabled,
        review_docx=options.review_docx,
        require_review=False,
        use_llm=False,
        run_ooxml_validation=options.run_ooxml_validation,
        template_first_rebuild=options.template_first_rebuild and not options.phase110_rebuild and not options.phase111_rebuild,
        phase110_rebuild=options.phase110_rebuild,
        phase110_pdf_gate=options.phase110_pdf_gate,
        phase110_prefer_word_pdf=options.phase110_prefer_word_pdf,
        phase111_rebuild=options.phase111_rebuild,
        phase111_ai_mode=options.phase111_ai_mode,
        phase111_cover_mapping_mode=options.phase111_cover_mapping_mode,
        phase111_collect_vision_evidence=options.phase111_collect_vision_evidence,
        phase111_render_extraction_pages=options.phase111_render_extraction_pages,
        phase111_gemini_visual_qa=options.phase111_gemini_visual_qa,
        phase111_max_repair_rounds=options.phase111_max_repair_rounds,
        phase111_prefer_word_pdf=options.phase111_prefer_word_pdf,
        phase111_export_pdf=options.phase111_export_pdf,
        visual_qa=options.phase111_visual_qa if options.phase111_rebuild else options.visual_qa and not options.phase110_rebuild,
        visual_qa_require_review=options.visual_qa_require_review,
    )
    results: list[dict[str, Any]] = []
    for index, thesis_path in enumerate(files, start=1):
        case_output_dir = output_dir / "cases" / _safe_case_name(index, thesis_path)
        before_hash = sha256_file(thesis_path)
        template_before_hash = sha256_file(template_path)
        try:
            workflow = service.run_workflow(
                CreateTaskRequest(
                    template_path=template_path,
                    thesis_path=thesis_path,
                    output_dir=case_output_dir,
                ),
                workflow_options,
            )
            if workflow.task_id:
                try:
                    service.write_position_summary_markdown(workflow.task_id)
                except Exception:
                    # Position summary export is evidence-only; keep the workflow result intact.
                    pass
                try:
                    _write_global_format_scans(
                        template_path=template_path,
                        thesis_path=thesis_path,
                        workflow=workflow,
                    )
                except Exception:
                    # Global format scanning is evidence-only and must not fail corpus QA.
                    pass
            diagnostic_result = None
            if options.export_diagnostic_bundle and workflow.task_id:
                diagnostic_result = service.export_diagnostic_bundle(output_dir / "diagnostics", task_id=workflow.task_id)
            snapshot = service.get_workflow_snapshot(workflow.task_id) or {}
            results.append(
                _case_result(
                    thesis_path,
                    workflow,
                    snapshot,
                    before_hash=before_hash,
                    after_hash=sha256_file(thesis_path),
                    template_before_hash=template_before_hash,
                    template_after_hash=sha256_file(template_path),
                    diagnostic_result=diagnostic_result,
                )
            )
            if options.fail_fast and workflow.status == TaskStatus.FAILED:
                break
        except Exception as exc:
            results.append(
                _exception_case_result(
                    thesis_path,
                    exc,
                    before_hash=before_hash,
                    after_hash=sha256_file(thesis_path) if thesis_path.exists() else None,
                    template_before_hash=template_before_hash,
                    template_after_hash=sha256_file(template_path),
                )
            )
            if options.fail_fast:
                break

    report = _build_report(
        options=options,
        template_path=template_path,
        corpus_dir=corpus_dir,
        output_dir=output_dir,
        db_path=db_path,
        files=files,
        results=results,
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report



def _resolve_input_files(options: CorpusQaOptions, *, corpus_dir: Path | None) -> list[Path]:
    if options.input_paths:
        files = [Path(path).resolve() for path in options.input_paths]
        template_resolved = Path(options.template_path).resolve()
        for path in files:
            if not path.is_file():
                raise FileNotFoundError(f"Input DOCX not found: {path}")
            if path.suffix.lower() != ".docx":
                raise ValueError(f"Input path must be a .docx file: {path}")
            if path.name.startswith("~$"):
                raise ValueError(f"Office lock files are not valid DOCX inputs: {path.name}")
            if path == template_resolved:
                raise ValueError("Explicit input DOCX must be a thesis sample, not the template file")
        files = sorted(dict.fromkeys(files), key=lambda item: str(item).lower())
        if options.max_files is not None:
            files = files[: options.max_files]
        return files
    if corpus_dir is None:
        raise ValueError("Either corpus_dir or input_paths must be provided")
    return discover_docx_files(corpus_dir, recursive=options.recursive, max_files=options.max_files)


def _mode(options: CorpusQaOptions) -> str:
    if options.phase111_rebuild:
        return "phase111_ai_first"
    if options.phase110_rebuild:
        return "phase110_template_skeleton"
    return "template_first_rebuild" if options.template_first_rebuild else "check_only"


def _safe_case_name(index: int, path: Path) -> str:
    stem = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in path.stem).strip("_")
    return f"{index:04d}-{stem[:48] or 'docx'}"


def _case_result(
    thesis_path: Path,
    workflow: Any,
    snapshot: dict[str, Any],
    *,
    before_hash: str | None = None,
    after_hash: str | None = None,
    template_before_hash: str | None = None,
    template_after_hash: str | None = None,
    diagnostic_result: Any | None = None,
) -> dict[str, Any]:
    report_summary = dict(workflow.summary)
    reports = snapshot.get("reports") if isinstance(snapshot.get("reports"), list) else []
    latest_report = reports[0] if reports else {}
    position_summary = snapshot.get("position_summary") if isinstance(snapshot.get("position_summary"), dict) else {}
    patch_summary = snapshot.get("patch_summary") if isinstance(snapshot.get("patch_summary"), dict) else {}
    review_summary = snapshot.get("review_summary") if isinstance(snapshot.get("review_summary"), dict) else {}
    outputs = snapshot.get("outputs") if isinstance(snapshot.get("outputs"), dict) else {}
    task_dir = _task_output_dir_from_snapshot(snapshot, workflow.task_id)
    output_paths = {
        "report_json": _relative_or_none(latest_report.get("report_json_path")),
        "report_html": _relative_or_none(outputs.get("report_html") or latest_report.get("report_html_path")),
        "review_docx": _relative_or_none(outputs.get("review_docx")),
        "formatted_docx": _relative_or_none(outputs.get("formatted_docx")),
        "formatted_pdf": _relative_or_none(outputs.get("formatted_pdf") or outputs.get("preview_pdf")),
        "comparison_md": _relative_or_none(outputs.get("comparison_md")),
        "pdf_gate_result": _relative_or_none(outputs.get("pdf_gate_result") or (task_dir / "pdf_gate_result.json" if task_dir else None)),
        "pdf_visual_review": _relative_or_none(outputs.get("pdf_visual_review") or (task_dir / "pdf_visual_review.json" if task_dir else None)),
        "phase110_pipeline_summary": _relative_or_none(outputs.get("phase110_pipeline_summary") or (task_dir / "phase110_pipeline_summary.json" if task_dir else None)),
        "phase110_template_parity_report": _relative_or_none(outputs.get("phase110_template_parity_report") or (task_dir / "template_parity_report.json" if task_dir else None)),
        "phase110_pdf_gate_report": _relative_or_none(outputs.get("phase110_pdf_gate_report") or (task_dir / "phase110_pdf_gate_report.json" if task_dir else None)),
        "phase110_source_semantic_model": _relative_or_none(outputs.get("phase110_source_semantic_model") or (task_dir / "source_semantic_model.json" if task_dir else None)),
        "phase110_template_profile": _relative_or_none(outputs.get("phase110_template_profile") or (task_dir / "template_profile.json" if task_dir else None)),
        "phase110_render_plan": _relative_or_none(outputs.get("phase110_render_plan") or (task_dir / "render_plan.json" if task_dir else None)),
        "phase110_template_skeleton": _relative_or_none(outputs.get("phase110_template_skeleton") or (task_dir / "template_skeleton.docx" if task_dir else None)),
        "phase110_acceptance_report": _relative_or_none(outputs.get("phase110_acceptance_report") or (task_dir / "phase110_acceptance_report.json" if task_dir else None)),
        "phase111_pipeline_summary": _relative_or_none(outputs.get("phase111_pipeline_summary") or (task_dir / "phase111_pipeline_summary.json" if task_dir else None)),
        "phase111_structural_qa": _relative_or_none(outputs.get("phase111_structural_qa")),
        "phase111_visual_qa": _relative_or_none(outputs.get("phase111_visual_qa")),
        "phase111_template_profile": _relative_or_none(outputs.get("phase111_template_profile") or (task_dir / "template_extracted" / "template_profile.json" if task_dir else None)),
        "phase111_normalized_md": _relative_or_none(outputs.get("phase111_normalized_md") or (task_dir / "normalized_md" if task_dir else None)),
        "phase111_content_lock_report": _relative_or_none(outputs.get("phase111_content_lock_report") or (task_dir / "normalized_md" / "content_lock_report.json" if task_dir else None)),
        "phase111_structure_index": _relative_or_none(outputs.get("phase111_structure_index") or (task_dir / "normalized_md" / "structure_index.json" if task_dir else None)),
        "phase111_front_section_evidence": _relative_or_none(outputs.get("phase111_front_section_evidence") or (task_dir / "front_section_evidence.json" if task_dir else None)),
        "phase111_cover_mapping": _relative_or_none(outputs.get("phase111_cover_mapping") or (task_dir / "template_extracted" / "cover_mapping.json" if task_dir else None)),
        "phase111_cover_mapping_result": _relative_or_none(outputs.get("phase111_cover_mapping_result") or (task_dir / "template_extracted" / "cover_mapping_result.json" if task_dir else None)),
        "delivery_manifest": _relative_or_none(outputs.get("delivery_manifest") or (task_dir / "delivery_manifest.json" if task_dir else None)),
        "latest_output_manifest": _relative_or_none(outputs.get("latest_output_manifest") or (task_dir.parent / "latest-output.json" if task_dir else None)),
        "position_summary_md": _relative_or_none(task_dir / "position-summary.md" if task_dir else None),
        "template_global_format_scan": _relative_or_none(task_dir / "template_global_format_scan.json" if task_dir else None),
        "input_global_format_scan": _relative_or_none(task_dir / "input_global_format_scan.json" if task_dir else None),
        "formatted_global_format_scan": _relative_or_none(task_dir / "formatted_global_format_scan.json" if task_dir else None),
    }
    if diagnostic_result is not None:
        output_paths["diagnostic_bundle"] = str(getattr(diagnostic_result, "file_path", "")) or None

    pdf_gate = _pdf_gate_summary(snapshot, report_summary, output_paths.get("pdf_gate_result"))
    visual = _visual_review_summary(snapshot, report_summary, output_paths.get("pdf_visual_review"))
    diagnostic = _diagnostic_summary(diagnostic_result)
    formatted_docx = Path(output_paths["formatted_docx"]) if output_paths.get("formatted_docx") else None
    formatted_pdf = Path(output_paths["formatted_pdf"]) if output_paths.get("formatted_pdf") else None
    report_json = Path(output_paths["report_json"]) if output_paths.get("report_json") else None
    report_html = Path(output_paths["report_html"]) if output_paths.get("report_html") else None
    review_docx = Path(output_paths["review_docx"]) if output_paths.get("review_docx") else None
    position_summary_md = Path(output_paths["position_summary_md"]) if output_paths.get("position_summary_md") else None
    phase110_pipeline_summary = _read_json_if_exists(output_paths.get("phase110_pipeline_summary"))
    phase110_template_parity_report = _read_json_if_exists(output_paths.get("phase110_template_parity_report"))
    phase110_pdf_gate_report = _read_json_if_exists(output_paths.get("phase110_pdf_gate_report"))
    phase110_source_semantic_model = _read_json_if_exists(output_paths.get("phase110_source_semantic_model"))
    phase110_acceptance_report = _read_json_if_exists(output_paths.get("phase110_acceptance_report"))
    phase111_pipeline_summary = _read_json_if_exists(output_paths.get("phase111_pipeline_summary"))
    phase111_structural_qa = _read_json_if_exists(output_paths.get("phase111_structural_qa"))
    phase111_visual_qa = _read_json_if_exists(output_paths.get("phase111_visual_qa"))
    phase111_template_profile = _read_json_if_exists(output_paths.get("phase111_template_profile"))
    phase111_content_lock_report = _read_json_if_exists(output_paths.get("phase111_content_lock_report"))
    phase111_structure_index = _read_json_if_exists(output_paths.get("phase111_structure_index"))
    phase111_front_section_evidence = _read_json_if_exists(output_paths.get("phase111_front_section_evidence"))
    phase111_cover_mapping = _read_json_if_exists(output_paths.get("phase111_cover_mapping"))
    phase111_cover_mapping_result = _read_json_if_exists(output_paths.get("phase111_cover_mapping_result"))
    delivery_manifest = _read_json_if_exists(output_paths.get("delivery_manifest"))
    latest_output_manifest = _read_json_if_exists(output_paths.get("latest_output_manifest"))
    if task_dir and phase110_pipeline_summary and not phase110_acceptance_report:
        try:
            acceptance = Phase110AcceptanceBuilder().build(
                pipeline_summaries=[task_dir / "phase110_pipeline_summary.json"],
                output_json=task_dir / "phase110_acceptance_report.json",
                require_pdf_gate=bool(phase110_pdf_gate_report),
            )
            output_paths["phase110_acceptance_report"] = _relative_or_none(task_dir / "phase110_acceptance_report.json")
            phase110_acceptance_report = acceptance.to_dict()
        except Exception:
            phase110_acceptance_report = None
    template_scan = _read_json_if_exists(output_paths.get("template_global_format_scan"))
    input_scan = _read_json_if_exists(output_paths.get("input_global_format_scan"))
    formatted_scan = _read_json_if_exists(output_paths.get("formatted_global_format_scan"))
    report_deliverable = report_summary.get("deliverable", report_summary.get("status") in {"PASS", "WARNING"})
    report_blocking = report_summary.get("status") == "BLOCKING" or int(report_summary.get("blocking_count") or 0) > 0
    return {
        "file": _redacted_file_record(thesis_path),
        "task_id": workflow.task_id,
        "status": workflow.status.value,
        "stage": workflow.stage.value,
        "message": workflow.message,
        "report_status": report_summary.get("status"),
        "delivery": {
            "deliverable": bool(report_deliverable),
            "delivery_status": report_summary.get("delivery_status"),
            "delivery_message": report_summary.get("delivery_message"),
            "blocking_not_deliverable": (not bool(report_deliverable)) if report_blocking else True,
            "visual_review_pending": report_summary.get("visual_review_pending"),
        },
        "hashes": {
            "before_sha256": before_hash,
            "after_sha256": after_hash,
            "original_hash_unchanged": before_hash == after_hash if before_hash and after_hash else None,
            "template_before_sha256": template_before_hash,
            "template_after_sha256": template_after_hash,
            "template_hash_unchanged": template_before_hash == template_after_hash if template_before_hash and template_after_hash else None,
        },
        "counts": {
            "positions": position_summary.get("total", 0),
            "patch_records": patch_summary.get("total", 0),
            "review_items": review_summary.get("total", 0),
            "review_pending": review_summary.get("pending", 0),
            "applied": report_summary.get("applied_count", 0),
            "skipped": report_summary.get("skipped_count", 0),
            "warnings": report_summary.get("warning_count", 0),
            "blocking": report_summary.get("blocking_count", 0),
        },
        "checks": {
            "style": report_summary.get("style_checks", {}),
            "template_rule": report_summary.get("template_rule_checks", {}),
            "page_rule": report_summary.get("page_rule_checks", {}),
            "style_definition": report_summary.get("style_definition_checks", {}),
            "text_rule": report_summary.get("text_rule_checks", {}),
            "formatted_docx_exists": _is_file(formatted_docx),
            "formatted_docx_zip_valid": _is_zip_docx(formatted_docx),
            "formatted_docx_is_new_file": _is_new_output_file(thesis_path, formatted_docx),
            "formatted_pdf_exists": _is_file(formatted_pdf),
            "report_json_exists": _is_file(report_json),
            "report_html_exists": _is_file(report_html),
            "review_docx_exists": _is_file(review_docx),
            "position_summary_exists": _is_file(position_summary_md),
            "pdf_gate_recorded": bool(pdf_gate.get("recorded")),
            "visual_review_recorded": bool(visual.get("recorded")),
            "diagnostic_bundle_redacted": diagnostic.get("redacted"),
            "blocking_not_deliverable": (not bool(report_deliverable)) if report_blocking else True,
            "template_global_format_scan_exists": bool(template_scan),
            "input_global_format_scan_exists": bool(input_scan),
            "formatted_global_format_scan_exists": bool(formatted_scan),
            "phase110_pipeline_summary_exists": bool(phase110_pipeline_summary),
            "phase110_template_parity_report_exists": bool(phase110_template_parity_report),
            "phase110_pdf_gate_report_exists": bool(phase110_pdf_gate_report),
            "phase110_source_semantic_model_exists": bool(phase110_source_semantic_model),
            "phase110_acceptance_report_exists": bool(phase110_acceptance_report),
            "phase111_pipeline_summary_exists": bool(phase111_pipeline_summary),
            "phase111_structural_qa_exists": bool(phase111_structural_qa),
            "phase111_visual_qa_exists": bool(phase111_visual_qa),
        "phase111_template_profile_exists": bool(phase111_template_profile),
        "phase111_normalized_md_exists": bool(output_paths.get("phase111_normalized_md") and Path(output_paths["phase111_normalized_md"]).is_dir()),
        "phase111_content_lock_pass": bool(_phase111_content_lock_pass(phase111_pipeline_summary, latest_output_manifest, phase111_content_lock_report)),
        "phase111_structure_index_recorded": bool(_phase111_structure_index_recorded(phase111_pipeline_summary, latest_output_manifest, phase111_structure_index)),
        "phase111_front_section_evidence_recorded": bool(_phase111_front_section_evidence_recorded(phase111_pipeline_summary, latest_output_manifest, phase111_front_section_evidence)),
        "phase111_cover_mapping_exists": bool(phase111_cover_mapping),
        "phase111_cover_mapping_result_exists": bool(phase111_cover_mapping_result),
        "phase111_front_slot_profile_recorded": bool(_phase111_front_slot_recorded(phase111_pipeline_summary, latest_output_manifest)),
        "phase111_toc_fallback_pageref_recorded": bool(_phase111_toc_pageref_recorded(phase111_pipeline_summary, latest_output_manifest)),
        "phase111_front_slot_boundary_verified": bool(_phase111_front_slot_boundary_verified(phase111_pipeline_summary, latest_output_manifest)),
        "delivery_manifest_exists": bool(delivery_manifest),
        "latest_output_manifest_exists": bool(latest_output_manifest),
    },
        "global_format_scan": _global_format_scan_summary(template_scan, input_scan, formatted_scan),
        "phase110": _phase110_summary(
            report_summary,
            phase110_pipeline_summary,
            phase110_template_parity_report,
            phase110_pdf_gate_report,
            phase110_source_semantic_model,
            phase110_acceptance_report,
        ),
        "phase111": _phase111_summary(
            report_summary,
            phase111_pipeline_summary,
            phase111_structural_qa,
            phase111_visual_qa,
            phase111_template_profile,
            phase111_content_lock_report,
            phase111_structure_index,
            phase111_front_section_evidence,
            phase111_cover_mapping,
            phase111_cover_mapping_result,
            latest_output_manifest,
        ),
        "delivery_manifest": _delivery_manifest_summary(delivery_manifest, latest_output_manifest),
        "template_first": _template_first_summary(snapshot, report_summary),
        "pdf_gate": pdf_gate,
        "visual_review": visual,
        "diagnostic_bundle": diagnostic,
        "outputs": output_paths,
    }


def _exception_case_result(
    thesis_path: Path,
    exc: Exception,
    *,
    before_hash: str | None = None,
    after_hash: str | None = None,
    template_before_hash: str | None = None,
    template_after_hash: str | None = None,
) -> dict[str, Any]:
    return {
        "file": _redacted_file_record(thesis_path),
        "task_id": None,
        "status": TaskStatus.FAILED.value,
        "stage": "failed",
        "message": "语料样本文档处理失败，原文件未被覆盖",
        "report_status": "FAILED",
        "delivery": {
            "deliverable": False,
            "delivery_status": "not_deliverable",
            "delivery_message": "处理失败，需开发/人工复核；原文件未被覆盖",
            "blocking_not_deliverable": True,
        },
        "hashes": {
            "before_sha256": before_hash,
            "after_sha256": after_hash,
            "original_hash_unchanged": before_hash == after_hash if before_hash and after_hash else None,
            "template_before_sha256": template_before_hash,
            "template_after_sha256": template_after_hash,
            "template_hash_unchanged": template_before_hash == template_after_hash if template_before_hash and template_after_hash else None,
        },
        "counts": {
            "positions": 0,
            "patch_records": 0,
            "review_items": 0,
            "review_pending": 0,
            "applied": 0,
            "skipped": 0,
            "warnings": 0,
            "blocking": 1,
        },
        "checks": {
            "formatted_docx_exists": False,
            "formatted_docx_zip_valid": False,
            "formatted_docx_is_new_file": None,
            "formatted_pdf_exists": False,
            "report_json_exists": False,
            "report_html_exists": False,
            "review_docx_exists": False,
            "position_summary_exists": False,
            "pdf_gate_recorded": False,
            "visual_review_recorded": False,
            "diagnostic_bundle_redacted": None,
            "blocking_not_deliverable": True,
        },
        "outputs": {},
        "error_type": type(exc).__name__,
    }


def _write_global_format_scans(*, template_path: Path, thesis_path: Path, workflow: Any) -> None:
    if not getattr(workflow, "task_id", None):
        return
    report_json = getattr(workflow, "report_json", None)
    if not report_json:
        return
    task_dir = Path(str(report_json)).parent
    scanner = GlobalFormatScanner()
    scanner.scan(template_path, task_dir / "template_global_format_scan.json")
    scanner.scan(thesis_path, task_dir / "input_global_format_scan.json")
    formatted_docx = getattr(workflow, "formatted_docx", None)
    if formatted_docx and Path(str(formatted_docx)).is_file():
        scanner.scan(Path(str(formatted_docx)), task_dir / "formatted_global_format_scan.json")


def _global_format_scan_summary(
    template_scan: dict[str, Any] | None,
    input_scan: dict[str, Any] | None,
    formatted_scan: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "recorded": bool(template_scan or input_scan or formatted_scan),
        "template": _scan_coverage(template_scan),
        "input": _scan_coverage(input_scan),
        "formatted": _scan_coverage(formatted_scan),
    }


def _scan_coverage(scan: dict[str, Any] | None) -> dict[str, Any]:
    if not scan:
        return {"recorded": False}
    coverage = scan.get("coverage") if isinstance(scan.get("coverage"), dict) else {}
    return {
        "recorded": True,
        "defined_style_count": coverage.get("defined_style_count"),
        "used_style_count": coverage.get("used_style_count"),
        "missing_style_reference_count": coverage.get("missing_style_reference_count"),
        "direct_format_paragraph_property_kinds": coverage.get("direct_format_paragraph_property_kinds"),
        "direct_format_run_property_kinds": coverage.get("direct_format_run_property_kinds"),
        "table_count": coverage.get("table_count"),
        "numbering_present": coverage.get("numbering_present"),
        "header_footer_part_count": coverage.get("header_footer_part_count"),
    }


def _task_output_dir_from_snapshot(snapshot: dict[str, Any], task_id: str | None) -> Path | None:
    task = snapshot.get("task") if isinstance(snapshot.get("task"), dict) else {}
    output_dir = task.get("output_dir") if isinstance(task, dict) else None
    task_id = task_id or (task.get("task_id") if isinstance(task, dict) else None)
    if output_dir and task_id:
        return Path(str(output_dir)) / str(task_id)
    return None


def _pdf_gate_summary(snapshot: dict[str, Any], report_summary: dict[str, Any], pdf_gate_path: str | None) -> dict[str, Any]:
    report_gate = report_summary.get("pdf_gate") if isinstance(report_summary.get("pdf_gate"), dict) else {}
    gate_summary = report_gate.get("summary") if isinstance(report_gate.get("summary"), dict) else {}
    data = _read_json_if_exists(pdf_gate_path)
    if data:
        gate_summary = {**gate_summary, **dict(data.get("summary") or {})}
    return {
        "recorded": bool(report_gate or data or _has_rebuild_gate(snapshot, "RebuildPdfGate")),
        "status": data.get("status") if data else report_gate.get("status"),
        "deliverable": data.get("deliverable") if data else report_gate.get("deliverable"),
        "pdf_export_ok": gate_summary.get("pdf_export_ok", report_summary.get("pdf_export_ok")),
        "ready_for_visual_qa": gate_summary.get("ready_for_visual_qa", report_summary.get("ready_for_visual_qa")),
        "provider": gate_summary.get("pdf_export_provider"),
        "error_type": gate_summary.get("pdf_export_error_type"),
        "formatted_pdf": report_gate.get("formatted_pdf"),
        "attempt_count": len(gate_summary.get("pdf_export_attempts") or []),
        "result_json": pdf_gate_path,
    }


def _visual_review_summary(snapshot: dict[str, Any], report_summary: dict[str, Any], visual_path: str | None) -> dict[str, Any]:
    runs = snapshot.get("visual_review_runs") if isinstance(snapshot.get("visual_review_runs"), list) else []
    data = _read_json_if_exists(visual_path)
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    latest = runs[0] if runs else {}
    return {
        "recorded": bool(runs or data or report_summary.get("visual_review_status")),
        "status": report_summary.get("visual_review_status") or summary.get("status") or latest.get("status"),
        "item_count": report_summary.get("visual_review_item_count", summary.get("item_count", latest.get("item_count"))),
        "pending": report_summary.get("visual_review_pending"),
        "provider": data.get("provider") if data else latest.get("provider"),
        "model_name": data.get("model_name") if data else latest.get("model_name"),
        "requires_human_review": summary.get("requires_human_review"),
        "result_json": visual_path,
    }


def _phase111_summary(
    report_summary: dict[str, Any],
    pipeline_summary: dict[str, Any] | None,
    structural_qa: dict[str, Any] | None,
    visual_qa: dict[str, Any] | None,
    template_profile: dict[str, Any] | None,
    content_lock_report: dict[str, Any] | None,
    structure_index: dict[str, Any] | None,
    front_section_evidence: dict[str, Any] | None,
    cover_mapping: dict[str, Any] | None,
    cover_mapping_result: dict[str, Any] | None,
    latest_output_manifest: dict[str, Any] | None,
) -> dict[str, Any]:
    pipeline = pipeline_summary if isinstance(pipeline_summary, dict) else {}
    pipeline_inner = pipeline.get("summary") if isinstance(pipeline.get("summary"), dict) else {}
    phase111_report = report_summary.get("phase111") if isinstance(report_summary.get("phase111"), dict) else {}
    manifest_phase111 = (
        latest_output_manifest.get("phase111", {})
        if isinstance(latest_output_manifest, dict) and isinstance(latest_output_manifest.get("phase111"), dict)
        else {}
    )
    summary = {**pipeline_inner, **phase111_report, **manifest_phase111}
    return {
        "enabled": report_summary.get("mode") == "phase111_ai_first" or bool(summary),
        "status": summary.get("pipeline_status") or summary.get("status") or pipeline.get("status") or report_summary.get("status"),
        "package_validation_status": summary.get("package_validation_status"),
        "render_status": summary.get("render_status"),
        "field_refresh_status": summary.get("field_refresh_status"),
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
        "pdf_export_ok": summary.get("pdf_export_ok"),
        "ai_mode": summary.get("ai_mode"),
        "cover_mapping_mode": summary.get("cover_mapping_mode"),
        "cover_mapping_source": summary.get("cover_mapping_source"),
        "cover_mapping_status": summary.get("cover_mapping_status"),
        "cover_mapping_ai_status": summary.get("cover_mapping_ai_status"),
        "front_template_mode": summary.get("front_template_mode"),
        "front_slot_count": summary.get("front_slot_count"),
        "front_slot_roles": summary.get("front_slot_roles"),
        "front_slot_cover_detected": summary.get("front_slot_cover_detected"),
        "front_slot_toc_detected": summary.get("front_slot_toc_detected"),
        "front_slot_boundary_pass": summary.get("front_slot_boundary_pass"),
        "front_slot_roles_rendered": summary.get("front_slot_roles_rendered"),
        "front_slot_missing_roles": summary.get("front_slot_missing_roles"),
        "front_matter_boundary_policy": summary.get("front_matter_boundary_policy"),
        "after_cn_abstract_boundary_policy": summary.get("after_cn_abstract_boundary_policy"),
        "after_en_abstract_boundary_policy": summary.get("after_en_abstract_boundary_policy"),
        "body_start_break_policy": summary.get("body_start_break_policy"),
        "between_chapters_boundary_policy": summary.get("between_chapters_boundary_policy"),
        "reference_start_break_policy": summary.get("reference_start_break_policy"),
        "toc_static_entry_count": summary.get("toc_static_entry_count"),
        "toc_static_pageref_count": summary.get("toc_static_pageref_count"),
        "toc_bookmark_target_count": summary.get("toc_bookmark_target_count"),
        "render_round_count": summary.get("render_round_count"),
        "repair_execution_count": summary.get("repair_execution_count"),
        "repair_applied_count": summary.get("repair_applied_count"),
        "chapter_count": summary.get("chapter_count"),
        "table_count": summary.get("table_count"),
        "image_count": summary.get("image_count"),
        "formatted_page_count": summary.get("formatted_page_count"),
        "source_page_count": summary.get("source_page_count"),
        "pipeline_summary_recorded": bool(pipeline),
        "structural_qa_recorded": bool(structural_qa),
        "visual_qa_recorded": bool(visual_qa),
        "template_profile_recorded": bool(template_profile),
        "content_lock_recorded": bool(content_lock_report),
        "content_lock_pass": _phase111_content_lock_pass(pipeline_summary, latest_output_manifest, content_lock_report),
        "structure_index_file_recorded": bool(structure_index),
        "structure_index_evidence_recorded": _phase111_structure_index_recorded(pipeline_summary, latest_output_manifest, structure_index),
        "front_section_evidence_file_recorded": bool(front_section_evidence),
        "front_section_evidence_verified": _phase111_front_section_evidence_recorded(pipeline_summary, latest_output_manifest, front_section_evidence),
        "front_slot_profile_recorded": _phase111_front_slot_recorded(pipeline_summary, latest_output_manifest),
        "toc_fallback_pageref_recorded": _phase111_toc_pageref_recorded(pipeline_summary, latest_output_manifest),
        "front_slot_boundary_verified": _phase111_front_slot_boundary_verified(pipeline_summary, latest_output_manifest),
        "cover_mapping_recorded": bool(cover_mapping),
        "cover_mapping_result_recorded": bool(cover_mapping_result),
    }


def _phase111_summary_payload(
    pipeline_summary: dict[str, Any] | None,
    latest_output_manifest: dict[str, Any] | None,
) -> dict[str, Any]:
    pipeline = pipeline_summary if isinstance(pipeline_summary, dict) else {}
    pipeline_inner = pipeline.get("summary") if isinstance(pipeline.get("summary"), dict) else {}
    manifest_phase111 = (
        latest_output_manifest.get("phase111", {})
        if isinstance(latest_output_manifest, dict) and isinstance(latest_output_manifest.get("phase111"), dict)
        else {}
    )
    return {**pipeline_inner, **manifest_phase111}


def _phase111_front_slot_recorded(
    pipeline_summary: dict[str, Any] | None,
    latest_output_manifest: dict[str, Any] | None,
) -> bool:
    summary = _phase111_summary_payload(pipeline_summary, latest_output_manifest)
    roles = summary.get("front_slot_roles")
    return (
        int(summary.get("front_slot_count") or 0) > 0
        and isinstance(roles, list)
        and bool(roles)
        and summary.get("front_slot_cover_detected") is True
        and summary.get("front_slot_toc_detected") is True
    )


def _phase111_content_lock_pass(
    pipeline_summary: dict[str, Any] | None,
    latest_output_manifest: dict[str, Any] | None,
    content_lock_report: dict[str, Any] | None = None,
) -> bool:
    summary = _phase111_summary_payload(pipeline_summary, latest_output_manifest)
    report = content_lock_report if isinstance(content_lock_report, dict) else {}
    return (
        (summary.get("content_lock_status") == "PASS" or report.get("status") == "PASS")
        and int(summary.get("content_lock_issue_count") or (report.get("summary") or {}).get("blocking_count") or 0) == 0
    )


def _phase111_structure_index_recorded(
    pipeline_summary: dict[str, Any] | None,
    latest_output_manifest: dict[str, Any] | None,
    structure_index: dict[str, Any] | None = None,
) -> bool:
    summary = _phase111_summary_payload(pipeline_summary, latest_output_manifest)
    payload = structure_index if isinstance(structure_index, dict) else {}
    sections = payload.get("sections") if isinstance(payload.get("sections"), list) else []
    heading_tree = payload.get("heading_tree") if isinstance(payload.get("heading_tree"), list) else []
    return (
        summary.get("structure_index_recorded") is True
        or (
            payload.get("schema_version") == "phase111_structure_index.v1"
            and payload.get("status") == "PASS"
            and bool(sections)
            and bool(heading_tree)
        )
    )


def _phase111_front_section_evidence_recorded(
    pipeline_summary: dict[str, Any] | None,
    latest_output_manifest: dict[str, Any] | None,
    front_section_evidence: dict[str, Any] | None = None,
) -> bool:
    summary = _phase111_summary_payload(pipeline_summary, latest_output_manifest)
    payload = front_section_evidence if isinstance(front_section_evidence, dict) else {}
    return (
        summary.get("front_section_evidence_recorded") is True
        or (
            payload.get("schema_version") == "phase111_front_section_evidence.v1"
            and payload.get("status") == "PASS"
            and isinstance(payload.get("donor_modes"), dict)
        )
    )


def _phase111_toc_pageref_recorded(
    pipeline_summary: dict[str, Any] | None,
    latest_output_manifest: dict[str, Any] | None,
) -> bool:
    summary = _phase111_summary_payload(pipeline_summary, latest_output_manifest)
    entries = int(summary.get("toc_static_entry_count") or 0)
    pageref = int(summary.get("toc_static_pageref_count") or 0)
    bookmarks = int(summary.get("toc_bookmark_target_count") or 0)
    return entries > 0 and pageref == entries and bookmarks >= pageref


def _phase111_front_slot_boundary_verified(
    pipeline_summary: dict[str, Any] | None,
    latest_output_manifest: dict[str, Any] | None,
) -> bool:
    summary = _phase111_summary_payload(pipeline_summary, latest_output_manifest)
    rendered = summary.get("front_slot_roles_rendered")
    missing = summary.get("front_slot_missing_roles")
    return (
        summary.get("front_slot_boundary_pass") is True
        and isinstance(rendered, list)
        and bool(rendered)
        and (missing == [] or missing is None)
    )



def _phase110_summary(
    report_summary: dict[str, Any],
    pipeline_summary: dict[str, Any] | None,
    template_parity_report: dict[str, Any] | None,
    pdf_gate_report: dict[str, Any] | None,
    source_semantic_model: dict[str, Any] | None,
    acceptance_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pipeline = pipeline_summary if isinstance(pipeline_summary, dict) else {}
    parity = template_parity_report if isinstance(template_parity_report, dict) else {}
    pdf_gate = pdf_gate_report if isinstance(pdf_gate_report, dict) else {}
    acceptance = acceptance_report if isinstance(acceptance_report, dict) else {}
    acceptance_summary = acceptance.get("summary") if isinstance(acceptance.get("summary"), dict) else {}
    source_summary = (source_semantic_model or {}).get("summary") if isinstance(source_semantic_model, dict) else {}
    if not isinstance(source_summary, dict):
        source_summary = {}
    source_metadata = (source_semantic_model or {}).get("metadata") if isinstance(source_semantic_model, dict) else {}
    if not isinstance(source_metadata, dict):
        source_metadata = {}
    return {
        "enabled": report_summary.get("mode") == "phase110_template_skeleton" or bool(pipeline),
        "status": pipeline.get("status") or report_summary.get("status"),
        "parity_status": parity.get("status") or ((report_summary.get("phase110") or {}).get("parity_status") if isinstance(report_summary.get("phase110"), dict) else None),
        "pdf_gate_status": pdf_gate.get("status") or report_summary.get("pdf_gate_status"),
        "acceptance_status": acceptance.get("status") or pipeline.get("acceptance_status") or report_summary.get("acceptance_status"),
        "acceptance_deliverable": acceptance.get("deliverable")
        if "deliverable" in acceptance
        else pipeline.get("acceptance_deliverable", report_summary.get("acceptance_deliverable")),
        "acceptance_gate_status_counts": acceptance_summary.get("gate_status_counts")
        or pipeline.get("acceptance_gate_status_counts")
        or report_summary.get("acceptance_gate_status_counts"),
        "acceptance_report_recorded": bool(acceptance),
        "section_judgment_complete": acceptance_summary.get("section_judgment_complete")
        if "section_judgment_complete" in acceptance_summary
        else pipeline.get("section_judgment_complete", report_summary.get("section_judgment_complete")),
        "judged_section_node_count": acceptance_summary.get("judged_section_node_count")
        or pipeline.get("judged_section_node_count")
        or report_summary.get("judged_section_node_count"),
        "missing_section_judgment_count": acceptance_summary.get("missing_section_judgment_count")
        if "missing_section_judgment_count" in acceptance_summary
        else pipeline.get("missing_section_judgment_count", report_summary.get("missing_section_judgment_count")),
        "chapter_count": pipeline.get("chapter_count") or report_summary.get("chapter_count") or source_summary.get("chapter_count"),
        "section_node_count": pipeline.get("section_node_count") or report_summary.get("section_node_count") or source_summary.get("section_node_count"),
        "empty_section_node_count": pipeline.get("empty_section_node_count") or report_summary.get("empty_section_node_count") or source_summary.get("empty_section_node_count"),
        "section_content_warning_count": pipeline.get("section_content_warning_count")
        or report_summary.get("section_content_warning_count")
        or source_summary.get("section_content_warning_count"),
        "section_content_scope_counts": pipeline.get("section_content_scope_counts")
        or report_summary.get("section_content_scope_counts")
        or source_summary.get("section_content_scope_counts"),
        "section_content_judgment_status_counts": pipeline.get("section_content_judgment_status_counts")
        or report_summary.get("section_content_judgment_status_counts")
        or source_summary.get("section_content_judgment_status_counts"),
        "section_content_assignment_status": _phase110_check_status(pipeline, "section_content_assignment")
        or _phase110_check_status(parity, "source_section_content_assignment"),
        "objects_migrated": pipeline.get("objects_migrated") or report_summary.get("objects_migrated"),
        "risky_object_count": pipeline.get("risky_object_count") or report_summary.get("risky_object_count") or source_summary.get("risky_object_count"),
        "risky_object_policy_status": pipeline.get("risky_object_policy_status")
        or report_summary.get("risky_object_policy_status")
        or source_summary.get("risky_object_policy_status"),
        "risky_object_policy_action": pipeline.get("risky_object_policy_action")
        or report_summary.get("risky_object_policy_action")
        or source_summary.get("risky_object_policy_action"),
        "risky_object_counts": pipeline.get("risky_object_counts")
        or report_summary.get("risky_object_counts")
        or source_summary.get("risky_object_counts"),
        "skipped_risky_objects": pipeline.get("skipped_risky_objects") or report_summary.get("skipped_risky_objects"),
        "note_comment_parts_merged": pipeline.get("note_comment_parts_merged") or report_summary.get("note_comment_parts_merged"),
        "reference_anchor_policy": pipeline.get("reference_anchor_policy") or report_summary.get("reference_anchor_policy"),
        "list_numbering_policy": pipeline.get("list_numbering_policy") or report_summary.get("list_numbering_policy"),
        "list_numbering_paragraph_count": pipeline.get("list_numbering_paragraph_count")
        or report_summary.get("list_numbering_paragraph_count")
        or source_summary.get("list_numbering_paragraph_count"),
        "list_numbering_role_counts": pipeline.get("list_numbering_role_counts")
        or report_summary.get("list_numbering_role_counts")
        or source_summary.get("list_numbering_role_counts"),
        "list_numbering_policy_check_status": _phase110_check_status(pipeline, "list_numbering_policy")
        or _phase110_check_status(parity, "source_list_numbering_policy"),
        "caption_reference_policy": _caption_reference_summary_policy(
            pipeline.get("caption_reference_policy")
            or report_summary.get("caption_reference_policy")
            or source_metadata.get("caption_reference_policy")
        ),
        "caption_field_policy": pipeline.get("caption_field_policy") or report_summary.get("caption_field_policy"),
        "figure_caption_label_count": pipeline.get("figure_caption_label_count")
        or report_summary.get("figure_caption_label_count")
        or source_summary.get("figure_caption_label_count"),
        "table_caption_label_count": pipeline.get("table_caption_label_count")
        or report_summary.get("table_caption_label_count")
        or source_summary.get("table_caption_label_count"),
        "body_figure_reference_count": pipeline.get("body_figure_reference_count")
        or report_summary.get("body_figure_reference_count")
        or source_summary.get("body_figure_reference_count"),
        "body_table_reference_count": pipeline.get("body_table_reference_count")
        or report_summary.get("body_table_reference_count")
        or source_summary.get("body_table_reference_count"),
        "caption_sequence_field_count": pipeline.get("caption_sequence_field_count")
        or report_summary.get("caption_sequence_field_count")
        or source_summary.get("caption_sequence_field_count"),
        "unresolved_caption_reference_count": pipeline.get("unresolved_caption_reference_count")
        or report_summary.get("unresolved_caption_reference_count")
        or source_summary.get("unresolved_caption_reference_count"),
        "caption_reference_policy_check_status": _phase110_check_status(pipeline, "caption_reference_parity")
        or _phase110_check_status(parity, "source_caption_reference_policy"),
        "source_package_parts_copied": pipeline.get("source_package_parts_copied")
        or report_summary.get("source_package_parts_copied"),
        "source_sidecar_relationships_copied": pipeline.get("source_sidecar_relationships_copied")
        or report_summary.get("source_sidecar_relationships_copied"),
        "source_package_part_remap_count": pipeline.get("source_package_part_remap_count")
        or report_summary.get("source_package_part_remap_count"),
        "source_package_part_relationship_remap_count": pipeline.get("source_package_part_relationship_remap_count")
        or report_summary.get("source_package_part_relationship_remap_count"),
        "risky_object_policy_check_status": _phase110_check_status(pipeline, "risky_object_policy")
        or _phase110_check_status(parity, "source_risky_object_policy"),
        "parity_blocking_count": pipeline.get("parity_blocking_count") or report_summary.get("parity_blocking_count"),
        "parity_warning_count": pipeline.get("parity_warning_count") or report_summary.get("parity_warning_count"),
        "pdf_ok": pipeline.get("pdf_ok") if "pdf_ok" in pipeline else report_summary.get("pdf_ok"),
        "pipeline_summary_recorded": bool(pipeline),
        "template_parity_recorded": bool(parity),
        "pdf_gate_recorded": bool(pdf_gate),
        "source_semantic_model_recorded": bool(source_semantic_model),
    }


def _phase110_check_status(data: dict[str, Any], key_or_check_id: str) -> str | None:
    if not isinstance(data, dict):
        return None
    direct = data.get(key_or_check_id)
    if isinstance(direct, dict):
        return direct.get("status")
    checks = data.get("checks")
    if isinstance(checks, list):
        for item in checks:
            if isinstance(item, dict) and item.get("check_id") == key_or_check_id:
                return item.get("status")
    return None


def _delivery_manifest_summary(
    delivery_manifest: dict[str, Any] | None,
    latest_output_manifest: dict[str, Any] | None,
) -> dict[str, Any]:
    manifest = latest_output_manifest if latest_output_manifest else delivery_manifest
    if not isinstance(manifest, dict) or not manifest:
        return {
            "recorded": False,
            "latest_recorded": bool(latest_output_manifest),
            "task_recorded": bool(delivery_manifest),
        }
    phase110 = manifest.get("phase110") if isinstance(manifest.get("phase110"), dict) else {}
    phase111 = manifest.get("phase111") if isinstance(manifest.get("phase111"), dict) else {}
    return {
        "recorded": True,
        "latest_recorded": bool(latest_output_manifest),
        "task_recorded": bool(delivery_manifest),
        "schema_version": manifest.get("schema_version"),
        "mode": manifest.get("mode"),
        "status": manifest.get("status"),
        "deliverable": manifest.get("deliverable"),
        "acceptance_status": phase110.get("acceptance_status"),
        "pdf_gate_status": phase110.get("pdf_gate_status"),
        "section_judgment_complete": phase110.get("section_judgment_complete"),
        "section_node_count": phase110.get("section_node_count"),
        "judged_section_node_count": phase110.get("judged_section_node_count"),
        "missing_section_judgment_count": phase110.get(
            "missing_section_judgment_count",
            phase110.get("section_judgment_missing"),
        ),
        "parity_blocking_count": phase110.get("parity_blocking_count"),
        "phase111_pipeline_status": phase111.get("pipeline_status"),
        "phase111_package_validation_status": phase111.get("package_validation_status"),
        "phase111_render_status": phase111.get("render_status"),
        "phase111_structural_qa_status": phase111.get("structural_qa_status"),
        "phase111_visual_qa_status": phase111.get("visual_qa_status"),
        "phase111_gemini_visual_qa_status": phase111.get("gemini_visual_qa_status"),
        "phase111_official_gate_status": phase111.get("official_gate_status"),
        "phase111_visual_qa_required_for_pass": phase111.get("visual_qa_required_for_pass"),
        "phase111_content_lock_status": phase111.get("content_lock_status"),
        "phase111_content_lock_source_status": phase111.get("content_lock_source_status"),
        "phase111_content_lock_fallback_used": phase111.get("content_lock_fallback_used"),
        "phase111_structure_index_status": phase111.get("structure_index_status"),
        "phase111_structure_index_recorded": phase111.get("structure_index_recorded"),
        "phase111_front_section_evidence_status": phase111.get("front_section_evidence_status"),
        "phase111_front_section_evidence_recorded": phase111.get("front_section_evidence_recorded"),
        "phase111_repair_plan_source": phase111.get("repair_plan_source"),
        "phase111_gemini_repair_plan_enabled": phase111.get("gemini_repair_plan_enabled"),
        "phase111_ai_mode": phase111.get("ai_mode"),
        "phase111_cover_mapping_mode": phase111.get("cover_mapping_mode"),
        "phase111_front_template_mode": phase111.get("front_template_mode"),
        "phase111_front_slot_count": phase111.get("front_slot_count"),
        "phase111_front_slot_roles": phase111.get("front_slot_roles"),
        "phase111_front_slot_cover_detected": phase111.get("front_slot_cover_detected"),
        "phase111_front_slot_toc_detected": phase111.get("front_slot_toc_detected"),
        "phase111_front_slot_boundary_pass": phase111.get("front_slot_boundary_pass"),
        "phase111_front_slot_roles_rendered": phase111.get("front_slot_roles_rendered"),
        "phase111_front_slot_missing_roles": phase111.get("front_slot_missing_roles"),
        "phase111_front_matter_boundary_policy": phase111.get("front_matter_boundary_policy"),
        "phase111_after_cn_abstract_boundary_policy": phase111.get("after_cn_abstract_boundary_policy"),
        "phase111_after_en_abstract_boundary_policy": phase111.get("after_en_abstract_boundary_policy"),
        "phase111_body_start_break_policy": phase111.get("body_start_break_policy"),
        "phase111_between_chapters_boundary_policy": phase111.get("between_chapters_boundary_policy"),
        "phase111_reference_start_break_policy": phase111.get("reference_start_break_policy"),
        "phase111_toc_static_entry_count": phase111.get("toc_static_entry_count"),
        "phase111_toc_static_pageref_count": phase111.get("toc_static_pageref_count"),
        "phase111_toc_bookmark_target_count": phase111.get("toc_bookmark_target_count"),
        "phase111_render_round_count": phase111.get("render_round_count"),
    }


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


def _template_first_summary(snapshot: dict[str, Any], report_summary: dict[str, Any]) -> dict[str, Any]:
    tf = report_summary.get("template_first_rebuild") if isinstance(report_summary.get("template_first_rebuild"), dict) else {}
    rebuild_runs = snapshot.get("rebuild_runs") if isinstance(snapshot.get("rebuild_runs"), list) else []
    return {
        "enabled": report_summary.get("mode") == "template_first_rebuild",
        "status": tf.get("status") or report_summary.get("rebuild_status"),
        "content_block_count": report_summary.get("content_block_count") or tf.get("content_block_count"),
        "template_slot_count": report_summary.get("template_slot_count") or tf.get("template_slot_count"),
        "migration_action_count": report_summary.get("migration_action_count") or tf.get("migration_action_count"),
        "object_blocks_migrated": report_summary.get("object_blocks_migrated") or tf.get("object_blocks_migrated"),
        "object_blocks_deferred": report_summary.get("object_blocks_deferred") or tf.get("object_blocks_deferred"),
        "rebuild_run_count": len(rebuild_runs),
    }


def _diagnostic_summary(diagnostic_result: Any | None) -> dict[str, Any]:
    if diagnostic_result is None:
        return {"exported": False, "path": None, "redacted": None}
    path = Path(str(getattr(diagnostic_result, "file_path", "")))
    redacted = bool(getattr(diagnostic_result, "redacted", False)) and _diagnostic_bundle_is_redacted(path)
    return {
        "exported": path.is_file(),
        "path": str(path),
        "redacted": redacted,
        "diagnostic_id": getattr(diagnostic_result, "diagnostic_id", None),
    }


def _diagnostic_bundle_is_redacted(path: Path) -> bool:
    if not path.is_file() or path.suffix.lower() != ".zip":
        return False
    forbidden_name_suffixes = {".docx", ".docm"}
    forbidden_text = ["CHAT_MODEL_API_KEY", "ZA_GEMINI_API_KEY", "Authorization:", "<w:document", "<w:p", "word/document.xml"]
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if any(Path(name).suffix.lower() in forbidden_name_suffixes for name in names):
                return False
            for name in names:
                suffix = Path(name).suffix.lower()
                if suffix not in {".json", ".txt", ".md"}:
                    continue
                data = zf.read(name)[:200000].decode("utf-8", errors="ignore")
                if any(token in data for token in forbidden_text):
                    return False
    except Exception:
        return False
    return True


def _read_json_if_exists(path_value: str | Path | None) -> dict[str, Any]:
    if not path_value:
        return {}
    path = Path(path_value)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _has_rebuild_gate(snapshot: dict[str, Any], gate_name: str) -> bool:
    runs = snapshot.get("rebuild_runs") if isinstance(snapshot.get("rebuild_runs"), list) else []
    for row in runs:
        summary = row.get("summary_json") if isinstance(row, dict) else None
        if isinstance(summary, dict) and summary.get("gate") == gate_name:
            return True
    return False


def _is_file(path: Path | None) -> bool:
    return bool(path and path.is_file())


def _is_zip_docx(path: Path | None) -> bool | None:
    if path is None:
        return None
    return path.is_file() and zipfile.is_zipfile(path)


def _is_new_output_file(input_path: Path, output_path: Path | None) -> bool | None:
    if output_path is None:
        return None
    try:
        return output_path.resolve() != input_path.resolve()
    except Exception:
        return str(output_path) != str(input_path)


def _build_report(
    *,
    options: CorpusQaOptions,
    template_path: Path,
    corpus_dir: Path,
    output_dir: Path,
    db_path: Path,
    files: list[Path],
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    status_counts: dict[str, int] = {}
    report_status_counts: dict[str, int] = {}
    visual_status_counts: dict[str, int] = {}
    pdf_gate_status_counts: dict[str, int] = {}
    diagnostic_count = 0
    diagnostic_redacted_count = 0
    original_hash_unchanged = True
    template_hash_unchanged = True
    all_blocking_not_deliverable = True
    for result in results:
        status_counts[str(result.get("status"))] = status_counts.get(str(result.get("status")), 0) + 1
        report_status_counts[str(result.get("report_status"))] = report_status_counts.get(str(result.get("report_status")), 0) + 1
        visual_status = ((result.get("visual_review") or {}).get("status") if isinstance(result.get("visual_review"), dict) else None)
        if visual_status:
            visual_status_counts[str(visual_status)] = visual_status_counts.get(str(visual_status), 0) + 1
        pdf_status = ((result.get("pdf_gate") or {}).get("status") if isinstance(result.get("pdf_gate"), dict) else None)
        if pdf_status:
            pdf_gate_status_counts[str(pdf_status)] = pdf_gate_status_counts.get(str(pdf_status), 0) + 1
        diagnostic = result.get("diagnostic_bundle") if isinstance(result.get("diagnostic_bundle"), dict) else {}
        if diagnostic.get("exported"):
            diagnostic_count += 1
            if diagnostic.get("redacted"):
                diagnostic_redacted_count += 1
        hashes = result.get("hashes") if isinstance(result.get("hashes"), dict) else {}
        original_hash_unchanged = original_hash_unchanged and hashes.get("original_hash_unchanged") is not False
        template_hash_unchanged = template_hash_unchanged and hashes.get("template_hash_unchanged") is not False
        checks = result.get("checks") if isinstance(result.get("checks"), dict) else {}
        all_blocking_not_deliverable = all_blocking_not_deliverable and checks.get("blocking_not_deliverable") is not False
    failed_count = status_counts.get(TaskStatus.FAILED.value, 0)
    processed_count = len(results)
    mode = _mode(options)
    return {
        "schema_version": 1,
        "kind": "docx_corpus_qa",
        "mode": mode,
        "status": "PASS" if processed_count > 0 and failed_count == 0 else "FAIL",
        "created_at": utc_now_iso(),
        "summary": {
            "discovered_docx": len(files),
            "processed": processed_count,
            "failed": failed_count,
            "status_counts": status_counts,
            "report_status_counts": report_status_counts,
            "visual_status_counts": visual_status_counts,
            "pdf_gate_status_counts": pdf_gate_status_counts,
            "diagnostic_bundle_count": diagnostic_count,
            "diagnostic_bundle_redacted_count": diagnostic_redacted_count,
            "original_hash_unchanged": original_hash_unchanged,
            "template_hash_unchanged": template_hash_unchanged,
            "blocking_not_deliverable": all_blocking_not_deliverable,
        },
        "inputs": {
            "template": _redacted_file_record(template_path),
            "corpus_dir_name": corpus_dir.name if corpus_dir else None,
            "input_count": len(files),
            "explicit_inputs": bool(options.input_paths),
            "recursive": options.recursive,
            "max_files": options.max_files,
        },
        "options": {
            "template_first_rebuild": options.template_first_rebuild,
            "phase110_rebuild": options.phase110_rebuild,
            "phase110_pdf_gate": options.phase110_pdf_gate,
            "phase110_prefer_word_pdf": options.phase110_prefer_word_pdf,
            "phase111_rebuild": options.phase111_rebuild,
            "phase111_ai_mode": options.phase111_ai_mode,
            "phase111_cover_mapping_mode": options.phase111_cover_mapping_mode,
            "phase111_collect_vision_evidence": options.phase111_collect_vision_evidence,
            "phase111_render_extraction_pages": options.phase111_render_extraction_pages,
            "phase111_visual_qa": options.phase111_visual_qa,
            "phase111_gemini_visual_qa": options.phase111_gemini_visual_qa,
            "phase111_max_repair_rounds": options.phase111_max_repair_rounds,
            "phase111_prefer_word_pdf": options.phase111_prefer_word_pdf,
            "phase111_export_pdf": options.phase111_export_pdf,
            "visual_qa": options.visual_qa,
            "visual_qa_require_review": options.visual_qa_require_review,
            "review_docx": options.review_docx,
            "run_ooxml_validation": options.run_ooxml_validation,
            "export_diagnostic_bundle": options.export_diagnostic_bundle,
        },
        "storage": {
            "output_dir": str(output_dir),
            "db_path": str(db_path),
        },
        "results": results,
        "privacy": {
            "excludes": [
                "API keys",
                "environment values",
                "full thesis text",
                "full prompts",
                "raw OOXML",
                "submitted corpus contents",
            ],
            "included": [
                "file_name",
                "file_size",
                "file_sha256",
                "workflow_status",
                "aggregate_counts",
                "report_paths",
                "PDF/visual QA statuses",
                "diagnostic bundle path and redaction status",
            ],
        },
    }


def _redacted_file_record(path: Path) -> dict[str, Any]:
    path = path.resolve()
    return {
        "name": path.name,
        "size_bytes": path.stat().st_size if path.is_file() else None,
        "sha256": sha256_file(path),
    }


def _relative_or_none(value: Any) -> str | None:
    if not value:
        return None
    return str(value)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run local redacted QA over DOCX samples.")
    parser.add_argument("--template", type=Path, required=True, help="Template .docx path.")
    parser.add_argument("--corpus-dir", type=Path, help="Directory containing local thesis .docx samples.")
    parser.add_argument(
        "--input",
        dest="inputs",
        action="append",
        type=Path,
        default=[],
        help="Explicit thesis .docx input. Can be passed multiple times; avoids treating the template as a corpus sample.",
    )
    parser.add_argument("--output-dir", type=Path, default=Path("build") / "docx-corpus-qa")
    parser.add_argument("--report", type=Path, default=Path("build") / "docx-corpus-qa-report.json")
    parser.add_argument("--db-path", type=Path)
    parser.add_argument("--recursive", action="store_true")
    parser.add_argument("--max-files", type=int)
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("--review-docx", action="store_true")
    parser.add_argument("--run-ooxml-validation", action="store_true")
    parser.add_argument("--template-first", action="store_true", help="Run the legacy Template-First rebuild workflow instead of check-only QA.")
    parser.add_argument("--phase110", action="store_true", help="Run the Phase110 template-skeleton rebuild workflow.")
    parser.add_argument("--no-phase110-pdf-gate", action="store_true", help="Skip Phase110 PDF export/gate when --phase110 is used.")
    parser.add_argument("--phase110-no-word-pdf", action="store_true", help="Use LibreOffice-first PDF export for Phase110 instead of Word COM first.")
    parser.add_argument("--phase111", action="store_true", help="Run the Phase111 AI-first Markdown rebuild workflow.")
    parser.add_argument("--phase111-ai-mode", choices=["deterministic_fallback", "gemini"], default="gemini")
    parser.add_argument("--phase111-cover-mapping-mode", choices=["deterministic_fallback", "gemini"], default="gemini")
    parser.add_argument("--phase111-no-vision-evidence", action="store_true", help="With --phase111, skip PDF/page evidence collection for AI prompts.")
    parser.add_argument("--phase111-no-extraction-page-images", action="store_true", help="With --phase111, collect page text but skip rendered extraction images.")
    parser.add_argument("--phase111-no-visual-qa", action="store_true", help="With --phase111, skip local visual QA.")
    parser.add_argument("--phase111-no-gemini-visual-qa", action="store_true", help="With --phase111, skip optional Gemini visual QA diagnostics.")
    parser.add_argument("--phase111-no-pdf", action="store_true", help="With --phase111, skip PDF export.")
    parser.add_argument("--phase111-max-repair-rounds", type=int, default=2)
    parser.add_argument("--phase111-no-word-pdf", action="store_true", help="With --phase111, do not prefer Word COM for PDF export.")
    parser.add_argument("--visual-qa", action="store_true", help="Run Gemini/manual visual QA after PDF Gate in Template-First mode.")
    parser.add_argument(
        "--visual-qa-no-review",
        action="store_true",
        help="Record visual QA but do not pause for human visual-review confirmation.",
    )
    parser.add_argument("--diagnostic-bundle", action="store_true", help="Export a redacted diagnostic bundle for each processed task.")
    args = parser.parse_args()
    if not args.corpus_dir and not args.inputs:
        parser.error("Either --corpus-dir or at least one --input is required.")
    enabled_modes = [flag for flag in (args.template_first, args.phase110, args.phase111) if flag]
    if len(enabled_modes) > 1:
        parser.error("Only one of --template-first, --phase110, or --phase111 can be used.")
    return args


def main() -> int:
    args = _parse_args()
    report = run_corpus_qa(
        CorpusQaOptions(
            template_path=args.template,
            corpus_dir=args.corpus_dir,
            output_dir=args.output_dir,
            report_path=args.report,
            db_path=args.db_path,
            recursive=args.recursive,
            max_files=args.max_files,
            fail_fast=args.fail_fast,
            review_docx=args.review_docx,
            run_ooxml_validation=args.run_ooxml_validation,
            input_paths=tuple(args.inputs),
            template_first_rebuild=args.template_first,
            phase110_rebuild=args.phase110,
            phase110_pdf_gate=not args.no_phase110_pdf_gate,
            phase110_prefer_word_pdf=not args.phase110_no_word_pdf,
            phase111_rebuild=args.phase111,
            phase111_ai_mode=args.phase111_ai_mode,
            phase111_cover_mapping_mode=args.phase111_cover_mapping_mode,
            phase111_collect_vision_evidence=not args.phase111_no_vision_evidence,
            phase111_render_extraction_pages=not args.phase111_no_extraction_page_images,
            phase111_visual_qa=not args.phase111_no_visual_qa,
            phase111_gemini_visual_qa=not args.phase111_no_gemini_visual_qa,
            phase111_max_repair_rounds=args.phase111_max_repair_rounds,
            phase111_prefer_word_pdf=not args.phase111_no_word_pdf,
            phase111_export_pdf=not args.phase111_no_pdf,
            visual_qa=args.visual_qa,
            visual_qa_require_review=not args.visual_qa_no_review,
            export_diagnostic_bundle=args.diagnostic_bundle,
        )
    )
    print(
        "DOCX_CORPUS_QA_RESULT "
        + json.dumps(
            {
                "status": report["status"],
                "processed": report["summary"]["processed"],
                "failed": report["summary"]["failed"],
                "report": str(args.report),
                "mode": report.get("mode"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
