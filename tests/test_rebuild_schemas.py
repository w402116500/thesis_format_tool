from pathlib import Path

import pytest

from tools.db.database import initialize_database
from tools.db.repositories import build_repositories
from tools.rebuild import (
    CONTENT_BLOCKS_SCHEMA_VERSION,
    MIGRATION_PLAN_SCHEMA_VERSION,
    REBUILD_RESULT_SCHEMA_VERSION,
    PDF_VISUAL_REVIEW_SCHEMA_VERSION,
    TEMPLATE_SLOTS_SCHEMA_VERSION,
    ContentBlock,
    ContentBlockSet,
    MigrationAction,
    MigrationPlan,
    RebuildArtifact,
    RebuildResult,
    RebuildStepResult,
    PdfVisualReviewItem,
    PdfVisualReviewResult,
    TemplateSlot,
    TemplateSlotSet,
)


def test_rebuild_schema_artifacts_round_trip(tmp_path: Path):
    block = ContentBlock.from_text(
        block_id="block-001",
        block_type="heading",
        order=0,
        text="第一章 绪论",
        role="heading_1",
        source_position_id="pos:heading:000001",
        style_id="Heading1",
        risk_level="low",
    )
    blocks = ContentBlockSet.create(
        source_document_id="doc-thesis",
        source_path="test_thesis/source_thesis.docx",
        source_hash="sha256:abc",
        blocks=[block],
    )
    blocks_path = blocks.write_json(tmp_path / "content_blocks.json")
    assert blocks.schema_version == CONTENT_BLOCKS_SCHEMA_VERSION
    assert ContentBlockSet.read_json(blocks_path).blocks[0].text_preview == "第一章 绪论"
    assert ContentBlockSet.read_json(blocks_path).summary["block_count"] == 1

    slot = TemplateSlot(
        slot_id="slot-body-001",
        slot_type="body",
        order=0,
        label="正文起始槽位",
        target_style_id="Normal",
        accepted_block_types=["heading", "paragraph"],
        required=True,
        confidence=0.91,
    ).validated()
    slots = TemplateSlotSet.create(
        template_document_id="doc-template",
        template_path="test_thesis/reference_template.docx",
        template_hash="sha256:def",
        slots=[slot],
    )
    slots_path = slots.write_json(tmp_path / "template_slots.json")
    assert slots.schema_version == TEMPLATE_SLOTS_SCHEMA_VERSION
    assert TemplateSlotSet.read_json(slots_path).slots[0].preserves_template_structure is True

    action = MigrationAction(
        action_id="move-001",
        source_block_id=block.block_id,
        target_slot_id=slot.slot_id,
        operation="insert",
        order=0,
        target_style_id="Heading1",
        confidence=0.92,
        risk_level="low",
        review_status="not_required",
        reason="标题块映射到模板正文起始槽位",
    ).validated()
    plan = MigrationPlan.create(
        task_id="task-real-sample",
        source_document_id="doc-thesis",
        template_document_id="doc-template",
        content_blocks_path=blocks_path,
        template_slots_path=slots_path,
        actions=[action],
    )
    plan_path = plan.write_json(tmp_path / "migration_plan.json")
    assert plan.schema_version == MIGRATION_PLAN_SCHEMA_VERSION
    assert MigrationPlan.read_json(plan_path).summary["action_count"] == 1

    result = RebuildResult.create(
        task_id="task-real-sample",
        migration_plan_path=plan_path,
        status="WARNING",
        deliverable=True,
        artifacts=[RebuildArtifact("formatted_docx", str(tmp_path / "formatted.docx"))],
        steps=[
            RebuildStepResult(
                action_id=action.action_id,
                source_block_id=block.block_id,
                target_slot_id=slot.slot_id,
                status="planned",
                message="Phase 84 only defines schema; no DOCX mutation yet",
                output_position_id="P-000001",
            ).validated()
        ],
    )
    result_path = result.write_json(tmp_path / "rebuild_result.json")
    assert result.schema_version == REBUILD_RESULT_SCHEMA_VERSION
    assert RebuildResult.read_json(result_path).steps[0].output_position_id == "P-000001"

    visual = PdfVisualReviewResult.create(task_id="task-real-sample", status="PASS", pdf_path=tmp_path / "formatted.pdf")
    assert visual.schema_version == PDF_VISUAL_REVIEW_SCHEMA_VERSION


