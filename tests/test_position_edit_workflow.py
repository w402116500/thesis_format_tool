import hashlib
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from tests.fixtures.docx_factory import create_minimal_docx
from tools.app.models import CreateTaskRequest
from tools.app.task_service import TaskService
from tools.core.pdf_preview import PdfPreviewResult
from tools.core.human_review import ReviewDecision
from tools.core.template_profile import NS, _attr, _read_xml
from tools.db.database import initialize_database
from tools.rebuild.schemas import PdfVisualReviewResult


class FakeVisualClient:
    def __init__(self, result: PdfVisualReviewResult) -> None:
        self.result = result
        self.calls: list[tuple[Path, str, Path | None]] = []

    def review_pdf(self, pdf_path, *, task_id: str, out_json=None, **_kwargs):
        self.calls.append((Path(pdf_path), task_id, Path(out_json) if out_json else None))
        if out_json:
            self.result.write_json(out_json)
        return self.result


def _paragraph_styles(docx: Path) -> list[str | None]:
    with zipfile.ZipFile(docx) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body = root.find("w:body", NS)
    assert body is not None
    styles: list[str | None] = []
    for paragraph in body.findall("w:p", NS):
        text = "".join(t.text or "" for t in paragraph.findall(".//w:t", NS))
        if text.strip():
            styles.append(_attr(paragraph.find("w:pPr/w:pStyle", NS), "val"))
    return styles


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_position_edit_request_review_apply_and_history(tmp_path: Path) -> None:
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Normal"),
            ("这是正文段落。", "Normal"),
        ],
    )
    thesis_hash = _sha256(thesis)
    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out",
        )
    )
    structure = service.analyze_thesis(state.task_id)
    service.build_position_index(state.task_id, structure)

    request = service.create_position_edit_request(
        state.task_id,
        position_id="pos:heading:000000",
        user_intent="改成一级标题",
    )

    assert request.status == "pending_review"
    assert Path(request.plan_json_path).exists()
    edit_plan_id = str(request.summary["edit_plan_id"])
    review_state = service.get_review_queue_state_for_task(state.task_id)
    assert review_state.pending == 1
    assert review_state.cards[0].review_id == request.summary["review_item_created"]
    assert "Heading1" in review_state.cards[0].suggested_action
    with db.connection() as conn:
        row = conn.execute(
            "SELECT status, operation_count, requires_review FROM position_edit_plans WHERE edit_plan_id = ?",
            (edit_plan_id,),
        ).fetchone()
    assert row["status"] == "pending_review"
    assert row["operation_count"] == 1
    assert row["requires_review"] == 1

    service.repos.review_items.update_decisions(
        task_id=state.task_id,
        decisions=[ReviewDecision(review_id=review_state.cards[0].review_id, decision="accept")],
    )
    run = service.apply_position_edit_plan(edit_plan_id)

    assert run.status == "applied"
    assert run.output_docx and Path(run.output_docx).exists()
    assert run.apply_result_json and Path(run.apply_result_json).exists()
    assert _sha256(thesis) == thesis_hash
    assert _paragraph_styles(Path(run.output_docx))[0] == "Heading1"

    snapshot = service.get_workflow_snapshot(state.task_id)
    assert len(snapshot["position_edit_requests"]) == 1
    assert len(snapshot["position_edit_plans"]) == 1
    assert len(snapshot["position_edit_runs"]) == 1
    assert snapshot["patch_summary"]["applied"] == 1
    changes = service.list_position_changes(state.task_id)
    assert any(change.source == "position_edit" and change.position_id == "pos:heading:000000" for change in changes)
    summary = (tmp_path / "out" / state.task_id / "position-summary.md").read_text(encoding="utf-8")
    assert "pos:heading:000000" in summary
    assert "apply_style" in summary


def test_position_edit_requires_review_acceptance(tmp_path: Path) -> None:
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Normal")],
    )
    state = service.create_task(CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=tmp_path / "out"))
    structure = service.analyze_thesis(state.task_id)
    service.build_position_index(state.task_id, structure)
    request = service.create_position_edit_request(
        state.task_id,
        position_id="pos:heading:000000",
        user_intent="改成一级标题",
    )
    edit_plan_id = str(request.summary["edit_plan_id"])

    try:
        service.apply_position_edit_plan(edit_plan_id)
    except ValueError as exc:
        assert "explicitly approved" in str(exc)
    else:
        raise AssertionError("Expected pending position edit plan to require approval")


def test_position_edit_optional_pdf_and_visual_recheck(tmp_path: Path, monkeypatch) -> None:
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Normal")],
    )
    state = service.create_task(CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=tmp_path / "out"))
    structure = service.analyze_thesis(state.task_id)
    service.build_position_index(state.task_id, structure)
    request = service.create_position_edit_request(
        state.task_id,
        position_id="pos:heading:000000",
        user_intent="改成一级标题",
    )
    edit_plan_id = str(request.summary["edit_plan_id"])

    def fake_convert(docx_path, *, output_dir=None, **_kwargs):
        output = Path(output_dir or tmp_path) / "edited.pdf"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"%PDF-1.4\n%fake\n")
        return PdfPreviewResult(
            ok=True,
            skipped=False,
            source_docx=str(docx_path),
            pdf_path=str(output),
            message="PDF exported by fake converter",
            provider="test_pdf",
        )

    visual_result = PdfVisualReviewResult.create(
        task_id=state.task_id,
        status="PASS",
        pdf_path=tmp_path / "out" / "unused.pdf",
        provider="fake_gemini",
        model_name="fake-vision",
        items=[],
    )
    visual_client = FakeVisualClient(visual_result)
    monkeypatch.setattr("tools.app.task_service.convert_docx_to_pdf", fake_convert)

    run = service.apply_position_edit_plan(
        edit_plan_id,
        approved=True,
        run_pdf_gate=True,
        run_visual_qa=True,
        visual_client=visual_client,
    )

    assert run.status == "applied"
    assert run.summary["pdf_gate_result_json"]
    assert run.summary["visual_review_json"]
    assert Path(str(run.summary["pdf_gate_result_json"])).exists()
    assert Path(str(run.summary["visual_review_json"])).exists()
    assert visual_client.calls
    snapshot = service.get_workflow_snapshot(state.task_id)
    assert snapshot["rebuild_runs"][0]["status"] == "PASS"
    assert snapshot["visual_review_runs"][0]["status"] == "PASS"
    assert snapshot["position_edit_runs"][0]["pdf_gate_result_json_path"].endswith("position_edit_pdf_gate_result.json")
