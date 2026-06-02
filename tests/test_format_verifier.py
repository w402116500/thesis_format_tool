import json
from dataclasses import replace
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx, create_complex_thesis_docx
from tools.app.models import CreateTaskRequest
from tools.app.task_service import TaskService
from tools.core.format_applier import ApplyResult, FormatApplier, PatchApplyResult
from tools.core.format_planner import FormatPlanner
from tools.core.format_verifier import FormatVerifier, VerificationReport
from tools.core.human_review import DECISION_APPLY_SIMILAR, HumanReviewGate, ReviewDecision
from tools.core.patch_builder import PatchBuilder
from tools.core.position_indexer import PositionIndexer
from tools.core.template_profile import TemplateProfiler
from tools.core.thesis_analyzer import ThesisAnalyzer
from tools.db.database import initialize_database


def _sample_pipeline(tmp_path: Path, task_id: str = "task_demo"):
    template = create_minimal_docx(tmp_path / f"template-{task_id}.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / f"thesis-{task_id}.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Normal"),
            ("1.1 研究背景", "Heading2"),
            ("这是正文段落。", "Normal"),
            ("图 1-1 系统结构", None),
            ("参考文献", None),
            ("[1] 张三. 示例文献.", None),
        ],
    )
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id=task_id)
    plan = FormatPlanner().create_plan(task_id=task_id, thread_id=task_id, profile=profile, structure=structure, position_index=position_index)
    queue = HumanReviewGate().build_queue(task_id=task_id, plan=plan, text_previews={p.position_id: p.text_preview for p in position_index.positions})
    approved = HumanReviewGate().apply_decisions(plan=plan, queue=queue, decisions=[ReviewDecision(review_id=i.review_id, decision="accept") for i in queue.items])
    patch_set = PatchBuilder().build(plan=approved, position_index=position_index)
    apply_result = FormatApplier().apply(input_docx=thesis, output_docx=tmp_path / f"formatted-{task_id}.docx", patch_set=patch_set, position_index=position_index)
    return template, thesis, profile, structure, position_index, patch_set, apply_result


def test_format_verifier_writes_json_and_html_report(tmp_path: Path):
    _, thesis, profile, _, position_index, patch_set, apply_result = _sample_pipeline(tmp_path)
    report_json = tmp_path / "report.json"
    report_html = tmp_path / "report.html"

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=apply_result.output_path,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=apply_result,
        position_index=position_index,
        report_json=report_json,
        report_html=report_html,
        run_ooxml_validation=False,
    )

    assert report.status in {"PASS", "WARNING"}
    assert report.summary["applied_count"] == apply_result.summary["applied"]
    assert report.summary["style_checks"]["mismatched"] == 0
    assert report.summary["style_checks"]["matched"] == apply_result.summary["applied"]
    assert report.summary["template_rule_checks"]["mismatched"] == 0
    assert report.summary["page_rule_checks"]["mismatched"] == 0
    assert report.summary["style_definition_checks"]["mismatched"] == 0
    assert report.summary["text_rule_checks"]["mismatched"] == 0
    assert report_json.exists()
    assert report_html.exists()
    data = json.loads(report_json.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["summary"]["change_summaries"]
    assert data["summary"]["review_records"]
    assert data["summary"]["skipped_items"]
    assert "before" in data["summary"]["change_summaries"][0]
    assert "after" in data["summary"]["change_summaries"][0]
    html_text = report_html.read_text(encoding="utf-8")
    assert "论文格式检查报告" in html_text
    assert "模板规则检查" in html_text
    assert "页面规则检查" in html_text
    assert "样式定义检查" in html_text
    assert "编号/图表题规则检查" in html_text
    assert "修改前后摘要" in html_text
    assert "人工确认记录" in html_text
    assert "跳过项列表" in html_text
    assert 'id="pos-' in html_text
    assert "data-position-id=" in html_text
    assert "审阅版 DOCX 批注也使用同一位置编号" in html_text


def test_verification_report_read_json_rejects_unsupported_schema(tmp_path: Path):
    path = tmp_path / "report.json"
    path.write_text(
        (
            '{"schema_version": 999, "status": "PASS", "generated_at": "now", '
            '"input_docx": "in.docx", "formatted_docx": "out.docx", "issues": []}'
        ),
        encoding="utf-8",
    )

    try:
        VerificationReport.read_json(path)
    except ValueError as exc:
        assert "schema_version" in str(exc)
    else:
        raise AssertionError("Expected unsupported schema_version to fail")


def test_verification_report_writes_user_friendly_comparison_markdown(tmp_path: Path):
    _, thesis, profile, _, position_index, patch_set, apply_result = _sample_pipeline(tmp_path)
    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=apply_result.output_path,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=apply_result,
        position_index=position_index,
        run_ooxml_validation=False,
    )
    comparison = report.write_comparison_markdown(tmp_path / "comparison.md")

    text = comparison.read_text(encoding="utf-8")
    assert "# 论文格式处理对比摘要" in text
    assert "## 修改前后摘要" in text
    assert "## 人工确认记录" in text
    assert "## 跳过项列表" in text
    assert "API Key" in text
    assert "raw OOXML" not in text
    assert report.summary["change_summaries"][0]["operation"] in text
    assert report.summary["change_summaries"][0]["location"] in text


