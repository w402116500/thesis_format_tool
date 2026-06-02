from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tools.qa.gui_manual_qa_handoff import GuiManualQaHandoffOptions, prepare_gui_manual_qa_handoff


def test_gui_manual_qa_handoff_prepares_seed_smoke_checklist_and_handoff(tmp_path: Path) -> None:
    seed_dir = tmp_path / "gui-manual-qa"
    checklist = tmp_path / "manual-release-qa-checklist.md"
    smoke_report = tmp_path / "gui-manual-qa-smoke-report.json"
    corpus_report = tmp_path / "docx-corpus-qa-report.json"
    phase110_latest_output = tmp_path / "latest-output.json"
    phase111_latest_output = tmp_path / "phase111-latest-output.json"
    handoff = seed_dir / "HANDOFF.md"
    handoff_json = seed_dir / "handoff.json"
    corpus_report.write_text(
        json.dumps(
            {
                "status": "PASS",
                "mode": "template_first_rebuild",
                "options": {"template_first_rebuild": True, "visual_qa": True},
                "summary": {
                    "discovered_docx": 2,
                    "processed": 2,
                    "failed": 0,
                    "visual_status_counts": {"UNAVAILABLE": 2},
                    "pdf_gate_status_counts": {"PASS": 2},
                    "diagnostic_bundle_count": 2,
                    "diagnostic_bundle_redacted_count": 2,
                    "original_hash_unchanged": True,
                    "template_hash_unchanged": True,
                    "blocking_not_deliverable": True,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    phase110_latest_output.write_text(
        json.dumps(
            {
                "schema_version": "workflow_delivery_manifest.v1",
                "mode": "phase110_template_skeleton",
                "status": "completed",
                "deliverable": True,
                "phase110": {
                    "acceptance_status": "PASS",
                    "acceptance_deliverable": True,
                    "pdf_gate_status": "PASS",
                    "section_judgment_complete": True,
                    "section_node_count": 14,
                    "judged_section_node_count": 14,
                    "missing_section_judgment_count": 0,
                    "parity_blocking_count": 0,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    phase111_latest_output.write_text(
        json.dumps(
            {
                "schema_version": "workflow_delivery_manifest.v1",
                "mode": "phase111_ai_first",
                "status": "completed",
                "deliverable": True,
                "phase111": {
                    "pipeline_status": "PASS",
                    "package_validation_status": "PASS",
                    "render_status": "PASS",
                    "structural_qa_status": "PASS",
                    "visual_qa_status": "PASS",
                    "gemini_visual_qa_status": "PASS",
                    "ai_mode": "gemini",
                    "cover_mapping_mode": "gemini",
                    "front_template_mode": "reference_cover_ai_mapped",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    summary = prepare_gui_manual_qa_handoff(
        GuiManualQaHandoffOptions(
            seed_dir=seed_dir,
            workflow_output_dir=seed_dir / "workflow-smoke",
            smoke_report_path=smoke_report,
            checklist_path=checklist,
            handoff_path=handoff,
            handoff_json_path=handoff_json,
            release_qa_report=None,
            release_manifest_path=None,
            docx_corpus_qa_report=corpus_report,
            phase110_latest_output=phase110_latest_output,
            phase111_latest_output=phase111_latest_output,
        )
    )

    assert summary["status"] == "READY_FOR_VISIBLE_QA"
    assert summary["smoke"]["status"] == "PASS"
    assert summary["smoke"]["case_count"] == 5
    assert summary["docx_corpus_qa"]["status"] == "PASS"
    assert summary["docx_corpus_qa"]["processed"] == 2
    assert summary["docx_corpus_qa"]["mode"] == "template_first_rebuild"
    assert summary["docx_corpus_qa"]["visual_status_counts"] == {"UNAVAILABLE": 2}
    assert summary["docx_corpus_qa"]["pdf_gate_status_counts"] == {"PASS": 2}
    assert summary["docx_corpus_qa"]["diagnostic_bundle_redacted_count"] == 2
    assert summary["phase110_latest_output"]["acceptance_status"] == "PASS"
    assert summary["phase110_latest_output"]["pdf_gate_status"] == "PASS"
    assert summary["phase110_latest_output"]["judged_section_node_count"] == 14
    assert summary["phase111_latest_output"]["pipeline_status"] == "PASS"
    assert summary["phase111_latest_output"]["visual_qa_status"] == "PASS"
    assert summary["phase111_latest_output"]["cover_mapping_mode"] == "gemini"
    assert (seed_dir / "manifest.json").exists()
    assert smoke_report.exists()
    assert checklist.exists()
    assert handoff.exists()
    assert handoff_json.exists()
    assert json.loads(handoff_json.read_text(encoding="utf-8")) == summary

    checklist_text = checklist.read_text(encoding="utf-8")
    assert "GUI seed workflow smoke" in checklist_text
    assert "cases=`5`" in checklist_text
    assert "local DOCX corpus QA" in checklist_text
    assert "processed=`2`" in checklist_text
    assert "Phase110 latest-output" in checklist_text
    assert "Phase111 latest-output" in checklist_text
    assert "返回处理选项" in checklist_text
    assert "ZA_GEMINI" in checklist_text
    assert "sections=`14/14`" in checklist_text
    assert "real DOCX PDF/visual gate" in checklist_text
    assert "diagnostic bundle privacy" in checklist_text
    assert "Word 批注中能看到与 HTML 报告/`position-summary.md` 一致的位置说明和 `position_id` 编号" in checklist_text

    handoff_text = handoff.read_text(encoding="utf-8")
    assert "GUI 手工 QA 交接单" in handoff_text
    assert "READY_FOR_VISIBLE_QA" in handoff_text
    assert "可见 GUI 验收顺序" in handoff_text
    assert "review.docx" in handoff_text
    assert "position_id" in handoff_text
    assert "真实 DOCX 语料 QA" in handoff_text
    assert "processed=`2`" in handoff_text
    assert "mode=`template_first_rebuild`" in handoff_text
    assert "Phase110 latest-output" in handoff_text
    assert "Phase111 latest-output" in handoff_text
    assert "pipeline=`PASS`" in handoff_text
    assert "返回处理选项" in handoff_text
    assert "ZA_GEMINI" in handoff_text
    assert "Phase110" in handoff_text
    assert "sections=`14/14`" in handoff_text
    assert "真实语料 PDF Gate" in handoff_text
    assert "诊断包脱敏" in handoff_text
    assert "Provider 能力区" in handoff_text
    assert "重新检测能力按钮" in handoff_text

    manifest = json.loads((seed_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["bundle"]["handoff_path"] == str(handoff.resolve())
    assert manifest["bundle"]["gui_seed_smoke_report"] == str(smoke_report.resolve())
    assert manifest["bundle"]["docx_corpus_qa_report"] == str(corpus_report.resolve())
    assert manifest["bundle"]["phase110_latest_output"] == str(phase110_latest_output.resolve())
    assert manifest["bundle"]["phase111_latest_output"] == str(phase111_latest_output.resolve())
    assert manifest["bundle"]["checklist_sha256"]

    combined = "\n".join(
        [
            json.dumps(summary, ensure_ascii=False),
            json.dumps(manifest, ensure_ascii=False),
            handoff_text,
        ]
    ).lower()
    assert "chat_model_api_key" not in combined
    assert "secret-value" not in combined
    assert "<w:" not in combined
    assert "</w:" not in combined
    assert "prompt" not in combined


def test_gui_manual_qa_handoff_script_path_execution(tmp_path: Path) -> None:
    seed_dir = tmp_path / "script-seed"
    handoff = seed_dir / "HANDOFF.md"
    handoff_json = seed_dir / "handoff.json"

    completed = subprocess.run(
        [
            sys.executable,
            "tools/qa/gui_manual_qa_handoff.py",
            "--seed-dir",
            str(seed_dir),
            "--workflow-output-dir",
            str(seed_dir / "workflow-smoke"),
            "--smoke-report",
            str(tmp_path / "smoke.json"),
            "--checklist",
            str(tmp_path / "manual.md"),
            "--handoff",
            str(handoff),
            "--handoff-json",
            str(handoff_json),
            "--release-qa-report",
            str(tmp_path / "missing-release-qa.json"),
            "--manifest",
            str(tmp_path / "missing-release-manifest.json"),
            "--docx-corpus-qa-report",
            str(tmp_path / "missing-corpus.json"),
            "--tester-name",
            "QA",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert completed.returncode == 0, completed.stderr
    assert "GUI_MANUAL_QA_HANDOFF_RESULT" in completed.stdout
    assert handoff.exists()
    assert handoff_json.exists()
    loaded = json.loads(handoff_json.read_text(encoding="utf-8"))
    assert loaded["status"] == "READY_FOR_VISIBLE_QA"
    assert loaded["smoke"]["case_count"] == 5


def test_release_docs_include_gui_manual_qa_handoff_command() -> None:
    docs = Path("docs/packaging_windows.md").read_text(encoding="utf-8")
    assert "tools/qa/gui_manual_qa_handoff.py" in docs
    assert "HANDOFF.md" in docs
    assert "GUI 手工 QA 交接单" in docs
    assert "Phase110/Phase111 latest-output 摘要" in docs
