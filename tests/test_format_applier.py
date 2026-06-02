import hashlib
import zipfile
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree as ET

from tests.fixtures.docx_factory import create_minimal_docx
from tools.app.models import CreateTaskRequest
from tools.app.task_service import TaskService
from tools.core.format_applier import ApplyResult, FormatApplier
from tools.core.format_planner import FormatPlanner
from tools.core.human_review import HumanReviewGate, ReviewDecision
from tools.core.patch_builder import PatchBuilder
from tools.core.position_indexer import PositionIndexer
from tools.core.template_profile import NS, _attr, _read_xml, TemplateProfiler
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
    return template, thesis, profile, structure, position_index, approved, patch_set


def _paragraph_styles(docx: Path) -> list[str | None]:
    with zipfile.ZipFile(docx) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body = root.find("w:body", NS)
    assert body is not None
    styles = []
    for p in body.findall("w:p", NS):
        text = "".join(t.text or "" for t in p.findall(".//w:t", NS))
        if not text.strip():
            continue
        styles.append(_attr(p.find("w:pPr/w:pStyle", NS), "val"))
    return styles


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_format_applier_changes_only_targeted_styles_and_preserves_text(tmp_path: Path):
    _, thesis, _, _, position_index, _, patch_set = _sample_pipeline(tmp_path)
    before_hash = _sha256(thesis)
    output = tmp_path / "formatted.docx"

    result = FormatApplier().apply(input_docx=thesis, output_docx=output, patch_set=patch_set, position_index=position_index, result_json=tmp_path / "apply_result.json")

    assert output.exists()
    assert _sha256(thesis) == before_hash
    assert result.summary["failed"] == 0
    assert result.summary["applied"] == patch_set.summary["executable_patch_count"]
    styles = _paragraph_styles(output)
    assert styles[0] == "Heading1"
    assert styles[2] == "Normal"
    assert _paragraph_styles(thesis)[0] == "Normal"
    with zipfile.ZipFile(output) as zf:
        text = zf.read("word/document.xml").decode("utf-8")
    assert "第1章 绪论" in text
    assert "这是正文段落。" in text


def test_apply_result_read_json_rejects_unsupported_schema(tmp_path: Path):
    path = tmp_path / "apply_result.json"
    path.write_text(
        '{"schema_version": 999, "input_path": "in.docx", "output_path": "out.docx", "patch_results": []}',
        encoding="utf-8",
    )

    try:
        ApplyResult.read_json(path)
    except ValueError as exc:
        assert "schema_version" in str(exc)
    else:
        raise AssertionError("Expected unsupported schema_version to fail")


def test_format_applier_reports_before_style_mismatch(tmp_path: Path):
    _, thesis, _, _, position_index, _, patch_set = _sample_pipeline(tmp_path)
    bad_patch = replace(patch_set.patches[0], before={"style_id": "Mismatch"})
    bad_set = replace(patch_set, patches=[bad_patch])

    result = FormatApplier().apply(input_docx=thesis, output_docx=tmp_path / "bad.docx", patch_set=bad_set, position_index=position_index)

    assert result.summary["failed"] == 1
    assert "before.style_id mismatch" in result.patch_results[0].message


def test_format_applier_skips_later_high_risk_patch_after_failure(tmp_path: Path):
    _, thesis, _, _, position_index, _, patch_set = _sample_pipeline(tmp_path)
    failing = replace(patch_set.patches[0], before={"style_id": "Mismatch"})
    later_low = replace(patch_set.patches[1], risk_level="low")
    later_high = replace(patch_set.patches[-1], risk_level="high")
    safe_set = replace(patch_set, patches=[failing, later_low, later_high])

    result = FormatApplier().apply(
        input_docx=thesis,
        output_docx=tmp_path / "high-risk-skip.docx",
        patch_set=safe_set,
        position_index=position_index,
    )

    assert [item.status for item in result.patch_results] == ["failed", "applied", "skipped"]
    assert "after previous patch failure" in result.patch_results[-1].message
    assert result.summary["failed"] == 1
    assert result.summary["skipped"] == 1


def test_task_service_apply_format_patches_updates_db_status(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, _, _, position_index, _, _ = _sample_pipeline(tmp_path, task_id="fixture")
    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out",
        )
    )
    _, _, profile, structure, position_index, approved, patch_set = _sample_pipeline(tmp_path / "actual", task_id=state.task_id)

    # Rebuild against the task's real thesis path so before-style checks match.
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id=state.task_id)
    plan = FormatPlanner().create_plan(task_id=state.task_id, thread_id=state.task_id, profile=profile, structure=structure, position_index=position_index)
    queue = HumanReviewGate().build_queue(task_id=state.task_id, plan=plan, text_previews={p.position_id: p.text_preview for p in position_index.positions})
    approved = HumanReviewGate().apply_decisions(plan=plan, queue=queue, decisions=[ReviewDecision(review_id=i.review_id, decision="accept") for i in queue.items])
    patch_set = service.build_patches(state.task_id, approved, position_index)

    result = service.apply_format_patches(state.task_id, patch_set, position_index)

    assert result.summary["failed"] == 0
    assert Path(tmp_path / "out" / state.task_id / "formatted.docx").exists()
    assert Path(tmp_path / "out" / state.task_id / "apply_result.json").exists()
    with db.connection() as conn:
        patch_rows = conn.execute("SELECT operation, apply_status FROM patches WHERE task_id = ?", (state.task_id,)).fetchall()
        task = conn.execute("SELECT status, stage, progress FROM tasks WHERE task_id = ?", (state.task_id,)).fetchone()
    assert any(row["apply_status"] == "applied" for row in patch_rows)
    assert all(
        row["apply_status"] == "applied" if row["operation"] == "apply_style" else row["apply_status"] == "skipped"
        for row in patch_rows
    )
    assert task["status"] == "running"
    assert task["stage"] == "applying"
    assert task["progress"] == 90