def test_format_verifier_reports_apply_to_similar_review_decision(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template-similar-report.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-similar-report.docx",
        include_heading_styles=True,
        paragraphs=[("1.1 研究背景", None), ("1.2 研究意义", None)],
    )
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="similar-report-demo")
    plan = FormatPlanner().create_plan(
        task_id="similar-report-demo",
        thread_id="similar-report-demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    gate = HumanReviewGate()
    queue = gate.build_queue(
        task_id="similar-report-demo",
        plan=plan,
        text_previews={p.position_id: p.text_preview for p in position_index.positions},
    )
    approved = gate.apply_decisions(
        plan=plan,
        queue=queue,
        decisions=[ReviewDecision(review_id=queue.items[0].review_id, decision=DECISION_APPLY_SIMILAR)],
    )
    patch_set = PatchBuilder().build(plan=approved, position_index=position_index)
    apply_result = FormatApplier().apply(
        input_docx=thesis,
        output_docx=tmp_path / "formatted-similar-report.docx",
        patch_set=patch_set,
        position_index=position_index,
    )
    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=apply_result.output_path,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=apply_result,
        position_index=position_index,
        run_ooxml_validation=False,
    )

    review_records = report.summary["review_records"]
    assert len(review_records) == 2
    assert all(item["review_decision"] == "应用到类似项" for item in review_records)
    comparison = tmp_path / "similar-comparison.md"
    report.write_comparison_markdown(comparison)
    assert "决策：应用到类似项" in comparison.read_text(encoding="utf-8")


def test_format_verifier_carries_word_refresh_summary(tmp_path: Path):
    _, thesis, profile, _, position_index, patch_set, apply_result = _sample_pipeline(tmp_path)
    apply_result = replace(
        apply_result,
        summary={
            **apply_result.summary,
            "word_field_refresh": {
                "ok": False,
                "skipped": True,
                "message": "Word 不可用，已跳过",
                "error_type": "WORD_UNAVAILABLE",
            },
        },
    )

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=apply_result.output_path,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=apply_result,
        position_index=position_index,
        run_ooxml_validation=False,
    )

    assert report.summary["word_field_refresh"]["skipped"] is True
    assert report.summary["word_field_refresh"]["error_type"] == "WORD_UNAVAILABLE"


