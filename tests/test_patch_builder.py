from dataclasses import replace
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx, create_complex_thesis_docx
from tools.app.models import CreateTaskRequest
from tools.app.task_service import TaskService
from tools.core.format_planner import FormatPlanAction, FormatPlanner
from tools.core.human_review import HumanReviewGate, ReviewDecision
from tools.core.patch_builder import PatchBuildError, PatchBuilder
from tools.core.position_indexer import PositionIndexer
from tools.core.template_profile import TemplateProfiler
from tools.core.thesis_analyzer import ThesisAnalyzer
from tools.db.database import initialize_database


def _sample_pipeline(tmp_path: Path, task_id: str = "task_demo"):
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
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
    plan = FormatPlanner().create_plan(
        task_id=task_id,
        thread_id=task_id,
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    queue = HumanReviewGate().build_queue(
        task_id=task_id,
        plan=plan,
        text_previews={position.position_id: position.text_preview for position in position_index.positions},
    )
    decisions = [ReviewDecision(review_id=item.review_id, decision="accept") for item in queue.items]
    approved = HumanReviewGate().apply_decisions(plan=plan, queue=queue, decisions=decisions)
    return template, thesis, profile, structure, position_index, approved


def test_patch_builder_converts_approved_plan_to_structured_patches(tmp_path: Path):
    *_, position_index, approved = _sample_pipeline(tmp_path)
    out_json = tmp_path / "patch_set.json"

    patch_set = PatchBuilder().build(plan=approved, position_index=position_index, out_json=out_json)

    assert patch_set.schema_version == 1
    assert out_json.exists()
    assert patch_set.summary["patch_count"] == len(patch_set.patches)
    assert patch_set.summary["record_count"] == len(patch_set.records)
    assert patch_set.summary["executable_patch_count"] >= 1
    assert patch_set.summary["patch_count"] >= 1
    assert all(patch.position_id.startswith("pos:") for patch in patch_set.patches)
    executable = [patch for patch in patch_set.patches if patch.apply_status == "pending"]
    assert executable
    assert all(patch.review_status == "approved" for patch in patch_set.patches)
    assert all("style_id" in patch.after for patch in executable)


def test_patch_builder_keeps_blocked_and_confirm_only_patch_records(tmp_path: Path):
    *_, position_index, approved = _sample_pipeline(tmp_path)
    actions = list(approved.actions)
    missing_position = replace(actions[0], action_id="act-missing", position_id="pos:paragraph:999999")
    confirm_role = FormatPlanAction(
        action_id="act-confirm",
        position_id=position_index.positions[1].position_id,
        operation="confirm_role",
        field="style",
        before={"style_id": position_index.positions[1].style_id},
        after={"style_id": position_index.positions[1].style_id},
        source="test",
        review_status="approved",
        risk_level="medium",
        reason="confirm only",
        user_location_label="第 2 段",
    )
    plan = replace(approved, actions=[missing_position, confirm_role])

    patch_set = PatchBuilder().build(plan=plan, position_index=position_index)

    assert patch_set.summary["patch_count"] == 0
    assert patch_set.summary["record_count"] == len(patch_set.records)
    assert patch_set.summary["executable_patch_count"] == 0
    assert patch_set.summary["blocking_count"] == 1
    assert patch_set.summary["skipped_count"] == 1
    assert {patch.apply_status for patch in patch_set.records} == {"blocked", "skipped"}
    assert any("position_id not found" in warning for warning in patch_set.warnings)
    assert any("does not modify DOCX" in (patch.error_message or "") for patch in patch_set.records)


def test_patch_builder_records_confirm_object_as_non_executable_patch(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template-object-patch.docx", include_heading_styles=True)
    thesis = create_complex_thesis_docx(tmp_path / "thesis-object-patch.docx", body_paragraph_count=2)
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="object-patch-demo")
    plan = FormatPlanner().create_plan(
        task_id="object-patch-demo",
        thread_id="object-patch-demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    queue = HumanReviewGate().build_queue(
        task_id="object-patch-demo",
        plan=plan,
        text_previews={position.position_id: position.text_preview for position in position_index.positions},
    )
    approved = HumanReviewGate().apply_decisions(
        plan=plan,
        queue=queue,
        decisions=[ReviewDecision(review_id=item.review_id, decision="accept") for item in queue.items],
    )

    patch_set = PatchBuilder().build(plan=approved, position_index=position_index)

    object_patches = [patch for patch in patch_set.records if patch.operation == "confirm_object"]
    assert object_patches
    assert not [patch for patch in patch_set.patches if patch.operation == "confirm_object"]
    assert all(patch.apply_status == "skipped" for patch in object_patches)
    assert all(patch.field == "object_safety" for patch in object_patches)
    assert all("does not modify DOCX" in (patch.error_message or "") for patch in object_patches)
    assert patch_set.summary["record_operation_counts"]["confirm_object"] == len(object_patches)
    assert patch_set.summary["skipped_count"] >= len(object_patches)


def test_patch_builder_rejects_before_style_mismatch(tmp_path: Path):
    *_, position_index, approved = _sample_pipeline(tmp_path)
    bad_action = replace(approved.actions[0], before={"style_id": "Mismatch"})
    plan = replace(approved, actions=[bad_action])

    try:
        PatchBuilder().build(plan=plan, position_index=position_index)
    except PatchBuildError as exc:
        assert "before.style_id mismatch" in str(exc)
    else:
        raise AssertionError("Expected PatchBuildError")


def test_task_service_build_patches_persists_pending_patch_rows(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, profile, structure, position_index, _ = _sample_pipeline(tmp_path)
    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out",
        )
    )
    *_, approved = _sample_pipeline(tmp_path, task_id=state.task_id)

    patch_set = service.build_patches(state.task_id, approved, position_index)

    assert patch_set.patches
    with db.connection() as conn:
        rows = conn.execute("SELECT apply_status, review_status FROM patches WHERE task_id = ?", (state.task_id,)).fetchall()
        task = conn.execute("SELECT status, stage, progress FROM tasks WHERE task_id = ?", (state.task_id,)).fetchone()
    assert len(rows) == len(patch_set.records)
    assert any(row["apply_status"] == "pending" for row in rows)
    assert all(row["apply_status"] in {"pending", "skipped"} for row in rows)
    assert all(row["review_status"] == "approved" for row in rows)
    assert Path(tmp_path / "out" / state.task_id / "patch_set.json").exists()
    assert task["stage"] == "applying"
    assert task["progress"] == 82
