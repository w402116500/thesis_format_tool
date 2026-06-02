
import json
from pathlib import Path
import zipfile
from xml.etree import ElementTree as ET

from tests.fixtures.docx_factory import create_minimal_docx
from tools.app.models import CreateTaskRequest, TaskStatus, WorkflowOptions
from tools.app.task_service import TaskService
from tools.core.human_review import ReviewDecision
from tools.core.pdf_preview import PdfPreviewResult
from tools.core.template_profile import NS, _read_xml
from tools.db.database import initialize_database
from tools.db.repositories import sha256_file


def _sample_files(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板占位内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("1.1 研究背景", "Heading2"),
            ("这是正文段落。", None),
            ("参考文献", None),
            ("[1] 张三. 示例文献.", None),
        ],
    )
    return template, thesis, tmp_path / "out"


def _docx_text(docx: Path) -> str:
    with zipfile.ZipFile(docx) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    return "".join(node.text or "" for node in root.findall(".//w:t", NS))


def _fake_pdf_success(docx_path, *, output_dir=None, **_kwargs):
    pdf = Path(output_dir or Path(docx_path).parent) / (Path(docx_path).stem + ".pdf")
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4\n% template-first smoke\n")
    return PdfPreviewResult(
        ok=True,
        skipped=False,
        source_docx=str(docx_path),
        pdf_path=str(pdf),
        message="PDF 导出成功",
        error_type=None,
    )


def _fake_pdf_unavailable(docx_path, *, output_dir=None, **_kwargs):
    return PdfPreviewResult(
        ok=False,
        skipped=True,
        source_docx=str(docx_path),
        pdf_path=None,
        message="未检测到 LibreOffice，已跳过页面预览/PDF 转换",
        error_type="LIBREOFFICE_UNAVAILABLE",
    )


def test_template_first_workflow_builds_from_template_and_records_artifacts(tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)
    template_hash = sha256_file(template)
    thesis_hash = sha256_file(thesis)
    monkeypatch.setattr("tools.app.task_service.convert_docx_to_pdf", _fake_pdf_success)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, template_first_rebuild=True, visual_qa=False, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.summary["mode"] == "template_first_rebuild"
    assert result.summary["pdf_export_ok"] is True
    assert result.formatted_docx is not None
    formatted = Path(result.formatted_docx)
    assert formatted.exists() and zipfile.is_zipfile(formatted)
    assert sha256_file(template) == template_hash
    assert sha256_file(thesis) == thesis_hash
    text = _docx_text(formatted)
    assert "第1章 绪论" in text
    assert "这是正文段落。" in text
    assert "模板占位内容" not in text

    task_dir = out / result.task_id
    for name in [
        "content_blocks.json",
        "template_slots.json",
        "migration_plan.json",
        "approved_migration_plan.json",
        "rebuild_result.json",
        "pdf_gate_result.json",
        "report.json",
        "report.html",
        "comparison.md",
    ]:
        assert (task_dir / name).exists(), name
    report = json.loads((task_dir / "report.json").read_text(encoding="utf-8"))
    assert report["summary"]["mode"] == "template_first_rebuild"
    assert report["summary"]["pdf_gate"]["status"] == "PASS"
    assert report["summary"]["ready_for_visual_qa"] is True

    snapshot = service.get_workflow_snapshot(result.task_id)
    assert snapshot is not None
    assert snapshot["rebuild_runs"]
    assert snapshot["rebuild_runs"][0]["status"] == "PASS"
    assert snapshot["outputs"]["formatted_docx"] == str(formatted)
    assert snapshot["outputs"]["formatted_pdf"].endswith("formatted.pdf")
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM content_blocks WHERE task_id=?", (result.task_id,)).fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM template_slots WHERE task_id=?", (result.task_id,)).fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM migration_plans WHERE task_id=?", (result.task_id,)).fetchone()[0] >= 2
        assert conn.execute("SELECT COUNT(*) FROM rebuild_runs WHERE task_id=?", (result.task_id,)).fetchone()[0] >= 2


def test_template_first_workflow_pauses_for_migration_review_and_resumes(tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)
    monkeypatch.setattr("tools.app.task_service.convert_docx_to_pdf", _fake_pdf_success)

    paused = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=True, template_first_rebuild=True, visual_qa=False, run_ooxml_validation=False),
    )

    assert paused.status == TaskStatus.WAITING_REVIEW
    assert paused.formatted_docx is None
    review_state = service.get_review_queue_state_for_task(paused.task_id)
    assert review_state.pending >= 1
    assert review_state.cards[0].choices == ["accept", "skip"]
    assert "迁移" in review_state.cards[0].suggested_action

    decisions = [ReviewDecision(review_id=card.review_id, decision="accept") for card in review_state.cards]
    resumed = service.resume_after_review(
        paused.task_id,
        decisions,
        WorkflowOptions(require_review=True, template_first_rebuild=True, visual_qa=False, run_ooxml_validation=False),
    )

    assert resumed.status == TaskStatus.COMPLETED
    assert resumed.formatted_docx and Path(resumed.formatted_docx).exists()
    assert resumed.summary["mode"] == "template_first_rebuild"
    approved = json.loads((out / paused.task_id / "approved_migration_plan.json").read_text(encoding="utf-8"))
    assert approved["summary"]["review_decision_counts"]["accept"] == len(decisions)
    assert service.get_review_queue_state_for_task(paused.task_id).pending == 0