def test_format_verifier_marks_failed_patch_as_blocking(tmp_path: Path):
    _, thesis, profile, _, _, patch_set, apply_result = _sample_pipeline(tmp_path)
    failed_result = replace(
        apply_result,
        patch_results=[PatchApplyResult("act-fail", "pos:paragraph:000001", "failed", "bad patch")],
        summary={"total": 1, "applied": 0, "failed": 1, "skipped": 0},
    )

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=apply_result.output_path,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=failed_result,
        run_ooxml_validation=False,
    )

    assert report.status == "BLOCKING"
    assert any(issue.code == "PATCH_FAILED" for issue in report.issues)


def test_format_verifier_detects_style_parity_mismatch(tmp_path: Path):
    _, thesis, profile, _, position_index, patch_set, apply_result = _sample_pipeline(tmp_path)
    mismatched_result = replace(
        apply_result,
        summary={
            "total": apply_result.summary["total"],
            "applied": apply_result.summary["applied"],
            "failed": 0,
            "skipped": 0,
        },
    )

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=thesis,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=mismatched_result,
        position_index=position_index,
        run_ooxml_validation=False,
    )

    assert report.status == "BLOCKING"
    assert report.summary["style_checks"]["mismatched"] >= 1
    assert any(issue.code == "STYLE_PARITY_MISMATCH" for issue in report.issues)


def test_format_verifier_reports_template_rule_mismatches_for_check_only(tmp_path: Path):
    _, thesis, profile, _, position_index, patch_set, apply_result = _sample_pipeline(tmp_path)
    check_only_result = ApplyResult.noop(input_path=thesis)

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=thesis,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=check_only_result,
        position_index=position_index,
        run_ooxml_validation=False,
    )

    assert report.status == "WARNING"
    assert report.summary["template_rule_checks"]["mismatched"] >= 1
    assert report.summary["change_summaries"] == []
    assert any(issue.code == "TEMPLATE_STYLE_MISMATCH" for issue in report.issues)


def test_html_report_links_issues_to_position_rows(tmp_path: Path):
    _, thesis, profile, _, position_index, patch_set, apply_result = _sample_pipeline(tmp_path)
    formatted = Path(apply_result.output_path)
    first_patch = patch_set.patches[0]
    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=formatted,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=replace(
            apply_result,
            patch_results=[
                replace(
                    apply_result.patch_results[0],
                    status="skipped",
                    message="manual skip for linked issue",
                )
            ],
            summary={**apply_result.summary, "applied": 0, "skipped": 1},
        ),
        position_index=position_index,
        report_html=tmp_path / "linked-report.html",
        run_ooxml_validation=False,
    )

    text = (tmp_path / "linked-report.html").read_text(encoding="utf-8")

    assert report.status in {"WARNING", "BLOCKING"}
    assert f'data-position-id="{first_patch.position_id}"' in text
    assert f'href="#pos-{first_patch.position_id.replace(":", "-")}"' in text
    assert "查看问题" in text
    assert "manual skip for linked issue" in text


def test_format_verifier_reports_skipped_items_in_user_report(tmp_path: Path):
    _, thesis, profile, _, position_index, patch_set, apply_result = _sample_pipeline(tmp_path)
    skipped_result = replace(
        apply_result,
        patch_results=[
            PatchApplyResult(
                patch_set.patches[0].action_id,
                patch_set.patches[0].position_id,
                "skipped",
                "manual skip for report",
            )
        ],
        summary={"total": 1, "applied": 0, "failed": 0, "skipped": 1},
    )

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=apply_result.output_path,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=skipped_result,
        position_index=position_index,
        run_ooxml_validation=False,
    )

    assert report.status in {"WARNING", "BLOCKING"}
    assert report.summary["skipped_items"]
    assert "manual skip for report" in report.summary["skipped_items"][0]["reason"]