def test_rebuild_schema_validation_rejects_bad_versions_and_duplicates(tmp_path: Path):
    bad_path = tmp_path / "bad.json"
    bad_path.write_text('{"schema_version":"content_blocks.v2"}', encoding="utf-8")
    with pytest.raises(ValueError, match="schema_version"):
        ContentBlockSet.read_json(bad_path)

    block = ContentBlock.from_text(
        block_id="dup",
        block_type="paragraph",
        order=0,
        text="正文",
    )
    with pytest.raises(ValueError, match="duplicate block_id"):
        ContentBlockSet.create(
            source_document_id="doc",
            source_path="x.docx",
            source_hash=None,
            blocks=[block, block],
        )

    with pytest.raises(ValueError, match="block_type"):
        ContentBlock.from_text(
            block_id="bad",
            block_type="raw_ooxml",
            order=0,
            text="<w:p/>",
        )


def test_rebuild_database_tables_and_repository_persistence(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    repos = build_repositories(db)
    task = repos.tasks.create(
        template_path="test_thesis/reference_template.docx",
        thesis_path="test_thesis/source_thesis.docx",
        output_dir=str(tmp_path),
    )
    template_doc = repos.documents.add(
        task_id=task.task_id,
        kind="template",
        file_path="test_thesis/reference_template.docx",
        file_hash="template-hash",
    )
    thesis_doc = repos.documents.add(
        task_id=task.task_id,
        kind="thesis",
        file_path="test_thesis/source_thesis.docx",
        file_hash="thesis-hash",
    )
    block = ContentBlock.from_text(
        block_id="block-001",
        block_type="paragraph",
        order=0,
        text="测试正文",
        role="body",
        risk_level="medium",
    )
    blocks = ContentBlockSet.create(
        source_document_id=thesis_doc,
        source_path="test_thesis/source_thesis.docx",
        source_hash="thesis-hash",
        blocks=[block],
    )
    blocks_path = blocks.write_json(tmp_path / "content_blocks.json")
    assert repos.rebuild_artifacts.replace_content_blocks(
        task_id=task.task_id,
        source_document_id=thesis_doc,
        artifact_json_path=blocks_path,
        block_set=blocks,
    ) == 1

    slot = TemplateSlot(
        slot_id="slot-001",
        slot_type="body",
        order=0,
        label="正文槽位",
        accepted_block_types=["paragraph"],
    ).validated()
    slots = TemplateSlotSet.create(
        template_document_id=template_doc,
        template_path="test_thesis/reference_template.docx",
        template_hash="template-hash",
        slots=[slot],
    )
    slots_path = slots.write_json(tmp_path / "template_slots.json")
    assert repos.rebuild_artifacts.replace_template_slots(
        task_id=task.task_id,
        template_document_id=template_doc,
        artifact_json_path=slots_path,
        slot_set=slots,
    ) == 1

    action = MigrationAction(
        action_id="action-001",
        source_block_id=block.block_id,
        target_slot_id=slot.slot_id,
        operation="insert",
        order=0,
        review_status="required",
    ).validated()
    plan = MigrationPlan.create(
        task_id=task.task_id,
        source_document_id=thesis_doc,
        template_document_id=template_doc,
        content_blocks_path=blocks_path,
        template_slots_path=slots_path,
        actions=[action],
    )
    plan_path = plan.write_json(tmp_path / "migration_plan.json")
    plan_id = repos.rebuild_artifacts.add_migration_plan(
        task_id=task.task_id,
        plan_json_path=plan_path,
        plan=plan,
    )

    result = RebuildResult.create(
        task_id=task.task_id,
        migration_plan_path=plan_path,
        status="PASS",
        deliverable=True,
        artifacts=[RebuildArtifact("formatted_docx", str(tmp_path / "formatted.docx"))],
        steps=[
            RebuildStepResult(
                action_id=action.action_id,
                source_block_id=block.block_id,
                target_slot_id=slot.slot_id,
                status="planned",
                message="schema smoke",
            )
        ],
    )
    result_path = result.write_json(tmp_path / "rebuild_result.json")
    rebuild_id = repos.rebuild_artifacts.add_rebuild_run(
        task_id=task.task_id,
        migration_plan_id=plan_id,
        rebuild_result_json_path=result_path,
        result=result,
    )

    visual_result = PdfVisualReviewResult.create(
        task_id=task.task_id,
        status="WARNING",
        pdf_path=tmp_path / "formatted.pdf",
        model_name="gemini-3-flash-preview",
        items=[
            PdfVisualReviewItem(
                visual_issue_id="V-000001",
                page=1,
                severity="WARNING",
                issue_type="margin_suspicious",
                region="页面上半部分",
                description="标题区域疑似留白过大",
                suggestion="人工核对",
                position_id="P-000001",
            )
        ],
    )
    visual_path = visual_result.write_json(tmp_path / "pdf_visual_review.json")
    visual_review_id = repos.rebuild_artifacts.add_visual_review_run(
        task_id=task.task_id,
        visual_review_json_path=visual_path,
        result=visual_result,
    )

    provider_id = repos.rebuild_artifacts.add_provider_capability(
        task_id=task.task_id,
        provider_name="zatechs_gemini",
        model_name="gemini-3-flash-preview",
        capability={"streaming": "optional", "pdf_input": True, "json_output": True},
        status="configured",
    )

    with db.connection() as conn:
        table_names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {
            "content_blocks",
            "template_slots",
            "migration_plans",
            "rebuild_runs",
            "provider_capabilities",
            "visual_review_runs",
        }.issubset(table_names)
        assert conn.execute("SELECT COUNT(*) FROM content_blocks WHERE task_id=?", (task.task_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM template_slots WHERE task_id=?", (task.task_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT plan_id FROM migration_plans WHERE task_id=?", (task.task_id,)).fetchone()[0] == plan_id
        assert conn.execute("SELECT rebuild_id FROM rebuild_runs WHERE task_id=?", (task.task_id,)).fetchone()[0] == rebuild_id
        assert conn.execute("SELECT provider_id FROM provider_capabilities WHERE task_id=?", (task.task_id,)).fetchone()[0] == provider_id
        assert conn.execute("SELECT visual_review_id FROM visual_review_runs WHERE task_id=?", (task.task_id,)).fetchone()[0] == visual_review_id

    visual_rows = repos.rebuild_artifacts.list_visual_review_runs(task.task_id)
    assert visual_rows[0]["status"] == "WARNING"
    assert visual_rows[0]["summary_json"]["status"] == "WARNING"

    rows = repos.rebuild_artifacts.list_content_blocks(task.task_id)
    assert rows[0]["metadata_json"] == {}
    assert rows[0]["artifact_json_path"] == str(blocks_path)


def test_provider_capability_repository_replaces_latest_global_snapshot(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    repos = build_repositories(db)

    first_count = repos.rebuild_artifacts.replace_provider_capabilities(
        capabilities=[
            {
                "provider_name": "deepseek_text_agent",
                "display_name": "DeepSeek 文本 Agent",
                "category": "model",
                "status": "READY",
                "configured": True,
                "available": True,
                "user_message": "已配置",
                "model_name": "deepseek-v4-flash",
                "details": ["API Key：已配置"],
                "capability": {"api_key_present": True},
                "checked_at": "2026-05-27T00:00:00+00:00",
            }
        ]
    )
    second_count = repos.rebuild_artifacts.replace_provider_capabilities(
        capabilities=[
            {
                "provider_name": "pdf_gate",
                "display_name": "PDF Gate",
                "category": "pdf_gate",
                "status": "DEGRADED",
                "configured": False,
                "available": False,
                "user_message": "PDF 导出工具均不可用",
                "details": ["Word COM：不可用"],
                "capability": {"can_export_pdf": False},
                "checked_at": "2026-05-27T01:00:00+00:00",
            }
        ]
    )
    rows = repos.rebuild_artifacts.list_latest_provider_capabilities()

    assert first_count == 1
    assert second_count == 1
    assert len(rows) == 1
    assert rows[0]["provider_name"] == "pdf_gate"
    assert rows[0]["capability_json"]["display_name"] == "PDF Gate"
