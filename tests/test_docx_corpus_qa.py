from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tests.fixtures.docx_factory import create_complex_thesis_docx, create_corrupted_docx, create_minimal_docx
from tools.core.pdf_preview import PdfPreviewResult
from tools.qa.docx_corpus_qa import CorpusQaOptions, discover_docx_files, run_corpus_qa


def test_discover_docx_files_filters_temp_files_and_honors_limits(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    nested = corpus / "nested"
    nested.mkdir(parents=True)
    create_minimal_docx(corpus / "b.docx")
    create_minimal_docx(corpus / "a.docx")
    create_minimal_docx(nested / "c.docx")
    (corpus / "~$lock.docx").write_bytes(b"office lock")

    shallow = discover_docx_files(corpus, recursive=False)
    recursive = discover_docx_files(corpus, recursive=True, max_files=2)

    assert [path.name for path in shallow] == ["a.docx", "b.docx"]
    assert [path.name for path in recursive] == ["a.docx", "b.docx"]


def test_docx_corpus_qa_runs_check_only_and_writes_redacted_report(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    create_minimal_docx(
        corpus / "sample-one.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Normal"),
            ("这是正文段落。", "Normal"),
            ("图 1-1 系统结构", None),
        ],
    )
    create_complex_thesis_docx(corpus / "sample-two.docx", body_paragraph_count=4)
    output_dir = tmp_path / "qa-out"
    report_path = tmp_path / "corpus-report.json"

    report = run_corpus_qa(
        CorpusQaOptions(
            template_path=template,
            corpus_dir=corpus,
            output_dir=output_dir,
            report_path=report_path,
            max_files=None,
        )
    )

    assert report_path.exists()
    loaded = json.loads(report_path.read_text(encoding="utf-8"))
    assert loaded == report
    assert report["status"] == "PASS"
    assert report["summary"]["processed"] == 2
    assert report["summary"]["failed"] == 0
    assert report["inputs"]["template"]["name"] == "template.docx"
    assert all(item["status"] == "completed" for item in report["results"])
    assert all(item["outputs"]["formatted_docx"] is None for item in report["results"])
    assert all(item["outputs"]["report_html"] for item in report["results"])
    report_text = json.dumps(report, ensure_ascii=False)
    assert "这是正文段落" not in report_text
    assert "secret-value" not in report_text.lower()
    assert "api key" in report_text.lower()
    assert "raw OOXML" in report_text