def test_format_verifier_reports_object_level_confirm_skips(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template-object-report.docx", include_heading_styles=True)
    thesis = create_complex_thesis_docx(tmp_path / "thesis-object-report.docx", body_paragraph_count=2)
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="object-report-demo")
    plan = FormatPlanner().create_plan(
        task_id="object-report-demo",
        thread_id="object-report-demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    queue = HumanReviewGate().build_queue(
        task_id="object-report-demo",
        plan=plan,
        text_previews={p.position_id: p.text_preview for p in position_index.positions},
    )
    approved = HumanReviewGate().apply_decisions(
        plan=plan,
        queue=queue,
        decisions=[ReviewDecision(review_id=i.review_id, decision="accept") for i in queue.items],
    )
    patch_set = PatchBuilder().build(plan=approved, position_index=position_index)
    apply_result = FormatApplier().apply(
        input_docx=thesis,
        output_docx=tmp_path / "formatted-object-report.docx",
        patch_set=patch_set,
        position_index=position_index,
    )

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=apply_result.output_path,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=apply_result,
        position_index=position_index,
        run_ooxml_validation=False,
    )

    skipped = report.summary["skipped_items"]
    assert any(item["operation"] == "确认对象级位置（不自动改写）" for item in skipped)
    assert any("does not modify DOCX" in item["reason"] for item in skipped)
    assert report.summary["skipped_count"] >= len([p for p in patch_set.records if p.operation == "confirm_object"])


def test_format_verifier_reports_numbering_and_caption_text_mismatches(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template-text-rules.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-text-rules.docx",
        include_heading_styles=True,
        paragraphs=[
            ("绪论", "Heading1"),
            ("1.1 研究背景", "Heading2"),
            ("图 系统结构", "Normal"),
            ("表 数据统计", "Normal"),
        ],
    )
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="text-rules-demo")
    plan = FormatPlanner().create_plan(
        task_id="text-rules-demo",
        thread_id="text-rules-demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    queue = HumanReviewGate().build_queue(
        task_id="text-rules-demo",
        plan=plan,
        text_previews={p.position_id: p.text_preview for p in position_index.positions},
    )
    approved = HumanReviewGate().apply_decisions(
        plan=plan,
        queue=queue,
        decisions=[ReviewDecision(review_id=i.review_id, decision="accept") for i in queue.items],
    )
    patch_set = PatchBuilder().build(plan=approved, position_index=position_index)

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=thesis,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=ApplyResult.noop(input_path=thesis),
        position_index=position_index,
        run_ooxml_validation=False,
    )

    assert report.status == "WARNING"
    assert report.summary["text_rule_checks"]["mismatched"] >= 1
    assert any(issue.code == "TEXT_RULE_MISMATCH" for issue in report.issues)


def test_format_verifier_reports_page_rule_mismatches(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template-page.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-page.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("这是足够长的正文段落，用于降低默认正文识别风险并触发页面规则差异报告。", "Normal"),
        ],
        page_size=(12240, 15840),
        margins={"top": 2880, "right": 1440, "bottom": 1440, "left": 1440, "header": 720, "footer": 720, "gutter": 0},
    )
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="page-demo")
    plan = FormatPlanner().create_plan(
        task_id="page-demo",
        thread_id="page-demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    queue = HumanReviewGate().build_queue(
        task_id="page-demo",
        plan=plan,
        text_previews={p.position_id: p.text_preview for p in position_index.positions},
    )
    approved = HumanReviewGate().apply_decisions(
        plan=plan,
        queue=queue,
        decisions=[ReviewDecision(review_id=i.review_id, decision="accept") for i in queue.items],
    )
    patch_set = PatchBuilder().build(plan=approved, position_index=position_index)

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=thesis,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=ApplyResult.noop(input_path=thesis),
        position_index=position_index,
        run_ooxml_validation=False,
    )

    assert report.status == "WARNING"
    assert report.summary["template_rule_checks"]["mismatched"] == 0
    assert report.summary["page_rule_checks"]["mismatched"] >= 1
    assert any(issue.code == "PAGE_RULE_MISMATCH" for issue in report.issues)


