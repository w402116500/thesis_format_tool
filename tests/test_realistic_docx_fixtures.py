from __future__ import annotations

import json
import zipfile
from pathlib import Path

from tests.fixtures.docx_factory import create_complex_thesis_docx, create_corrupted_docx, create_minimal_docx
from tools.app.models import CreateTaskRequest, TaskStatus, WorkflowOptions
from tools.app.task_service import TaskService
from tools.core.position_indexer import PositionIndexer
from tools.core.thesis_analyzer import ThesisAnalyzer
from tools.db.database import initialize_database


def test_complex_thesis_fixture_indexes_mixed_real_world_structures(tmp_path: Path) -> None:
    thesis = create_complex_thesis_docx(tmp_path / "complex-thesis.docx", body_paragraph_count=45)

    structure = ThesisAnalyzer().analyze(thesis)
    index = PositionIndexer().build(structure, document_id="complex")

    assert structure.summary["paragraph_count"] >= 55
    assert structure.summary["object_counts"]["figure"] >= 2
    assert structure.summary["object_counts"]["table"] >= 2
    assert structure.summary["object_counts"]["equation"] == 1
    assert structure.summary["object_counts"]["header_footer"] == 2
    roles = {paragraph.detected_role for paragraph in structure.paragraphs}
    assert {"toc_heading", "abstract_heading", "heading_1", "heading_2", "figure_caption", "table_caption", "reference_heading", "reference_item"}.issubset(roles)
    assert any(position.object_type == "equation" for position in index.positions)
    assert any(position.object_type == "header_footer" for position in index.positions)
    assert any(position.object_type == "figure" and position.metadata.get("caption_paragraph_index") is not None for position in index.positions)
    assert any(position.object_type == "table" and position.metadata.get("caption_paragraph_index") is not None for position in index.positions)


def test_complex_check_only_workflow_handles_large_mixed_docx_without_outputs(tmp_path: Path) -> None:
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_complex_thesis_docx(tmp_path / "complex-workflow.docx", body_paragraph_count=70)
    output_dir = tmp_path / "out"

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=False, check_only=True, review_docx=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.formatted_docx is None
    assert result.review_docx is not None and Path(result.review_docx).exists()
    assert result.report_json is not None and Path(result.report_json).exists()
    assert result.report_html is not None and Path(result.report_html).exists()
    assert not (output_dir / result.task_id / "formatted.docx").exists()
    summary = json.loads(Path(result.report_json).read_text(encoding="utf-8"))["summary"]
    assert summary["text_rule_checks"]["checked"] >= 1
    assert summary["page_rule_checks"]["checked"] >= 1
    snapshot = service.get_workflow_snapshot(result.task_id)
    assert snapshot is not None
    assert snapshot["position_summary"]["total"] >= 70


def test_corrupted_docx_workflow_fails_gracefully_and_preserves_original(tmp_path: Path) -> None:
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_corrupted_docx(tmp_path / "corrupted.docx")
    before = thesis.read_bytes()

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=tmp_path / "out"),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.FAILED
    assert result.stage.value == "failed"
    assert "原文件未被覆盖" in result.message
    assert result.summary["error_type"] == "DOCX_CORRUPTION_RISK"
    assert thesis.read_bytes() == before
    with db.connection() as conn:
        row = conn.execute(
            "SELECT status, stage, progress, error_message FROM tasks WHERE task_id = ?",
            (result.task_id,),
        ).fetchone()
    assert row["status"] == "failed"
    assert row["stage"] == "failed"
    assert row["progress"] == 100
    assert "原文件未被覆盖" in row["error_message"]


def test_fixture_can_create_toc_and_tracked_change_parts(tmp_path: Path) -> None:
    docx = create_minimal_docx(
        tmp_path / "toc-tracked.docx",
        include_heading_styles=True,
        include_toc_field=True,
        include_tracked_changes=True,
        paragraphs=[("第1章 绪论", "Heading1")],
    )

    with zipfile.ZipFile(docx) as zf:
        document_xml = zf.read("word/document.xml").decode("utf-8")

    assert "TOC" in document_xml
    assert "<w:ins" in document_xml
    structure = ThesisAnalyzer().analyze(docx)
    assert any(paragraph.detected_role == "toc_heading" for paragraph in structure.paragraphs)
    assert any("修订痕迹段落" in paragraph.text for paragraph in structure.paragraphs)
