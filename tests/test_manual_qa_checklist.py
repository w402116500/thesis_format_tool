from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tools.packaging.manual_qa_checklist import render_checklist, write_checklist


def test_render_manual_qa_checklist_includes_visible_user_flows(tmp_path: Path) -> None:
    qa_report = tmp_path / "release-qa-report.json"
    qa_report.write_text(
        json.dumps(
            {
                "status": "PASS",
                "clean_smoke": {
                    "ok": True,
                    "payload": {"stack_count": 7},
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    gui_seed_smoke = tmp_path / "gui-manual-qa-smoke-report.json"
    gui_seed_smoke.write_text(
        json.dumps(
            {
                "status": "PASS",
                "summary": {"case_count": 5, "failed": 0, "failed_cases": []},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    corpus_qa = tmp_path / "docx-corpus-qa-report.json"
    corpus_qa.write_text(
        json.dumps(
            {
                "status": "PASS",
                "mode": "template_first_rebuild",
                "options": {"template_first_rebuild": True, "visual_qa": True},
                "summary": {
                    "discovered_docx": 3,
                    "processed": 3,
                    "failed": 0,
                    "visual_status_counts": {"WARNING": 1, "UNAVAILABLE": 2},
                    "pdf_gate_status_counts": {"PASS": 2, "WARNING": 1},
                    "original_hash_unchanged": True,
                    "diagnostic_bundle_count": 3,
                    "diagnostic_bundle_redacted_count": 3,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    phase110_latest_output = tmp_path / "latest-output.json"
    phase110_latest_output.write_text(
        json.dumps(
            {
                "schema_version": "workflow_delivery_manifest.v1",
                "mode": "phase110_template_skeleton",
                "status": "completed",
                "deliverable": True,
                "phase110": {
                    "acceptance_status": "PASS",
                    "pdf_gate_status": "PASS",
                    "section_judgment_complete": True,
                    "section_node_count": 12,
                    "judged_section_node_count": 12,
                    "missing_section_judgment_count": 0,
                    "parity_blocking_count": 0,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    phase111_dir = tmp_path / "phase111" / "task_111"
    phase111_summary = phase111_dir / "phase111_pipeline_summary.json"
    phase111_summary.parent.mkdir(parents=True)
    phase111_summary.write_text(
        json.dumps(
            {
                "status": "PASS",
                "summary": {
                    "status": "PASS",
                    "package_validation_status": "PASS",
                    "render_status": "PASS",
                    "structural_qa_status": "PASS",
                    "visual_qa_status": "PASS",
                    "gemini_visual_qa_status": "PASS",
                    "pdf_export_ok": True,
                    "cover_mapping_source": "gemini",
                    "table_count": 30,
                    "image_count": 57,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    phase111_latest_output = tmp_path / "phase111-latest-output.json"
    phase111_latest_output.write_text(
        json.dumps(
            {
                "schema_version": "workflow_delivery_manifest.v1",
                "mode": "phase111_ai_first",
                "status": "completed",
                "deliverable": True,
                "outputs": {"phase111_pipeline_summary": str(phase111_summary)},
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
    manifest = tmp_path / "release-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "smoke": {"ok": True, "skipped": False},
                "executable": {"sha256": "abc123"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    text = render_checklist(
        app_path="dist/ThesisFormatTool/ThesisFormatTool.exe",
        release_qa_report=qa_report,
        manifest_path=manifest,
        gui_seed_smoke_report=gui_seed_smoke,
        docx_corpus_qa_report=corpus_qa,
        phase110_latest_output=phase110_latest_output,
        phase111_latest_output=phase111_latest_output,
        tester_name="QA",
        version="0.1.0",
    )

    assert "release QA report" in text
    assert "GUI seed workflow smoke" in text
    assert "cases=`5`" in text
    assert "failed=`0`" in text
    assert "local DOCX corpus QA" in text
    assert "processed=`3`" in text
    assert "mode=`template_first_rebuild`" in text
    assert "Phase110 latest-output" in text
    assert "sections=`12/12`" in text
    assert "parity_blocking=`0`" in text
    assert "Phase111 latest-output" in text
    assert "pipeline=`PASS`" in text
    assert "gemini_visual=`PASS`" in text
    assert "cover=`gemini`" in text
    assert "objects=`30/57`" in text
    assert "Phase111 AI-first Markdown 实验模式" in text
    assert "phase111_pipeline_summary.json" in text
    assert "章节/小节判断完整" in text
    assert "real DOCX PDF/visual gate" in text
    assert "diagnostic bundle privacy" in text
    assert "redacted=`3/3`" in text
    assert "如已运行本地真实 DOCX 语料 QA" in text
    assert "仅检查模式不生成 `formatted.docx`" in text
    assert "智能修订建议" in text
    assert "`.env`" in text
    assert "人工评审" in text
    assert "应用到类似项" in text
    assert "继续最近待评审任务" in text
    assert "review.docx" in text
    assert "Word 批注中能看到与 HTML 报告/`position-summary.md` 一致的位置说明和 `position_id` 编号" in text
    assert "查看对比摘要" in text
    assert "结构化修改摘要" in text
    assert "位置、对象类型、动作、修改前/后" in text
    assert "导出位置摘要" in text
    assert "position-summary.md" in text
    assert "position_id` 锚点" in text
    assert "生成回滚副本" in text
    assert "rollback-all.docx" in text
    assert "页面预览/PDF" in text
    assert "LibreOffice" in text
    assert "PDF 预览文件" in text
    assert "尝试刷新目录/域" in text
    assert "Provider 能力" in text
    assert "重新检测能力" in text
    assert "DeepSeek 文本 Agent、Gemini 视觉审核、Word COM、LibreOffice 与 PDF Gate" in text
    assert "鉴权头、令牌" in text
    assert "从最近任务重新生成" in text
    assert "正在安全取消" in text
    assert "不可交付" in text
    assert "诊断包说明不包含 API Key" in text
    assert "清理缓存文件只删除缓存/冒烟目录" in text
    assert "失败恢复" in text
    assert "ZA_GEMINI" in text
    assert "返回处理选项" in text
    assert "Phase110 模板骨架重建后重试" in text
    assert "损坏 DOCX 风险错误不显示“返回处理选项”" in text
    assert "安装器场景" in text


def test_write_manual_qa_checklist_creates_markdown(tmp_path: Path) -> None:
    output = tmp_path / "manual-qa.md"

    smoke = tmp_path / "smoke.json"
    smoke.write_text(json.dumps({"status": "PASS", "summary": {"case_count": 5, "failed": 0, "failed_cases": []}}, ensure_ascii=False), encoding="utf-8")

    write_checklist(output_path=output, app_path="app.exe", version="0.1.0", gui_seed_smoke_report=smoke)

    text = output.read_text(encoding="utf-8")
    assert text.startswith("# Thesis Format Tool 手工发布验收清单")
    assert "app.exe" in text
    assert "GUI seed workflow smoke" in text


def test_manual_qa_checklist_script_path_execution(tmp_path: Path) -> None:
    output = tmp_path / "manual-qa.md"

    completed = subprocess.run(
        [
            sys.executable,
            "tools/packaging/manual_qa_checklist.py",
            "--output",
            str(output),
            "--app-path",
            "dist/ThesisFormatTool/ThesisFormatTool.exe",
            "--tester-name",
            "QA",
            "--gui-seed-smoke-report",
            str(output.parent / "missing-smoke.json"),
            "--docx-corpus-qa-report",
            str(output.parent / "missing-corpus.json"),
        ],
        cwd=Path.cwd(),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert completed.returncode == 0, completed.stderr
    assert "MANUAL_QA_CHECKLIST_OK" in completed.stdout
    written = output.read_text(encoding="utf-8")
    assert "QA" in written
    assert "GUI seed workflow smoke" in written