def test_format_verifier_reports_style_definition_mismatches(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template-style-def.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-style-def.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("这是足够长的正文段落，用于触发正文角色并保持段落样式落点已符合模板。", "Normal"),
        ],
        normal_font_size_half_points=28,
        normal_first_line_indent=0,
        normal_line_spacing="480",
    )
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="style-def-demo")
    plan = FormatPlanner().create_plan(
        task_id="style-def-demo",
        thread_id="style-def-demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    queue = HumanReviewGate().build_queue(
        task_id="style-def-demo",
        plan=plan,
        text_previews={p.position_id: p.text_preview for p in position_index.positions},
    )
    approved = HumanReviewGate().apply_decisions(
        plan=plan,
        queue=queue,
        decisions=[ReviewDecision(review_id=i.review_id, decision="accept") for i in queue.items],
    )
    patch_set = PatchBuilder().build(plan=approved, position_index=position_index)

    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=thesis,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=ApplyResult.noop(input_path=thesis),
        position_index=position_index,
        run_ooxml_validation=False,
    )

    assert report.status == "WARNING"
    assert report.summary["template_rule_checks"]["mismatched"] == 0
    assert report.summary["page_rule_checks"]["mismatched"] == 0
    assert report.summary["style_definition_checks"]["mismatched"] >= 3
    assert any(issue.code == "STYLE_DEFINITION_MISMATCH" for issue in report.issues)
    messages = "\n".join(issue.message for issue in report.issues)
    assert "Normal.font_size_pt" in messages
    assert "Normal.line_spacing" in messages
    assert "Normal.first_line_indent_dxa" in messages


def test_task_service_verify_and_report_persists_report_and_outputs(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, profile, _, position_index, _, _ = _sample_pipeline(tmp_path, task_id="fixture")
    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out",
        )
    )
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id=state.task_id)
    plan = FormatPlanner().create_plan(task_id=state.task_id, thread_id=state.task_id, profile=profile, structure=structure, position_index=position_index)
    queue = HumanReviewGate().build_queue(task_id=state.task_id, plan=plan, text_previews={p.position_id: p.text_preview for p in position_index.positions})
    approved = HumanReviewGate().apply_decisions(plan=plan, queue=queue, decisions=[ReviewDecision(review_id=i.review_id, decision="accept") for i in queue.items])
    patch_set = service.build_patches(state.task_id, approved, position_index)
    apply_result = service.apply_format_patches(state.task_id, patch_set, position_index)

    report = service.verify_and_report(state.task_id, profile, patch_set, apply_result, position_index, run_ooxml_validation=False)
    task_state = service.get_task_state(state.task_id)

    assert report.status in {"PASS", "WARNING"}
    assert report.summary["style_checks"]["mismatched"] == 0
    assert report.summary["template_rule_checks"]["mismatched"] == 0
    assert report.summary["page_rule_checks"]["mismatched"] == 0
    assert report.summary["style_definition_checks"]["mismatched"] == 0
    assert report.summary["text_rule_checks"]["mismatched"] == 0
    assert task_state is not None
    assert task_state.outputs["formatted_docx"] is not None
    assert task_state.outputs["report_html"] is not None
    assert task_state.outputs["comparison_md"] is not None
    assert Path(task_state.outputs["comparison_md"]).exists()
    assert "修改前后摘要" in Path(task_state.outputs["comparison_md"]).read_text(encoding="utf-8")
    with db.connection() as conn:
        reports = conn.execute("SELECT report_json_path, report_html_path FROM reports WHERE task_id = ?", (state.task_id,)).fetchall()
        task = conn.execute("SELECT status, stage, progress FROM tasks WHERE task_id = ?", (state.task_id,)).fetchone()
    assert len(reports) == 1
    assert Path(reports[0]["report_json_path"]).exists()
    assert Path(reports[0]["report_html_path"]).exists()
    assert task["status"] == "completed"
    assert task["stage"] == "completed"
    assert task["progress"] == 100