def test_template_first_visual_unavailable_preserves_pdf_gate_not_deliverable(tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)
    monkeypatch.setattr("tools.app.task_service.convert_docx_to_pdf", _fake_pdf_unavailable)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, template_first_rebuild=True, visual_qa=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.WAITING_REVIEW
    assert result.formatted_docx and Path(result.formatted_docx).exists()
    assert result.summary["mode"] == "template_first_rebuild"
    assert result.summary["pdf_export_ok"] is False
    assert result.summary["visual_review_status"] == "UNAVAILABLE"
    assert result.summary["visual_review_pending"] is True
    report = json.loads((out / result.task_id / "report.json").read_text(encoding="utf-8"))
    assert report["summary"]["deliverable"] is False
    assert report["summary"]["delivery_status"] == "not_deliverable"
    review_state = service.get_review_queue_state_for_task(result.task_id)
    assert review_state.pending == 1
    assert "未检测到 LibreOffice" in review_state.cards[0].reason


def test_legacy_patch_workflow_remains_available_when_template_first_disabled(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, template_first_rebuild=False, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.summary.get("mode") != "template_first_rebuild"
    task_dir = out / result.task_id
    assert (task_dir / "patch_set.json").exists()
    assert not (task_dir / "content_blocks.json").exists()


def test_phase110_workflow_records_pipeline_artifacts_and_section_coverage(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)
    template_hash = sha256_file(template)
    thesis_hash = sha256_file(thesis)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(
            require_review=False,
            phase110_rebuild=True,
            phase110_pdf_gate=False,
            review_docx=True,
            run_ooxml_validation=False,
        ),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.summary["mode"] == "phase110_template_skeleton"
    assert result.summary["section_node_count"] >= 2
    assert result.summary["empty_section_node_count"] == 0
    assert result.summary["section_content_warning_count"] == 0
    assert result.summary["section_content_scope_counts"]["direct"] >= 1
    assert result.summary["deliverable"] is True
    assert result.formatted_docx is not None
    formatted = Path(result.formatted_docx)
    assert formatted.exists() and zipfile.is_zipfile(formatted)
    assert sha256_file(template) == template_hash
    assert sha256_file(thesis) == thesis_hash
    text = _docx_text(formatted)
    assert "第1章 绪论" in text
    assert "1.1 研究背景" in text
    assert "这是正文段落。" in text

    task_dir = out / result.task_id
    for name in [
        "openxml_inventory.source.json",
        "openxml_inventory.template.json",
        "template_profile.json",
        "source_semantic_model.json",
        "template_skeleton.docx",
        "template_skeleton_map.json",
        "render_plan.json",
        "formatted.docx",
        "rebuild_result.json",
        "template_parity_report.json",
        "template_parity_report.html",
        "phase110_pipeline_summary.json",
        "report.json",
        "report.html",
        "comparison.md",
        "review.docx",
    ]:
        assert (task_dir / name).exists(), name
    report = json.loads((task_dir / "report.json").read_text(encoding="utf-8"))
    assert report["summary"]["mode"] == "phase110_template_skeleton"
    assert report["summary"]["phase110"]["parity_status"] in {"PASS", "WARNING"}
    assert "phase110_parity_checks" in report["summary"]
    assert any(
        item["check_id"] == "source_section_content_assignment" and item["status"] == "PASS"
        for item in report["summary"]["phase110_parity_checks"]
    )

    snapshot = service.get_workflow_snapshot(result.task_id)
    assert snapshot is not None
    assert snapshot["outputs"]["phase110_pipeline_summary"].endswith("phase110_pipeline_summary.json")
    assert snapshot["outputs"]["phase110_source_semantic_model"].endswith("source_semantic_model.json")
    assert snapshot["outputs"]["phase110_acceptance_report"].endswith("phase110_acceptance_report.json")
    assert snapshot["outputs"]["delivery_manifest"].endswith("delivery_manifest.json")
    assert snapshot["outputs"]["latest_output_manifest"].endswith("latest-output.json")
    delivery_manifest = json.loads(Path(snapshot["outputs"]["delivery_manifest"]).read_text(encoding="utf-8"))
    latest_manifest = json.loads(Path(snapshot["outputs"]["latest_output_manifest"]).read_text(encoding="utf-8"))
    assert delivery_manifest["schema_version"] == "workflow_delivery_manifest.v1"
    assert delivery_manifest["task_id"] == result.task_id
    assert delivery_manifest["mode"] == "phase110_template_skeleton"
    assert delivery_manifest["outputs"]["formatted_docx"] == str(formatted)
    assert delivery_manifest["outputs"]["phase110_acceptance_report"].endswith("phase110_acceptance_report.json")
    assert latest_manifest["task_id"] == result.task_id
    assert latest_manifest["outputs"]["formatted_docx"] == str(formatted)
    assert snapshot["rebuild_runs"]
    assert snapshot["rebuild_runs"][0]["status"] in {"PASS", "WARNING"}
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reports WHERE task_id=?", (result.task_id,)).fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE task_id=? AND kind LIKE 'phase110_%'", (result.task_id,)).fetchone()[0] >= 5
        assert conn.execute("SELECT COUNT(*) FROM rebuild_runs WHERE task_id=?", (result.task_id,)).fetchone()[0] >= 1
