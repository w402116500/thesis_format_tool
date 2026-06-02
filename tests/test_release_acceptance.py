from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

from tools.packaging.release_acceptance import ReleaseAcceptanceOptions, run_release_acceptance
from tools.packaging.release_manifest import build_release_manifest


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_minimal_docx(path: Path, text: str = "Phase110 formatted output") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>""",
        )
        zf.writestr(
            "_rels/.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>""",
        )
        zf.writestr(
            "word/document.xml",
            f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p><w:sectPr/></w:body>
</w:document>""",
        )


def make_fake_release_acceptance_inputs(tmp_path: Path) -> dict[str, Path]:
    dist = tmp_path / "dist" / "ThesisFormatTool"
    dist.mkdir(parents=True)
    (dist / "ThesisFormatTool.exe").write_bytes(b"release acceptance exe")
    smoke_log = tmp_path / "packaged-smoke.txt"
    smoke_log.write_text(
        "THESIS_FORMAT_TOOL_SMOKE_OK "
        + json.dumps(
            {
                "ok": True,
                "window_title": "论文格式检查与自动修订工具",
                "stack_count": 7,
                "project_root": r"C:\release\ThesisFormatTool\_internal",
                "data_dir": r"C:\Users\Alice\AppData\Local\ThesisFormatTool\data",
                "checks": ["docx_tool", "sqlite", "provider"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    build_release_manifest(
        dist_dir=dist,
        smoke_output_path=smoke_log,
        smoke_exit_code=0,
        git_commit="abc1234",
        git_dirty=False,
        git_status_count=0,
        cwd=tmp_path,
    )
    manifest = dist / "release-manifest.json"
    release_qa = tmp_path / "build" / "release-qa-report.json"
    _write_json(
        release_qa,
        {
            "schema_version": 1,
            "status": "PASS",
            "checks": [{"name": "manifest", "ok": True}, {"name": "checksum", "ok": True}],
            "manifest_summary": {"build_smoke_ok": True, "build_smoke_skipped": False},
            "clean_smoke": {"skipped": False, "ok": True, "payload": {"stack_count": 7}},
            "privacy": {
                "excludes": ["api_keys", "env_values", "full_thesis_text", "full_prompts", "raw_ooxml"]
            },
        },
    )
    gui_seed = tmp_path / "build" / "gui-manual-qa-smoke-report.json"
    _write_json(
        gui_seed,
        {
            "schema_version": 1,
            "kind": "gui_manual_qa_seed_smoke",
            "status": "PASS",
            "summary": {"case_count": 5, "passed": 5, "failed": 0, "failed_cases": []},
        },
    )
    corpus = tmp_path / "build" / "docx-corpus-qa-report.json"
    _write_json(
        corpus,
        {
            "status": "PASS",
            "mode": "phase110_template_skeleton",
            "options": {"template_first_rebuild": False, "phase110_rebuild": True, "visual_qa": False},
            "summary": {
                "discovered_docx": 1,
                "processed": 1,
                "failed": 0,
                "visual_status_counts": {"UNAVAILABLE": 1},
                "pdf_gate_status_counts": {"WARNING": 1},
                "original_hash_unchanged": True,
                "template_hash_unchanged": True,
                "diagnostic_bundle_count": 1,
                "diagnostic_bundle_redacted_count": 1,
                "blocking_not_deliverable": True,
            },
            "results": [
                {
                    "delivery_manifest": {
                        "recorded": True,
                        "schema_version": "workflow_delivery_manifest.v1",
                        "mode": "phase110_template_skeleton",
                        "status": "completed",
                        "deliverable": True,
                        "section_judgment_complete": True,
                        "parity_blocking_count": 0,
                    }
                }
            ],
        },
    )
    phase110_dir = tmp_path / "build" / "phase110-release-real" / "task_001"
    formatted_docx = phase110_dir / "formatted.docx"
    formatted_pdf = phase110_dir / "preview" / "formatted.pdf"
    pipeline_summary = phase110_dir / "phase110_pipeline_summary.json"
    pdf_gate_report = phase110_dir / "phase110_pdf_gate_report.json"
    acceptance_report = phase110_dir / "phase110_acceptance_report.json"
    delivery_manifest = phase110_dir / "delivery_manifest.json"
    latest_output = tmp_path / "build" / "phase110-release-real" / "latest-output.json"
    _write_minimal_docx(formatted_docx)
    formatted_pdf.parent.mkdir(parents=True, exist_ok=True)
    formatted_pdf.write_bytes(b"%PDF-1.4\n% phase110 fake pdf\n")
    _write_json(
        pipeline_summary,
        {
            "task_id": "task_001",
            "mode": "phase110_template_skeleton",
            "status": "PASS",
            "deliverable": True,
            "formatted_docx": str(formatted_docx),
            "phase110_pdf_gate_report": str(pdf_gate_report),
            "phase110_acceptance_report": str(acceptance_report),
            "section_node_count": 8,
            "judged_section_node_count": 8,
            "missing_section_judgment_count": 0,
            "section_judgment_complete": True,
            "pdf_gate_status": "PASS",
            "parity_blocking_count": 0,
            "parity_warning_count": 0,
        },
    )
    _write_json(
        pdf_gate_report,
        {
            "schema_version": "phase110_pdf_gate.v1",
            "status": "PASS",
            "summary": {
                "status": "PASS",
                "blocking_count": 0,
                "warning_count": 0,
                "ready_for_delivery_pdf": True,
            },
        },
    )
    _write_json(
        acceptance_report,
        {
            "schema_version": "phase110_acceptance.v1",
            "status": "PASS",
            "deliverable": True,
            "summary": {
                "status": "PASS",
                "deliverable": True,
                "gate_status_counts": {"PASS": 8},
                "blocking_count": 0,
                "warning_count": 0,
                "section_node_count": 8,
                "judged_section_node_count": 8,
                "missing_section_judgment_count": 0,
                "section_judgment_complete": True,
            },
        },
    )
    latest_payload = {
        "schema_version": "workflow_delivery_manifest.v1",
        "task_id": "task_001",
        "mode": "phase110_template_skeleton",
        "status": "completed",
        "deliverable": True,
        "output_dir": str(phase110_dir),
        "outputs": {
            "formatted_docx": str(formatted_docx),
            "formatted_pdf": str(formatted_pdf),
            "preview_pdf": str(formatted_pdf),
            "phase110_pipeline_summary": str(pipeline_summary),
            "phase110_pdf_gate_report": str(pdf_gate_report),
            "phase110_acceptance_report": str(acceptance_report),
            "delivery_manifest": str(delivery_manifest),
            "latest_output_manifest": str(latest_output),
        },
        "latest_deliverable": {
            "formatted_docx": str(formatted_docx),
            "formatted_pdf": str(formatted_pdf),
            "summary_path": str(pipeline_summary),
        },
        "phase110": {
            "acceptance_status": "PASS",
            "acceptance_deliverable": True,
            "section_judgment_complete": True,
            "section_node_count": 8,
            "judged_section_node_count": 8,
            "missing_section_judgment_count": 0,
            "pdf_gate_status": "PASS",
            "parity_warning_count": 0,
            "parity_blocking_count": 0,
        },
    }
    _write_json(delivery_manifest, latest_payload)
    _write_json(latest_output, latest_payload)
    phase111_dir = tmp_path / "build" / "phase111-workflow-check-real" / "task_111"
    phase111_formatted_docx = phase111_dir / "formatted.docx"
    phase111_formatted_pdf = phase111_dir / "formatted.pdf"
    phase111_pipeline_summary = phase111_dir / "phase111_pipeline_summary.json"
    phase111_structural_qa = phase111_dir / "render_rounds" / "round_2" / "structural_qa.json"
    phase111_visual_qa = phase111_dir / "render_rounds" / "round_2" / "visual_qa" / "visual_qa.json"
    phase111_cover_mapping = phase111_dir / "template_extracted" / "cover_mapping.json"
    phase111_cover_mapping_result = phase111_dir / "template_extracted" / "cover_mapping_result.json"
    phase111_delivery_manifest = phase111_dir / "delivery_manifest.json"
    phase111_latest_output = tmp_path / "build" / "phase111-workflow-check-real" / "latest-output.json"
    _write_minimal_docx(phase111_formatted_docx, text="Phase111 formatted output")
    phase111_formatted_pdf.parent.mkdir(parents=True, exist_ok=True)
    phase111_formatted_pdf.write_bytes(b"%PDF-1.4\n% phase111 fake pdf\n")
    _write_json(phase111_structural_qa, {"schema_version": "phase111_structural_qa.v1", "status": "PASS", "summary": {"blocking_count": 0, "warning_count": 0}})
    _write_json(phase111_visual_qa, {"schema_version": "phase111_visual_qa.v1", "status": "PASS", "summary": {"blocking_count": 0, "warning_count": 0}})
    _write_json(phase111_cover_mapping, {"schema_version": "phase111_cover_mapping.v1", "replacements": []})
    _write_json(phase111_cover_mapping_result, {"schema_version": "phase111_cover_mapping_result.v1", "status": "PASS"})
    phase111_summary_payload = {
        "status": "PASS",
        "package_validation_status": "PASS",
        "render_status": "PASS",
        "field_refresh_status": "WARN",
        "structural_qa_status": "PASS",
        "visual_qa_status": "PASS",
        "gemini_visual_qa_status": "PASS",
        "official_gate_status": "PASS",
        "visual_qa_required_for_pass": True,
        "content_lock_status": "PASS",
        "content_lock_source_status": "PASS",
        "content_lock_fallback_used": False,
        "content_lock_issue_count": 0,
        "structure_index_status": "PASS",
        "structure_index_recorded": True,
        "front_section_evidence_status": "PASS",
        "front_section_evidence_recorded": True,
        "repair_plan_source": "deterministic_qa_issue_mapping",
        "gemini_repair_plan_enabled": False,
        "pdf_export_ok": True,
        "ai_mode": "gemini",
        "cover_mapping_mode": "gemini",
        "cover_mapping_source": "gemini",
        "cover_mapping_ai_status": "PASS",
        "cover_mapping_status": "PASS",
        "front_template_mode": "reference_cover_ai_mapped",
        "front_slot_count": 4,
        "front_slot_roles": ["cover", "abstract_cn", "toc", "body"],
        "front_slot_cover_detected": True,
        "front_slot_toc_detected": True,
        "front_slot_boundary_pass": True,
        "front_slot_roles_rendered": ["cover", "abstract_cn", "toc", "body"],
        "front_slot_missing_roles": [],
        "front_matter_boundary_policy": "page_break",
        "body_start_break_policy": "section_break_next_page",
        "between_chapters_boundary_policy": "page_break",
        "reference_start_break_policy": "page_break",
        "toc_static_entry_count": 7,
        "toc_static_pageref_count": 7,
        "toc_bookmark_target_count": 7,
        "render_round_count": 2,
        "repair_execution_count": 1,
        "repair_applied_count": 1,
        "table_count": 30,
        "image_count": 57,
        "equation_count": 2,
    }
    _write_json(
        phase111_pipeline_summary,
        {
            "status": "PASS",
            "task_id": "task_111",
            "output_dir": str(phase111_dir),
            "summary": phase111_summary_payload,
            "artifacts": {
                "formatted_docx": str(phase111_formatted_docx),
                "formatted_pdf": str(phase111_formatted_pdf),
                "structural_qa": str(phase111_structural_qa),
                "visual_qa": str(phase111_visual_qa),
            },
        },
    )
    phase111_latest_payload = {
        "schema_version": "workflow_delivery_manifest.v1",
        "task_id": "task_111",
        "mode": "phase111_ai_first",
        "status": "completed",
        "deliverable": True,
        "output_dir": str(phase111_dir),
        "outputs": {
            "formatted_docx": str(phase111_formatted_docx),
            "formatted_pdf": str(phase111_formatted_pdf),
            "phase111_pipeline_summary": str(phase111_pipeline_summary),
            "phase111_structural_qa": str(phase111_structural_qa),
            "phase111_visual_qa": str(phase111_visual_qa),
            "phase111_cover_mapping": str(phase111_cover_mapping),
            "phase111_cover_mapping_result": str(phase111_cover_mapping_result),
            "delivery_manifest": str(phase111_delivery_manifest),
            "latest_output_manifest": str(phase111_latest_output),
        },
        "latest_deliverable": {
            "formatted_docx": str(phase111_formatted_docx),
            "formatted_pdf": str(phase111_formatted_pdf),
            "latest_output_manifest": str(phase111_latest_output),
        },
        "phase111": {
            "pipeline_status": "PASS",
            "package_validation_status": "PASS",
            "render_status": "PASS",
            "structural_qa_status": "PASS",
            "visual_qa_status": "PASS",
            "gemini_visual_qa_status": "PASS",
            "official_gate_status": "PASS",
            "visual_qa_required_for_pass": True,
            "content_lock_status": "PASS",
            "content_lock_source_status": "PASS",
            "content_lock_fallback_used": False,
            "structure_index_status": "PASS",
            "structure_index_recorded": True,
            "front_section_evidence_status": "PASS",
            "front_section_evidence_recorded": True,
            "repair_plan_source": "deterministic_qa_issue_mapping",
            "gemini_repair_plan_enabled": False,
            "ai_mode": "gemini",
            "cover_mapping_mode": "gemini",
            "front_template_mode": "reference_cover_ai_mapped",
            "front_slot_count": 4,
            "front_slot_roles": ["cover", "abstract_cn", "toc", "body"],
            "front_slot_cover_detected": True,
            "front_slot_toc_detected": True,
            "front_slot_boundary_pass": True,
            "front_slot_roles_rendered": ["cover", "abstract_cn", "toc", "body"],
            "front_slot_missing_roles": [],
            "front_matter_boundary_policy": "page_break",
            "body_start_break_policy": "section_break_next_page",
            "between_chapters_boundary_policy": "page_break",
            "reference_start_break_policy": "page_break",
            "toc_static_entry_count": 7,
            "toc_static_pageref_count": 7,
            "toc_bookmark_target_count": 7,
            "render_round_count": 2,
        },
    }
    _write_json(phase111_delivery_manifest, phase111_latest_payload)
    _write_json(phase111_latest_output, phase111_latest_payload)
    phase111_corpus = tmp_path / "build" / "phase111-corpus-real-transformer-fixed-nogemini-visual" / "report.json"
    _write_json(
        phase111_corpus,
        {
            "schema_version": 1,
            "kind": "docx_corpus_qa",
            "status": "PASS",
            "mode": "phase111_ai_first",
            "options": {
                "template_first_rebuild": False,
                "phase110_rebuild": False,
                "phase111_rebuild": True,
                "phase111_ai_mode": "gemini",
                "phase111_cover_mapping_mode": "gemini",
                "phase111_gemini_visual_qa": False,
            },
            "summary": {
                "discovered_docx": 1,
                "processed": 1,
                "failed": 0,
                "visual_status_counts": {},
                "pdf_gate_status_counts": {},
                "original_hash_unchanged": True,
                "template_hash_unchanged": True,
                "diagnostic_bundle_count": 0,
                "diagnostic_bundle_redacted_count": 0,
                "blocking_not_deliverable": True,
            },
            "results": [
                {
                    "status": "completed",
                    "report_status": "PASS",
                    "checks": {
                        "formatted_docx_exists": True,
                        "formatted_docx_zip_valid": True,
                        "formatted_pdf_exists": True,
                    },
                    "outputs": {
                        "formatted_docx": str(phase111_formatted_docx),
                        "formatted_pdf": str(phase111_formatted_pdf),
                        "report_json": str(phase111_pipeline_summary),
                    },
                    "delivery_manifest": {
                        "recorded": True,
                        "latest_recorded": True,
                        "task_recorded": True,
                        "schema_version": "workflow_delivery_manifest.v1",
                        "mode": "phase111_ai_first",
                        "status": "completed",
                        "deliverable": True,
                        "phase111_pipeline_status": "PASS",
                        "phase111_package_validation_status": "PASS",
                        "phase111_render_status": "PASS",
                        "phase111_structural_qa_status": "PASS",
                        "phase111_visual_qa_status": "PASS",
                        "phase111_gemini_visual_qa_status": "SKIP",
                        "phase111_official_gate_status": "PASS",
                        "phase111_visual_qa_required_for_pass": True,
                        "phase111_content_lock_status": "PASS",
                        "phase111_content_lock_source_status": "PASS",
                        "phase111_content_lock_fallback_used": False,
                        "phase111_structure_index_status": "PASS",
                        "phase111_structure_index_recorded": True,
                        "phase111_front_section_evidence_status": "PASS",
                        "phase111_front_section_evidence_recorded": True,
                        "phase111_repair_plan_source": "deterministic_qa_issue_mapping",
                        "phase111_gemini_repair_plan_enabled": False,
                        "phase111_ai_mode": "gemini",
                        "phase111_cover_mapping_mode": "gemini",
                        "phase111_front_template_mode": "reference_cover_ai_mapped",
                        "phase111_front_slot_count": 4,
                        "phase111_front_slot_roles": ["cover", "abstract_cn", "toc", "body"],
                        "phase111_front_slot_cover_detected": True,
                        "phase111_front_slot_toc_detected": True,
                        "phase111_front_slot_boundary_pass": True,
                        "phase111_front_slot_roles_rendered": ["cover", "abstract_cn", "toc", "body"],
                        "phase111_front_slot_missing_roles": [],
                        "phase111_front_matter_boundary_policy": "page_break",
                        "phase111_body_start_break_policy": "section_break_next_page",
                        "phase111_between_chapters_boundary_policy": "page_break",
                        "phase111_reference_start_break_policy": "page_break",
                        "phase111_toc_static_entry_count": 7,
                        "phase111_toc_static_pageref_count": 7,
                        "phase111_toc_bookmark_target_count": 7,
                    },
                    "phase111": {
                        "enabled": True,
                        "status": "PASS",
                        "package_validation_status": "PASS",
                        "render_status": "PASS",
                        "structural_qa_status": "PASS",
                        "visual_qa_status": "PASS",
                        "gemini_visual_qa_status": "SKIP",
                        "official_gate_status": "PASS",
                        "visual_qa_required_for_pass": True,
                        "content_lock_status": "PASS",
                        "content_lock_source_status": "PASS",
                        "content_lock_fallback_used": False,
                        "structure_index_status": "PASS",
                        "structure_index_recorded": True,
                        "front_section_evidence_status": "PASS",
                        "front_section_evidence_recorded": True,
                        "repair_plan_source": "deterministic_qa_issue_mapping",
                        "gemini_repair_plan_enabled": False,
                        "pdf_export_ok": True,
                        "ai_mode": "gemini",
                        "cover_mapping_mode": "gemini",
                        "cover_mapping_source": "gemini",
                        "cover_mapping_status": "PASS",
                        "cover_mapping_ai_status": "PASS",
                        "front_template_mode": "reference_cover_ai_mapped",
                        "front_slot_count": 4,
                        "front_slot_roles": ["cover", "abstract_cn", "toc", "body"],
                        "front_slot_cover_detected": True,
                        "front_slot_toc_detected": True,
                        "front_slot_boundary_pass": True,
                        "front_slot_roles_rendered": ["cover", "abstract_cn", "toc", "body"],
                        "front_slot_missing_roles": [],
                        "front_matter_boundary_policy": "page_break",
                        "body_start_break_policy": "section_break_next_page",
                        "between_chapters_boundary_policy": "page_break",
                        "reference_start_break_policy": "page_break",
                        "toc_static_entry_count": 7,
                        "toc_static_pageref_count": 7,
                        "toc_bookmark_target_count": 7,
                        "pipeline_summary_recorded": True,
                        "structural_qa_recorded": True,
                        "visual_qa_recorded": True,
                        "template_profile_recorded": True,
                        "content_lock_recorded": True,
                        "content_lock_pass": True,
                        "structure_index_file_recorded": True,
                        "structure_index_evidence_recorded": True,
                        "front_section_evidence_file_recorded": True,
                        "front_section_evidence_verified": True,
                        "front_slot_profile_recorded": True,
                        "toc_fallback_pageref_recorded": True,
                        "front_slot_boundary_verified": True,
                    },
                }
            ],
        },
    )
    handoff = tmp_path / "build" / "gui-manual-qa" / "handoff.json"
    _write_json(
        handoff,
        {
            "schema_version": 1,
            "kind": "gui_manual_qa_handoff",
            "status": "READY_FOR_VISIBLE_QA",
            "smoke": {"status": "PASS", "case_count": 5, "passed": 5, "failed": 0},
            "docx_corpus_qa": {"status": "PASS", "mode": "template_first_rebuild", "processed": 1, "failed": 0},
        },
    )
    checklist = tmp_path / "build" / "manual-release-qa-checklist.md"
    checklist.parent.mkdir(parents=True, exist_ok=True)
    checklist.write_text(
        "\n".join(
            [
                "# Thesis Format Tool 手工发布验收清单",
                "GUI seed workflow smoke",
                "local DOCX corpus QA",
                "Phase110 latest-output",
                "Phase111 latest-output",
                "返回处理选项",
                "ZA_GEMINI",
                "diagnostic bundle privacy",
                "Provider 能力",
                "重新检测能力",
                "不可交付",
                "安装器场景",
            ]
        ),
        encoding="utf-8",
    )
    return {
        "manifest": manifest,
        "release_qa": release_qa,
        "gui_seed": gui_seed,
        "corpus": corpus,
        "phase111_corpus": phase111_corpus,
        "phase110_latest_output": latest_output,
        "phase111_latest_output": phase111_latest_output,
        "handoff": handoff,
        "checklist": checklist,
    }


def _make_acceptance_inputs(tmp_path: Path) -> dict[str, Path]:
    return make_fake_release_acceptance_inputs(tmp_path)


def test_release_acceptance_passes_with_complete_evidence(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    output_json = tmp_path / "build" / "release-acceptance.json"
    output_md = tmp_path / "build" / "release-acceptance.md"

    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=paths["release_qa"],
            manifest_path=paths["manifest"],
            gui_seed_smoke_report=paths["gui_seed"],
            docx_corpus_qa_report=paths["corpus"],
            phase111_docx_corpus_qa_report=paths["phase111_corpus"],
            phase110_latest_output_path=paths["phase110_latest_output"],
            phase111_latest_output_path=paths["phase111_latest_output"],
            handoff_json_path=paths["handoff"],
            checklist_path=paths["checklist"],
            output_json_path=output_json,
            output_markdown_path=output_md,
        )
    )

    assert report["status"] == "PASS"
    assert output_json.is_file()
    assert output_md.is_file()
    persisted = json.loads(output_json.read_text(encoding="utf-8"))
    assert persisted["status"] == "PASS"
    assert persisted["summaries"]["docx_corpus_qa"]["mode"] == "phase110_template_skeleton"
    assert persisted["summaries"]["phase111_docx_corpus_qa"]["mode"] == "phase111_ai_first"
    assert persisted["summaries"]["phase111_docx_corpus_qa"]["processed"] == 1
    assert persisted["summaries"]["phase110_latest_output"]["mode"] == "phase110_template_skeleton"
    assert persisted["summaries"]["phase110_latest_output"]["section_judgment_complete"] is True
    assert persisted["summaries"]["phase111_latest_output"]["mode"] == "phase111_ai_first"
    assert persisted["summaries"]["phase111_latest_output"]["structural_qa_status"] == "PASS"
    assert persisted["summaries"]["phase111_latest_output"]["cover_mapping_source"] == "gemini"
    assert persisted["summaries"]["phase111_latest_output"]["front_slot_count"] == 4
    assert persisted["summaries"]["phase111_latest_output"]["front_slot_boundary_pass"] is True
    assert persisted["summaries"]["phase111_latest_output"]["front_matter_boundary_policy"] == "page_break"
    assert persisted["summaries"]["phase111_latest_output"]["body_start_break_policy"] == "section_break_next_page"
    assert persisted["summaries"]["phase111_latest_output"]["toc_static_pageref_count"] == 7
    assert persisted["privacy_scan"]["ok"] is True
    check_names = {check["name"] for check in persisted["checks"]}
    assert "checksum_matches_manifest" in check_names
    assert "gui_handoff_real_docx_summary" in check_names
    assert "docx_corpus_phase110_delivery_manifests" in check_names
    assert "phase111_docx_corpus_delivery_manifests" in check_names
    assert "phase111_docx_corpus_boundary_policy_rendered" in check_names
    assert "phase111_docx_corpus_outputs_exist" in check_names
    assert "phase110_latest_output_schema" in check_names
    assert "phase110_section_judgment_complete" in check_names
    assert "phase111_latest_output_schema" in check_names
    assert "phase111_package_render_structural_visual_pass" in check_names
    assert "phase111_gemini_and_cover_mapping_pass" in check_names
    assert "phase111_front_slot_profile_recorded" in check_names
    assert "phase111_front_slot_boundary_verified" in check_names
    assert "phase111_boundary_policy_rendered" in check_names
    assert "phase111_toc_fallback_pageref_recorded" in check_names
    assert "manual_checklist_release_sections" in check_names
    checklist_check = next(check for check in persisted["checks"] if check["name"] == "manual_checklist_release_sections")
    assert checklist_check["ok"] is True
    assert "release-acceptance.json" in output_md.read_text(encoding="utf-8")


def test_release_acceptance_accepts_phase111_docx_corpus_mode(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    _write_json(
        paths["corpus"],
        {
            "status": "PASS",
            "mode": "phase111_ai_first",
            "options": {
                "template_first_rebuild": False,
                "phase110_rebuild": False,
                "phase111_rebuild": True,
                "phase111_ai_mode": "gemini",
                "phase111_cover_mapping_mode": "gemini",
            },
            "summary": {
                "discovered_docx": 1,
                "processed": 1,
                "failed": 0,
                "visual_status_counts": {},
                "pdf_gate_status_counts": {},
                "original_hash_unchanged": True,
                "template_hash_unchanged": True,
                "diagnostic_bundle_count": 1,
                "diagnostic_bundle_redacted_count": 1,
                "blocking_not_deliverable": True,
            },
            "results": [
                {
                    "delivery_manifest": {
                        "recorded": True,
                        "schema_version": "workflow_delivery_manifest.v1",
                        "mode": "phase111_ai_first",
                        "status": "completed",
                        "deliverable": True,
                        "phase111_pipeline_status": "PASS",
                        "phase111_structural_qa_status": "PASS",
                        "phase111_visual_qa_status": "PASS",
                        "phase111_official_gate_status": "PASS",
                        "phase111_visual_qa_required_for_pass": True,
                        "phase111_content_lock_status": "PASS",
                        "phase111_content_lock_source_status": "PASS",
                        "phase111_content_lock_fallback_used": False,
                        "phase111_structure_index_status": "PASS",
                        "phase111_structure_index_recorded": True,
                        "phase111_front_section_evidence_status": "PASS",
                        "phase111_front_section_evidence_recorded": True,
                        "phase111_repair_plan_source": "deterministic_qa_issue_mapping",
                        "phase111_gemini_repair_plan_enabled": False,
                        "phase111_front_slot_count": 4,
                        "phase111_front_slot_roles": ["cover", "abstract_cn", "toc", "body"],
                        "phase111_front_slot_cover_detected": True,
                        "phase111_front_slot_toc_detected": True,
                        "phase111_front_slot_boundary_pass": True,
                        "phase111_front_slot_roles_rendered": ["cover", "abstract_cn", "toc", "body"],
                        "phase111_front_slot_missing_roles": [],
                        "phase111_toc_static_entry_count": 7,
                        "phase111_toc_static_pageref_count": 7,
                        "phase111_toc_bookmark_target_count": 7,
                    },
                    "phase111": {
                        "enabled": True,
                        "status": "PASS",
                        "pipeline_summary_recorded": True,
                        "structural_qa_recorded": True,
                        "visual_qa_recorded": True,
                        "content_lock_pass": True,
                        "structure_index_evidence_recorded": True,
                        "front_section_evidence_verified": True,
                        "repair_plan_source": "deterministic_qa_issue_mapping",
                        "gemini_repair_plan_enabled": False,
                        "front_slot_profile_recorded": True,
                        "toc_fallback_pageref_recorded": True,
                        "front_slot_boundary_verified": True,
                    },
                }
            ],
        },
    )

    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=paths["release_qa"],
            manifest_path=paths["manifest"],
            gui_seed_smoke_report=paths["gui_seed"],
            docx_corpus_qa_report=paths["corpus"],
            phase111_docx_corpus_qa_report=paths["phase111_corpus"],
            phase110_latest_output_path=paths["phase110_latest_output"],
            phase111_latest_output_path=paths["phase111_latest_output"],
            handoff_json_path=paths["handoff"],
            checklist_path=paths["checklist"],
            output_json_path=tmp_path / "release-acceptance.json",
            output_markdown_path=None,
        )
    )

    assert report["status"] == "PASS"
    check = next(item for item in report["checks"] if item["name"] == "docx_corpus_phase111_delivery_manifests")
    assert check["ok"] is True


def test_release_acceptance_fails_phase111_docx_corpus_without_front_slot_boundary(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    corpus = {
        "status": "PASS",
        "mode": "phase111_ai_first",
        "options": {"template_first_rebuild": False, "phase110_rebuild": False, "phase111_rebuild": True},
        "summary": {
            "discovered_docx": 1,
            "processed": 1,
            "failed": 0,
            "original_hash_unchanged": True,
            "template_hash_unchanged": True,
            "diagnostic_bundle_count": 1,
            "diagnostic_bundle_redacted_count": 1,
            "blocking_not_deliverable": True,
        },
        "results": [
            {
                "delivery_manifest": {
                    "recorded": True,
                    "schema_version": "workflow_delivery_manifest.v1",
                    "mode": "phase111_ai_first",
                    "status": "completed",
                    "deliverable": True,
                    "phase111_pipeline_status": "PASS",
                    "phase111_structural_qa_status": "PASS",
                    "phase111_visual_qa_status": "PASS",
                },
                "phase111": {
                    "enabled": True,
                    "status": "PASS",
                    "pipeline_summary_recorded": True,
                    "structural_qa_recorded": True,
                    "visual_qa_recorded": True,
                    "front_slot_profile_recorded": True,
                    "toc_fallback_pageref_recorded": True,
                    "front_slot_boundary_verified": False,
                },
            }
        ],
    }
    _write_json(paths["corpus"], corpus)

    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=paths["release_qa"],
            manifest_path=paths["manifest"],
            gui_seed_smoke_report=paths["gui_seed"],
            docx_corpus_qa_report=paths["corpus"],
            phase111_docx_corpus_qa_report=paths["phase111_corpus"],
            phase110_latest_output_path=paths["phase110_latest_output"],
            phase111_latest_output_path=paths["phase111_latest_output"],
            handoff_json_path=paths["handoff"],
            checklist_path=paths["checklist"],
            output_json_path=tmp_path / "release-acceptance.json",
            output_markdown_path=None,
        )
    )

    assert report["status"] == "FAIL"
    check = next(item for item in report["checks"] if item["name"] == "docx_corpus_phase111_delivery_manifests")
    assert check["ok"] is False


def test_release_acceptance_fails_independent_phase111_corpus_without_pageref(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    corpus = json.loads(paths["phase111_corpus"].read_text(encoding="utf-8"))
    case = corpus["results"][0]
    case["phase111"]["toc_fallback_pageref_recorded"] = False
    case["phase111"]["toc_static_pageref_count"] = 0
    case["delivery_manifest"]["phase111_toc_static_pageref_count"] = 0
    paths["phase111_corpus"].write_text(json.dumps(corpus, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=paths["release_qa"],
            manifest_path=paths["manifest"],
            gui_seed_smoke_report=paths["gui_seed"],
            docx_corpus_qa_report=paths["corpus"],
            phase111_docx_corpus_qa_report=paths["phase111_corpus"],
            phase110_latest_output_path=paths["phase110_latest_output"],
            phase111_latest_output_path=paths["phase111_latest_output"],
            handoff_json_path=paths["handoff"],
            checklist_path=paths["checklist"],
            output_json_path=tmp_path / "release-acceptance.json",
            output_markdown_path=None,
        )
    )

    assert report["status"] == "FAIL"
    check = next(item for item in report["checks"] if item["name"] == "phase111_docx_corpus_delivery_manifests")
    assert check["ok"] is False


def test_release_acceptance_fails_independent_phase111_corpus_without_boundary_policy(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    corpus = json.loads(paths["phase111_corpus"].read_text(encoding="utf-8"))
    case = corpus["results"][0]
    case["phase111"]["body_start_break_policy"] = None
    paths["phase111_corpus"].write_text(json.dumps(corpus, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=paths["release_qa"],
            manifest_path=paths["manifest"],
            gui_seed_smoke_report=paths["gui_seed"],
            docx_corpus_qa_report=paths["corpus"],
            phase111_docx_corpus_qa_report=paths["phase111_corpus"],
            phase110_latest_output_path=paths["phase110_latest_output"],
            phase111_latest_output_path=paths["phase111_latest_output"],
            handoff_json_path=paths["handoff"],
            checklist_path=paths["checklist"],
            output_json_path=tmp_path / "release-acceptance.json",
            output_markdown_path=None,
        )
    )

    assert report["status"] == "FAIL"
    check = next(item for item in report["checks"] if item["name"] == "phase111_docx_corpus_boundary_policy_rendered")
    assert check["ok"] is False


def test_release_acceptance_fails_independent_phase111_corpus_when_visual_not_pass(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    corpus = json.loads(paths["phase111_corpus"].read_text(encoding="utf-8"))
    corpus["results"][0]["delivery_manifest"]["phase111_visual_qa_status"] = "FAIL"
    corpus["results"][0]["phase111"]["visual_qa_status"] = "FAIL"
    paths["phase111_corpus"].write_text(json.dumps(corpus, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=paths["release_qa"],
            manifest_path=paths["manifest"],
            gui_seed_smoke_report=paths["gui_seed"],
            docx_corpus_qa_report=paths["corpus"],
            phase111_docx_corpus_qa_report=paths["phase111_corpus"],
            phase110_latest_output_path=paths["phase110_latest_output"],
            phase111_latest_output_path=paths["phase111_latest_output"],
            handoff_json_path=paths["handoff"],
            checklist_path=paths["checklist"],
            output_json_path=tmp_path / "release-acceptance.json",
            output_markdown_path=None,
        )
    )

    assert report["status"] == "FAIL"
    check = next(item for item in report["checks"] if item["name"] == "phase111_docx_corpus_delivery_manifests")
    assert check["ok"] is False


def test_release_acceptance_fails_on_privacy_token(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    paths["handoff"].write_text(paths["handoff"].read_text(encoding="utf-8") + "\nsecret-value\n", encoding="utf-8")

    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=paths["release_qa"],
            manifest_path=paths["manifest"],
            gui_seed_smoke_report=paths["gui_seed"],
            docx_corpus_qa_report=paths["corpus"],
            phase111_docx_corpus_qa_report=paths["phase111_corpus"],
            phase110_latest_output_path=paths["phase110_latest_output"],
            phase111_latest_output_path=paths["phase111_latest_output"],
            handoff_json_path=paths["handoff"],
            checklist_path=paths["checklist"],
            output_json_path=tmp_path / "release-acceptance.json",
            output_markdown_path=None,
        )
    )

    assert report["status"] == "FAIL"
    privacy = next(check for check in report["checks"] if check["name"] == "privacy_scan")
    assert privacy["ok"] is False
    assert privacy["details"]["issues"]


def test_release_acceptance_fails_when_phase110_section_judgment_incomplete(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    latest = json.loads(paths["phase110_latest_output"].read_text(encoding="utf-8"))
    latest["phase110"]["section_judgment_complete"] = False
    latest["phase110"]["judged_section_node_count"] = 7
    latest["phase110"]["missing_section_judgment_count"] = 1
    paths["phase110_latest_output"].write_text(json.dumps(latest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=paths["release_qa"],
            manifest_path=paths["manifest"],
            gui_seed_smoke_report=paths["gui_seed"],
            docx_corpus_qa_report=paths["corpus"],
            phase111_docx_corpus_qa_report=paths["phase111_corpus"],
            phase110_latest_output_path=paths["phase110_latest_output"],
            phase111_latest_output_path=paths["phase111_latest_output"],
            handoff_json_path=paths["handoff"],
            checklist_path=paths["checklist"],
            output_json_path=tmp_path / "release-acceptance.json",
            output_markdown_path=None,
        )
    )

    assert report["status"] == "FAIL"
    check = next(item for item in report["checks"] if item["name"] == "phase110_section_judgment_complete")
    assert check["ok"] is False
    assert check["details"]["missing_section_judgment_count"] == 1


def test_release_acceptance_fails_when_phase111_visual_gate_not_pass(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    latest = json.loads(paths["phase111_latest_output"].read_text(encoding="utf-8"))
    latest["phase111"]["visual_qa_status"] = "FAIL"
    paths["phase111_latest_output"].write_text(json.dumps(latest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=paths["release_qa"],
            manifest_path=paths["manifest"],
            gui_seed_smoke_report=paths["gui_seed"],
            docx_corpus_qa_report=paths["corpus"],
            phase111_docx_corpus_qa_report=paths["phase111_corpus"],
            phase110_latest_output_path=paths["phase110_latest_output"],
            phase111_latest_output_path=paths["phase111_latest_output"],
            handoff_json_path=paths["handoff"],
            checklist_path=paths["checklist"],
            output_json_path=tmp_path / "release-acceptance.json",
            output_markdown_path=None,
        )
    )

    assert report["status"] == "FAIL"
    check = next(item for item in report["checks"] if item["name"] == "phase111_package_render_structural_visual_pass")
    assert check["ok"] is False
    assert check["details"]["manifest_visual"] == "FAIL"


def test_release_acceptance_script_path_execution(tmp_path: Path) -> None:
    paths = _make_acceptance_inputs(tmp_path)
    output_json = tmp_path / "release-acceptance.json"
    output_md = tmp_path / "release-acceptance.md"

    completed = subprocess.run(
        [
            sys.executable,
            "tools/packaging/release_acceptance.py",
            "--release-qa-report",
            str(paths["release_qa"]),
            "--manifest",
            str(paths["manifest"]),
            "--gui-seed-smoke-report",
            str(paths["gui_seed"]),
            "--docx-corpus-qa-report",
            str(paths["corpus"]),
            "--phase111-docx-corpus-qa-report",
            str(paths["phase111_corpus"]),
            "--phase110-latest-output",
            str(paths["phase110_latest_output"]),
            "--phase111-latest-output",
            str(paths["phase111_latest_output"]),
            "--handoff-json",
            str(paths["handoff"]),
            "--checklist",
            str(paths["checklist"]),
            "--output-json",
            str(output_json),
            "--output-md",
            str(output_md),
        ],
        cwd=Path.cwd(),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert completed.returncode == 0, completed.stderr
    assert "RELEASE_ACCEPTANCE_RESULT" in completed.stdout
    assert json.loads(output_json.read_text(encoding="utf-8"))["status"] == "PASS"


def test_release_docs_include_acceptance_gate_command() -> None:
    docs = Path("docs/packaging_windows.md").read_text(encoding="utf-8")

    assert "tools/packaging/release_acceptance.py" in docs
    assert "release-acceptance.json" in docs
    assert "release-acceptance.md" in docs
    assert "发布验收汇总" in docs
    assert "--phase110-latest-output build/phase110-release-real/latest-output.json" in docs
    assert "--phase111-latest-output build/phase111-workflow-check-real/latest-output.json" in docs
    assert "Phase111 latest-output" in docs
    assert "workflow_delivery_manifest.v1" in docs
    assert "phase110_release_handoff.md" in docs


def test_phase110_source_manifest_documents_local_exclusions() -> None:
    manifest = Path("docs/phase110_source_manifest.md").read_text(encoding="utf-8")
    gitignore = Path(".gitignore").read_text(encoding="utf-8")

    assert "tools/rebuild/phase110_pipeline.py" in manifest
    assert "tools/packaging/release_acceptance.py" in manifest
    assert "docs/phase110_release_handoff.md" in manifest
    assert "build/release-acceptance.json" in manifest
    assert "docx/" in manifest
    assert "docx/" in gitignore
