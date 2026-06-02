
import json
from pathlib import Path

from tools.core.format_verifier import VerificationReport
from tools.core.human_review import DECISION_ACCEPT
from tools.rebuild.schemas import PdfVisualReviewItem, PdfVisualReviewResult
from tools.rebuild.visual_review_bridge import merge_visual_review_into_report, visual_review_items_for_human_review


def _base_report(tmp_path: Path) -> VerificationReport:
    input_docx = tmp_path / "thesis.docx"
    formatted_docx = tmp_path / "formatted.docx"
    input_docx.write_bytes(b"input")
    formatted_docx.write_bytes(b"formatted")
    return VerificationReport(
        schema_version=1,
        status="PASS",
        generated_at="2026-05-27T00:00:00Z",
        input_docx=str(input_docx),
        formatted_docx=str(formatted_docx),
        issues=[],
        summary={
            "status": "PASS",
            "warning_count": 0,
            "blocking_count": 0,
            "deliverable": True,
            "delivery_status": "deliverable",
            "delivery_message": "可交付：未发现阻断问题",
        },
    )


def test_visual_review_items_are_gui_safe_review_items(tmp_path: Path):
    result = PdfVisualReviewResult.create(
        task_id="task-visual",
        status="BLOCKING",
        pdf_path=tmp_path / "formatted.pdf",
        provider="zatechs_gemini",
        model_name="gemini-test",
        items=[
            PdfVisualReviewItem(
                visual_issue_id="page-1/overflow",
                page=1,
                severity="BLOCKING",
                issue_type="overflow",
                region="bottom-right",
                description="正文溢出到页脚区域",
                suggestion="请检查该页底部段落",
                position_id="visual:page:000001:region:bottom-right",
            )
        ],
    )

    items = visual_review_items_for_human_review(result)

    assert len(items) == 1
    item = items[0]
    assert item.review_id == "visual-page-1-overflow"
    assert item.action_id == "visual-page-1-overflow"
    assert item.position_id == "visual:page:000001:region:bottom-right"
    assert item.risk_level == "blocking"
    assert item.suggested_action["source"] == "visual_qa"
    assert item.suggested_action["operation"] == "visual_review"
    assert item.suggested_action["description"] == "正文溢出到页脚区域"
    assert item.suggested_action["location_label"].startswith("第 1 页")
    assert "正文溢出" in (item.text_preview or "")


def test_merge_visual_review_marks_blocking_not_deliverable_and_renders_reports(tmp_path: Path):
    report = _base_report(tmp_path)
    visual = PdfVisualReviewResult.create(
        task_id="task-visual",
        status="BLOCKING",
        pdf_path=tmp_path / "formatted.pdf",
        provider="zatechs_gemini",
        model_name="gemini-test",
        items=[
            PdfVisualReviewItem(
                visual_issue_id="V-001",
                page=2,
                severity="BLOCKING",
                issue_type="layout_shift",
                region="top",
                description="标题与正文重叠",
                suggestion="重新生成或人工调整该页标题",
                position_id="visual:page:000002",
            )
        ],
    )

    merged = merge_visual_review_into_report(report, visual)

    assert merged.status == "BLOCKING"
    assert merged.summary["deliverable"] is False
    assert merged.summary["delivery_status"] == "not_deliverable"
    assert merged.summary["visual_review_status"] == "BLOCKING"
    assert merged.summary["visual_review_item_count"] == 1
    assert merged.summary["visual_blocking_count"] == 1
    assert merged.summary["blocking_count"] == 1
    assert merged.issues[-1].code == "VISUAL_LAYOUT_SHIFT"
    assert merged.issues[-1].position_id == "visual:page:000002"

    html_path = merged.write_html(tmp_path / "report.html")
    md_path = merged.write_comparison_markdown(tmp_path / "comparison.md")
    json_path = merged.write_json(tmp_path / "report.json")

    html = html_path.read_text(encoding="utf-8")
    markdown = md_path.read_text(encoding="utf-8")
    persisted = json.loads(json_path.read_text(encoding="utf-8"))
    assert "视觉审核摘要" in html
    assert "标题与正文重叠" in html
    assert "pos-visual-page-000002" in html
    assert "视觉审核摘要" in markdown
    assert "标题与正文重叠" in markdown
    assert persisted["summary"]["visual_review_items"][0]["position_id"] == "visual:page:000002"


def test_unavailable_visual_review_stays_warning_and_manual_review_required(tmp_path: Path):
    report = _base_report(tmp_path)
    visual = PdfVisualReviewResult.unavailable(
        task_id="task-visual",
        pdf_path=None,
        reason="未检测到 LibreOffice，已跳过页面预览/PDF 转换",
        error_type="LIBREOFFICE_UNAVAILABLE",
    )

    merged = merge_visual_review_into_report(report, visual)
    items = visual_review_items_for_human_review(visual)

    assert merged.status == "WARNING"
    assert merged.summary["deliverable"] is True
    assert merged.summary["visual_review_status"] == "UNAVAILABLE"
    assert "人工确认" in merged.summary["delivery_message"]
    assert items[0].suggested_action["severity"] == "WARNING"
    assert items[0].suggested_action["description"].startswith("未检测到 LibreOffice")
    assert items[0].suggested_action["operation"] == "visual_review"
    assert items[0].risk_level == "high"
    assert DECISION_ACCEPT == "accept"