def test_docx_corpus_qa_reports_corrupted_sample_without_overwriting(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    create_minimal_docx(corpus / "ok.docx", include_heading_styles=True)
    corrupted = create_corrupted_docx(corpus / "bad.docx")
    before = corrupted.read_bytes()

    report = run_corpus_qa(
        CorpusQaOptions(
            template_path=template,
            corpus_dir=corpus,
            output_dir=tmp_path / "qa-out",
            report_path=tmp_path / "report.json",
        )
    )

    assert report["status"] == "FAIL"
    assert report["summary"]["processed"] == 2
    assert report["summary"]["failed"] == 1
    failed = [item for item in report["results"] if item["status"] == "failed"]
    assert len(failed) == 1
    assert failed[0]["file"]["name"] == "bad.docx"
    assert "原文件未被覆盖" in failed[0]["message"]
    assert corrupted.read_bytes() == before


def test_docx_corpus_qa_script_path_execution(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    create_minimal_docx(corpus / "sample.docx", include_heading_styles=True)
    report = tmp_path / "script-report.json"

    completed = subprocess.run(
        [
            sys.executable,
            "tools/qa/docx_corpus_qa.py",
            "--template",
            str(template),
            "--corpus-dir",
            str(corpus),
            "--output-dir",
            str(tmp_path / "script-out"),
            "--report",
            str(report),
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    assert completed.returncode == 0
    assert "DOCX_CORPUS_QA_RESULT" in completed.stdout
    assert json.loads(report.read_text(encoding="utf-8"))["summary"]["processed"] == 1



def _fake_pdf_success(docx_path, *, output_dir=None, **_kwargs):
    pdf = Path(output_dir or Path(docx_path).parent) / f"{Path(docx_path).stem}.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4\n% corpus qa fake pdf\n")
    return PdfPreviewResult(
        ok=True,
        skipped=False,
        source_docx=str(docx_path),
        pdf_path=str(pdf),
        message="PDF 导出成功",
        provider="fake_pdf",
        attempts=[{"provider": "fake_pdf", "ok": True}],
    )


def test_docx_corpus_qa_template_first_records_full_regression_evidence(tmp_path: Path, monkeypatch) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("这是正文段落，不能出现在语料报告全文中。", "Normal"),
            ("参考文献", "Normal"),
        ],
    )
    thesis_before = thesis.read_bytes()
    template_before = template.read_bytes()
    monkeypatch.setattr("tools.app.task_service.convert_docx_to_pdf", _fake_pdf_success)

    report = run_corpus_qa(
        CorpusQaOptions(
            template_path=template,
            input_paths=(thesis,),
            output_dir=tmp_path / "qa-out",
            report_path=tmp_path / "report.json",
            review_docx=True,
            template_first_rebuild=True,
            visual_qa=True,
            visual_qa_require_review=True,
            export_diagnostic_bundle=True,
        )
    )

    assert report["mode"] == "template_first_rebuild"
    assert report["status"] == "PASS"
    assert report["summary"]["processed"] == 1
    assert report["summary"]["failed"] == 0
    assert report["summary"]["original_hash_unchanged"] is True
    assert report["summary"]["template_hash_unchanged"] is True
    assert report["summary"]["visual_status_counts"]["UNAVAILABLE"] == 1
    assert report["summary"]["pdf_gate_status_counts"]["PASS"] == 1
    assert report["summary"]["diagnostic_bundle_redacted_count"] == 1
    assert thesis.read_bytes() == thesis_before
    assert template.read_bytes() == template_before

    result = report["results"][0]
    checks = result["checks"]
    assert result["hashes"]["original_hash_unchanged"] is True
    assert checks["formatted_docx_exists"] is True
    assert checks["formatted_docx_zip_valid"] is True
    assert checks["formatted_docx_is_new_file"] is True
    assert checks["formatted_pdf_exists"] is True
    assert checks["report_json_exists"] is True
    assert checks["report_html_exists"] is True
    assert checks["review_docx_exists"] is True
    assert checks["position_summary_exists"] is True
    assert checks["pdf_gate_recorded"] is True
    assert checks["visual_review_recorded"] is True
    assert checks["diagnostic_bundle_redacted"] is True
    assert checks["template_global_format_scan_exists"] is True
    assert checks["input_global_format_scan_exists"] is True
    assert checks["formatted_global_format_scan_exists"] is True
    assert result["global_format_scan"]["recorded"] is True
    assert result["global_format_scan"]["template"]["defined_style_count"] >= 1
    assert result["global_format_scan"]["input"]["used_style_count"] >= 1
    assert result["global_format_scan"]["formatted"]["used_style_count"] >= 1
    assert result["pdf_gate"]["provider"] == "fake_pdf"
    assert result["visual_review"]["status"] == "UNAVAILABLE"
    assert result["visual_review"]["item_count"] == 1
    assert result["counts"]["review_items"] >= 1
    assert Path(result["outputs"]["formatted_docx"]).exists()
    assert zipfile.is_zipfile(result["outputs"]["formatted_docx"])
    assert Path(result["outputs"]["diagnostic_bundle"]).exists()
    assert Path(result["outputs"]["template_global_format_scan"]).exists()
    assert Path(result["outputs"]["input_global_format_scan"]).exists()
    assert Path(result["outputs"]["formatted_global_format_scan"]).exists()
    with zipfile.ZipFile(result["outputs"]["diagnostic_bundle"]) as zf:
        names = zf.namelist()
        assert not any(Path(name).suffix.lower() == ".docx" for name in names)
        bundle_text = "\n".join(
            zf.read(name).decode("utf-8", errors="ignore")
            for name in names
            if Path(name).suffix.lower() in {".json", ".txt", ".md"}
        )
    assert "CHAT_MODEL_API_KEY" not in bundle_text
    assert "ZA_GEMINI_API_KEY" not in bundle_text
    assert "<w:document" not in bundle_text
    report_text = json.dumps(report, ensure_ascii=False)
    assert "这是正文段落，不能出现在语料报告全文中" not in report_text
    assert "raw OOXML" in report_text


def test_docx_corpus_qa_explicit_inputs_do_not_process_template_file(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(tmp_path / "thesis.docx", include_heading_styles=True)
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    create_minimal_docx(corpus / "unused.docx", include_heading_styles=True)

    report = run_corpus_qa(
        CorpusQaOptions(
            template_path=template,
            corpus_dir=corpus,
            input_paths=(thesis,),
            output_dir=tmp_path / "qa-out",
            report_path=tmp_path / "report.json",
        )
    )

    assert report["summary"]["processed"] == 1
    assert report["inputs"]["explicit_inputs"] is True
    assert report["results"][0]["file"]["name"] == "thesis.docx"



def test_docx_corpus_qa_rejects_template_as_explicit_input(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)

    with pytest.raises(ValueError, match="not the template file"):
        run_corpus_qa(
            CorpusQaOptions(
                template_path=template,
                input_paths=(template,),
                output_dir=tmp_path / "qa-out",
                report_path=tmp_path / "report.json",
            )
        )



def test_docx_corpus_qa_phase110_records_pipeline_evidence(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "phase110-thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("1.1 研究背景", "Heading2"),
            ("这是 Phase110 正文段落，不能出现在报告全文中。如图1所示。", "Normal"),
            ("图1 系统架构", "Normal"),
            ("参考文献", "Normal"),
        ],
    )
    thesis_before = thesis.read_bytes()
    template_before = template.read_bytes()

    report = run_corpus_qa(
        CorpusQaOptions(
            template_path=template,
            input_paths=(thesis,),
            output_dir=tmp_path / "qa-phase110-out",
            report_path=tmp_path / "phase110-report.json",
            review_docx=False,
            phase110_rebuild=True,
            phase110_pdf_gate=False,
        )
    )

    assert report["mode"] == "phase110_template_skeleton"
    assert report["status"] == "PASS"
    assert report["summary"]["processed"] == 1
    assert report["summary"]["failed"] == 0
    assert thesis.read_bytes() == thesis_before
    assert template.read_bytes() == template_before
    result = report["results"][0]
    assert result["report_status"] in {"PASS", "WARNING"}
    assert result["checks"]["formatted_docx_exists"] is True
    assert result["checks"]["formatted_docx_zip_valid"] is True
    assert result["checks"]["phase110_pipeline_summary_exists"] is True
    assert result["checks"]["phase110_template_parity_report_exists"] is True
    assert result["checks"]["phase110_source_semantic_model_exists"] is True
    assert result["checks"]["phase110_acceptance_report_exists"] is True
    assert result["checks"]["delivery_manifest_exists"] is True
    assert result["checks"]["latest_output_manifest_exists"] is True
    assert result["phase110"]["enabled"] is True
    assert result["phase110"]["acceptance_status"] in {"PASS", "WARNING"}
    assert result["phase110"]["acceptance_deliverable"] is True
    assert result["phase110"]["acceptance_report_recorded"] is True
    assert result["phase110"]["section_judgment_complete"] is True
    assert result["phase110"]["missing_section_judgment_count"] == 0
    assert result["phase110"]["section_node_count"] >= 2
    assert result["phase110"]["empty_section_node_count"] == 0
    assert result["phase110"]["section_content_warning_count"] == 0
    assert result["phase110"]["section_content_assignment_status"] == "PASS"
    assert result["phase110"]["section_content_scope_counts"]["direct"] >= 1
    assert result["phase110"]["risky_object_count"] == 0
    assert result["phase110"]["risky_object_policy_status"] == "PASS"
    assert result["phase110"]["risky_object_policy_check_status"] == "PASS"
    assert result["phase110"]["figure_caption_label_count"] == 1
    assert result["phase110"]["body_figure_reference_count"] == 1
    assert result["phase110"]["unresolved_caption_reference_count"] == 0
    assert result["phase110"]["caption_reference_policy_check_status"] == "PASS"
    assert result["phase110"]["pipeline_summary_recorded"] is True
    assert result["phase110"]["template_parity_recorded"] is True
    assert result["delivery_manifest"]["recorded"] is True
    assert result["delivery_manifest"]["latest_recorded"] is True
    assert result["delivery_manifest"]["mode"] == "phase110_template_skeleton"
    assert result["delivery_manifest"]["section_judgment_complete"] is True
    assert result["outputs"]["phase110_pipeline_summary"].endswith("phase110_pipeline_summary.json")
    assert result["outputs"]["phase110_source_semantic_model"].endswith("source_semantic_model.json")
    assert result["outputs"]["phase110_acceptance_report"].endswith("phase110_acceptance_report.json")
    assert result["outputs"]["latest_output_manifest"].endswith("latest-output.json")
    assert Path(result["outputs"]["phase110_acceptance_report"]).exists()
    assert Path(result["outputs"]["formatted_docx"]).exists()
    assert zipfile.is_zipfile(result["outputs"]["formatted_docx"])
    report_text = json.dumps(report, ensure_ascii=False)
    assert "这是 Phase110 正文段落" not in report_text



def _install_fake_phase111_pipeline(monkeypatch):
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class FakePhase111Result:
        status: str
        task_id: str
        output_dir: str
        summary: dict
        artifacts: dict

        def to_dict(self) -> dict:
            return {
                "status": self.status,
                "task_id": self.task_id,
                "output_dir": self.output_dir,
                "summary": self.summary,
                "artifacts": self.artifacts,
            }

    def fake_run_phase111_pipeline(**kwargs):
        task_dir = Path(kwargs["output_dir"]) / str(kwargs["task_id"])
        task_dir.mkdir(parents=True, exist_ok=True)
        formatted = create_minimal_docx(task_dir / "formatted.docx", include_heading_styles=True)
        pdf = task_dir / "formatted.pdf"
        pdf.write_bytes(b"%PDF-1.4\n% fake phase111 corpus pdf\n")
        normalized = task_dir / "normalized_md"
        normalized.mkdir()
        template_extracted = task_dir / "template_extracted"
        template_extracted.mkdir()
        template_profile = template_extracted / "template_profile.json"
        template_profile.write_text(
            json.dumps(
                {
                    "schema_version": "phase111_template_profile.v1",
                    "front_slot_profile": {
                        "summary": {
                            "slot_count": 4,
                            "detected_roles": ["cover", "abstract_cn", "toc", "body"],
                            "cover_detected": True,
                            "toc_detected": True,
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        cover_mapping = template_extracted / "cover_mapping.json"
        cover_mapping.write_text(json.dumps({"schema_version": "phase111_cover_mapping.v1", "replacements": []}, ensure_ascii=False), encoding="utf-8")
        cover_mapping_result = template_extracted / "cover_mapping_result.json"
        cover_mapping_result.write_text(json.dumps({"schema_version": "phase111_cover_mapping_result.v1", "status": "PASS"}, ensure_ascii=False), encoding="utf-8")
        round_dir = task_dir / "render_rounds" / "round_1"
        visual_dir = round_dir / "visual_qa"
        visual_dir.mkdir(parents=True)
        structural_qa = round_dir / "structural_qa.json"
        structural_qa.write_text(
            json.dumps(
                {
                    "schema_version": "phase111_structural_qa.v1",
                    "status": "PASS",
                    "summary": {
                        "front_slot_boundary_pass": True,
                        "front_slot_roles_rendered": ["cover", "abstract_cn", "toc", "body"],
                        "front_slot_missing_roles": [],
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        visual_qa = visual_dir / "visual_qa.json"
        visual_qa.write_text(json.dumps({"schema_version": "phase111_visual_qa.v1", "status": "PASS"}, ensure_ascii=False), encoding="utf-8")
        summary = {
            "status": "PASS",
            "package_validation_status": "PASS",
            "render_status": "PASS",
            "field_refresh_status": "WARN",
            "structural_qa_status": "PASS",
            "visual_qa_status": "PASS",
            "gemini_visual_qa_status": "PASS",
            "pdf_export_ok": True,
            "ai_mode": kwargs["ai_mode"],
            "cover_mapping_mode": kwargs["cover_mapping_mode"],
            "cover_mapping_source": kwargs["cover_mapping_mode"],
            "cover_mapping_status": "PASS",
            "cover_mapping_ai_status": "PASS" if kwargs["cover_mapping_mode"] == "gemini" else None,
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
            "render_round_count": 1,
            "repair_execution_count": 0,
            "repair_applied_count": 0,
            "chapter_count": 1,
            "table_count": 0,
            "image_count": 0,
            "formatted_page_count": 3,
            "source_page_count": 2,
        }
        artifacts = {
            "formatted_docx": str(formatted),
            "formatted_pdf": str(pdf),
            "normalized_md": str(normalized),
            "template_profile": str(template_profile),
            "cover_mapping": str(cover_mapping),
            "cover_mapping_result": str(cover_mapping_result),
            "structural_qa": str(structural_qa),
            "visual_qa": str(visual_qa),
        }
        result = FakePhase111Result("PASS", str(kwargs["task_id"]), str(task_dir), summary, artifacts)
        (task_dir / "phase111_pipeline_summary.json").write_text(json.dumps(result.to_dict(), ensure_ascii=False), encoding="utf-8")
        return result

    monkeypatch.setattr("tools.app.task_service.run_phase111_pipeline", fake_run_phase111_pipeline)


def test_docx_corpus_qa_phase111_records_pipeline_evidence(tmp_path: Path, monkeypatch) -> None:
    _install_fake_phase111_pipeline(monkeypatch)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "phase111-thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("这是 Phase111 正文段落，不能出现在报告全文中。", "Normal"),
            ("参考文献", "Normal"),
        ],
    )
    thesis_before = thesis.read_bytes()
    template_before = template.read_bytes()

    report = run_corpus_qa(
        CorpusQaOptions(
            template_path=template,
            input_paths=(thesis,),
            output_dir=tmp_path / "qa-phase111-out",
            report_path=tmp_path / "phase111-report.json",
            phase111_rebuild=True,
            phase111_ai_mode="deterministic_fallback",
            phase111_cover_mapping_mode="deterministic_fallback",
            phase111_collect_vision_evidence=False,
            phase111_render_extraction_pages=False,
            phase111_visual_qa=True,
            phase111_gemini_visual_qa=False,
            phase111_max_repair_rounds=1,
            phase111_export_pdf=True,
        )
    )

    assert report["mode"] == "phase111_ai_first"
    assert report["status"] == "PASS"
    assert report["options"]["phase111_rebuild"] is True
    assert report["options"]["phase111_ai_mode"] == "deterministic_fallback"
    assert report["summary"]["processed"] == 1
    assert report["summary"]["failed"] == 0
    assert thesis.read_bytes() == thesis_before
    assert template.read_bytes() == template_before
    result = report["results"][0]
    checks = result["checks"]
    assert result["report_status"] == "PASS"
    assert checks["formatted_docx_exists"] is True
    assert checks["formatted_docx_zip_valid"] is True
    assert checks["formatted_pdf_exists"] is True
    assert checks["phase111_pipeline_summary_exists"] is True
    assert checks["phase111_structural_qa_exists"] is True
    assert checks["phase111_visual_qa_exists"] is True
    assert checks["phase111_template_profile_exists"] is True
    assert checks["phase111_normalized_md_exists"] is True
    assert checks["phase111_cover_mapping_exists"] is True
    assert checks["phase111_cover_mapping_result_exists"] is True
    assert checks["phase111_front_slot_profile_recorded"] is True
    assert checks["phase111_toc_fallback_pageref_recorded"] is True
    assert checks["phase111_front_slot_boundary_verified"] is True
    assert checks["delivery_manifest_exists"] is True
    assert checks["latest_output_manifest_exists"] is True
    assert result["phase111"]["enabled"] is True
    assert result["phase111"]["status"] == "PASS"
    assert result["phase111"]["package_validation_status"] == "PASS"
    assert result["phase111"]["structural_qa_status"] == "PASS"
    assert result["phase111"]["visual_qa_status"] == "PASS"
    assert result["phase111"]["pipeline_summary_recorded"] is True
    assert result["phase111"]["structural_qa_recorded"] is True
    assert result["phase111"]["visual_qa_recorded"] is True
    assert result["phase111"]["front_slot_profile_recorded"] is True
    assert result["phase111"]["toc_fallback_pageref_recorded"] is True
    assert result["phase111"]["front_slot_boundary_verified"] is True
    assert result["phase111"]["front_slot_count"] == 4
    assert result["phase111"]["front_matter_boundary_policy"] == "page_break"
    assert result["phase111"]["body_start_break_policy"] == "section_break_next_page"
    assert result["phase111"]["toc_static_pageref_count"] == 7
    assert result["delivery_manifest"]["recorded"] is True
    assert result["delivery_manifest"]["mode"] == "phase111_ai_first"
    assert result["delivery_manifest"]["phase111_pipeline_status"] == "PASS"
    assert result["delivery_manifest"]["phase111_front_slot_boundary_pass"] is True
    assert result["delivery_manifest"]["phase111_front_matter_boundary_policy"] == "page_break"
    assert result["outputs"]["phase111_pipeline_summary"].endswith("phase111_pipeline_summary.json")
    assert result["outputs"]["phase111_structural_qa"].endswith("structural_qa.json")
    assert result["outputs"]["phase111_visual_qa"].endswith("visual_qa.json")
    assert result["outputs"]["latest_output_manifest"].endswith("latest-output.json")
    assert Path(result["outputs"]["formatted_docx"]).exists()
    assert zipfile.is_zipfile(result["outputs"]["formatted_docx"])
    report_text = json.dumps(report, ensure_ascii=False)
    assert "这是 Phase111 正文段落" not in report_text


def test_docx_corpus_qa_rejects_multiple_rebuild_modes(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(tmp_path / "thesis.docx", include_heading_styles=True)

    with pytest.raises(ValueError, match="Only one rebuild mode"):
        run_corpus_qa(
            CorpusQaOptions(
                template_path=template,
                input_paths=(thesis,),
                output_dir=tmp_path / "qa-out",
                report_path=tmp_path / "report.json",
                phase110_rebuild=True,
                phase111_rebuild=True,
            )
        )
