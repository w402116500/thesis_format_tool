
import json
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx
from tools.app.models import CreateTaskRequest, TaskStage, TaskStatus, WorkflowOptions
from tools.app.task_service import TaskService
from tools.core.format_verifier import VerificationReport
from tools.core.human_review import ReviewDecision
from tools.core.pdf_preview import PdfPreviewResult
from tools.db.database import initialize_database
from tools.rebuild.schemas import PdfVisualReviewItem, PdfVisualReviewResult


class FakeVisualClient:
    def __init__(self, result: PdfVisualReviewResult) -> None:
        self.result = result
        self.calls: list[tuple[Path, str, Path | None]] = []

    def review_pdf(self, pdf_path, *, task_id: str, out_json=None, **_kwargs):
        self.calls.append((Path(pdf_path), task_id, Path(out_json) if out_json else None))
        if out_json:
            self.result.write_json(out_json)
        return self.result


def _create_task(service: TaskService, tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Normal"), ("这是正文段落。", "Normal")],
    )
    return service.create_task(CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=tmp_path / "out"))


def _base_report(tmp_path: Path, *, task_id: str) -> VerificationReport:
    task_dir = tmp_path / "out" / task_id
    formatted_docx = task_dir / "formatted.docx"
    formatted_docx.parent.mkdir(parents=True, exist_ok=True)
    formatted_docx.write_bytes(b"formatted")
    return VerificationReport(
        schema_version=1,
        status="PASS",
        generated_at="2026-05-27T00:00:00Z",
        input_docx=str(tmp_path / "thesis.docx"),
        formatted_docx=str(formatted_docx),
        issues=[],
        summary={
            "status": "PASS",
            "warning_count": 0,
            "blocking_count": 0,
            "deliverable": True,
            "delivery_message": "可交付：未发现阻断问题",
        },
    )


def test_run_visual_review_persists_review_items_report_and_queue(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    task = _create_task(service, tmp_path)
    pdf = tmp_path / "formatted.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%fake\n")
    visual = PdfVisualReviewResult.create(
        task_id=task.task_id,
        status="BLOCKING",
        pdf_path=pdf,
        provider="zatechs_gemini",
        model_name="gemini-test",
        items=[
            PdfVisualReviewItem(
                visual_issue_id="V-001",
                page=1,
                severity="BLOCKING",
                issue_type="overflow",
                region="bottom",
                description="正文溢出到页脚区域",
                suggestion="请检查第 1 页底部",
                position_id="visual:page:000001",
            )
        ],
    )
    client = FakeVisualClient(visual)
    report = _base_report(tmp_path, task_id=task.task_id)

    result = service.run_visual_review(task.task_id, pdf_path=pdf, report=report, client=client)

    assert result.status == "BLOCKING"
    assert client.calls == [(pdf, task.task_id, tmp_path / "out" / task.task_id / "pdf_visual_review.json")]
    output_dir = tmp_path / "out" / task.task_id
    assert (output_dir / "pdf_visual_review.json").exists()
    assert (output_dir / "comparison.md").exists()
    merged = json.loads((output_dir / "report.json").read_text(encoding="utf-8"))
    assert merged["summary"]["visual_review_status"] == "BLOCKING"
    assert merged["summary"]["deliverable"] is False
    assert "正文溢出" in (output_dir / "report.html").read_text(encoding="utf-8")
    assert "正文溢出" in (output_dir / "comparison.md").read_text(encoding="utf-8")

    rows = service.repos.review_items.list_visual_review_items(task.task_id)
    assert len(rows) == 1
    assert rows[0]["review_id"] == f"{task.task_id}:visual-V-001"
    assert rows[0]["suggested_action_json"]["description"] == "正文溢出到页脚区域"
    assert rows[0]["suggested_action_json"]["source"] == "visual_qa"
    snapshot = service.get_workflow_snapshot(task.task_id)
    assert snapshot is not None
    assert snapshot["visual_review_runs"][0]["status"] == "BLOCKING"
    review_state = service.get_review_queue_state_for_task(task.task_id)
    assert review_state.total == 1
    assert review_state.pending == 1
    assert review_state.cards[0].review_id == "visual-V-001"
    assert review_state.cards[0].choices == ["accept", "skip"]
    assert "正文溢出" in (review_state.cards[0].reason or "")
    assert review_state.cards[0].risk_level == "blocking"
    state = service.get_task_state(task.task_id)
    assert state is not None
    assert state.status == TaskStatus.FAILED
    assert state.outputs["pdf_visual_review"].endswith("pdf_visual_review.json")


def test_visual_review_only_resume_records_decisions_and_keeps_report_state(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    task = _create_task(service, tmp_path)
    pdf = tmp_path / "formatted.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%fake\n")
    report = _base_report(tmp_path, task_id=task.task_id)
    visual = PdfVisualReviewResult.create(
        task_id=task.task_id,
        status="BLOCKING",
        pdf_path=pdf,
        items=[
            PdfVisualReviewItem(
                visual_issue_id="V-002",
                page=2,
                severity="BLOCKING",
                issue_type="layout_shift",
                region="top",
                description="标题与正文重叠",
                suggestion="请人工确认该页",
                position_id="visual:page:000002",
            )
        ],
    )
    service.record_visual_review_result(task.task_id, result=visual, report=report)
    service.update_status(
        task.task_id,
        status=TaskStatus.WAITING_REVIEW,
        stage=TaskStage.HUMAN_REVIEW,
        progress=98,
        error_message="视觉审核需要人工确认",
    )
    review_state = service.get_review_queue_state_for_task(task.task_id)

    result = service.resume_after_review(
        task.task_id,
        [ReviewDecision(review_id=review_state.cards[0].review_id, decision="accept")],
        WorkflowOptions(require_review=True, visual_qa=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.summary["visual_review_decisions_recorded"] == 1
    assert result.summary["deliverable"] is False
    assert "不可交付" in result.message
    rows = service.repos.review_items.list_visual_review_items(task.task_id)
    assert rows[0]["user_decision"] == "accept"
    assert service.get_review_queue_state_for_task(task.task_id).pending == 0


def test_workflow_visual_qa_unavailable_pauses_for_manual_pdf_review(tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Normal"), ("这是正文段落。", "Normal")],
    )
    out = tmp_path / "out"

    def fake_convert(docx_path, *, output_dir=None, **_kwargs):
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(docx_path),
            pdf_path=None,
            message="未检测到 LibreOffice，已跳过页面预览/PDF 转换",
            error_type="LIBREOFFICE_UNAVAILABLE",
        )

    monkeypatch.setattr("tools.app.task_service.convert_docx_to_pdf", fake_convert)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, visual_qa=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.WAITING_REVIEW
    assert result.formatted_docx is not None and Path(result.formatted_docx).exists()
    assert result.summary["visual_review_status"] == "UNAVAILABLE"
    assert result.summary["visual_review_item_count"] == 1
    assert result.summary["visual_review_pending"] is True
    task_dir = out / result.task_id
    assert (task_dir / "pdf_visual_review.json").exists()
    assert "未检测到 LibreOffice" in (task_dir / "report.html").read_text(encoding="utf-8")
    review_state = service.get_review_queue_state_for_task(result.task_id)
    assert review_state.total >= 1
    assert review_state.pending == 1
    assert len(review_state.cards) == 1
    assert review_state.cards[0].choices == ["accept", "skip"]
    assert "未检测到 LibreOffice" in review_state.cards[0].reason
    snapshot = service.get_workflow_snapshot(result.task_id)
    assert snapshot is not None
    assert snapshot["visual_review_runs"][0]["status"] == "UNAVAILABLE"

    resumed = service.resume_after_review(
        result.task_id,
        [ReviewDecision(review_id=review_state.cards[0].review_id, decision="accept")],
        WorkflowOptions(require_review=True, visual_qa=True, run_ooxml_validation=False),
    )

    assert resumed.status == TaskStatus.COMPLETED
    assert resumed.summary["visual_review_decisions_recorded"] == 1
    assert service.get_review_queue_state_for_task(result.task_id).pending == 0
