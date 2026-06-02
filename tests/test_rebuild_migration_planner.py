from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx
from tools.rebuild import MigrationPlanner, TemplateSlotDetector, ThesisContentExtractor
from tools.rebuild.schemas import ContentBlock, ContentBlockSet, TemplateSlot, TemplateSlotSet


def test_migration_planner_maps_blocks_to_expected_slots(tmp_path: Path):
    blocks = ContentBlockSet.create(
        source_document_id="doc-thesis",
        source_path="thesis.docx",
        source_hash="sha256:thesis",
        blocks=[
            ContentBlock.from_text(block_id="b-abs", block_type="abstract_heading", order=0, text="摘要"),
            ContentBlock.from_text(block_id="b-body", block_type="paragraph", order=1, text="正文段落", risk_level="low"),
            ContentBlock.from_text(block_id="b-ref", block_type="reference_item", order=2, text="[1] 文献"),
            ContentBlock.from_text(
                block_id="b-table",
                block_type="table",
                order=3,
                text="表格",
                risk_level="medium",
                object_ref="table:1",
            ),
        ],
    )
    slots = TemplateSlotSet.create(
        template_document_id="doc-template",
        template_path="template.docx",
        template_hash="sha256:template",
        slots=[
            TemplateSlot(slot_id="slot-abstract", slot_type="abstract", order=0, label="摘要", accepted_block_types=["abstract_heading", "paragraph"], confidence=0.8),
            TemplateSlot(slot_id="slot-body", slot_type="body", order=1, label="正文", accepted_block_types=["heading", "paragraph", "table"], required=True, confidence=0.86),
            TemplateSlot(slot_id="slot-refs", slot_type="references", order=2, label="参考文献", accepted_block_types=["reference_item"], confidence=0.72),
        ],
    )

    plan = MigrationPlanner().plan(
        task_id="task-1",
        content_blocks=blocks,
        template_slots=slots,
        out_json=tmp_path / "migration_plan.json",
    )

    assert plan.summary["action_count"] == 4
    target_by_block = {action.source_block_id: action.target_slot_id for action in plan.actions}
    assert target_by_block["b-abs"] == "slot-abstract"
    assert target_by_block["b-body"] == "slot-body"
    assert target_by_block["b-ref"] == "slot-refs"
    assert target_by_block["b-table"] == "slot-body"
    table_action = next(action for action in plan.actions if action.source_block_id == "b-table")
    assert table_action.review_status == "required"
    assert table_action.risk_level in {"medium", "high"}
    assert all(action.operation == "insert" for action in plan.actions)
    assert Path(tmp_path / "migration_plan.json").exists()


def test_migration_planner_marks_unmapped_when_no_slots():
    blocks = ContentBlockSet.create(
        source_document_id="doc-thesis",
        source_path="thesis.docx",
        source_hash=None,
        blocks=[ContentBlock.from_text(block_id="b1", block_type="paragraph", order=0, text="正文")],
    )
    slots = TemplateSlotSet.create(
        template_document_id="doc-template",
        template_path="template.docx",
        template_hash=None,
        slots=[],
    )

    plan = MigrationPlanner().plan(task_id="task-1", content_blocks=blocks, template_slots=slots)

    assert plan.summary["unmapped_count"] == 1
    assert plan.actions[0].operation == "skip"
    assert plan.actions[0].risk_level == "blocking"
    assert plan.actions[0].review_status == "required"


def test_migration_planner_defers_p2_equation_without_target_slot(tmp_path: Path):
    blocks = ContentBlockSet.create(
        source_document_id="doc-thesis",
        source_path="thesis.docx",
        source_hash=None,
        blocks=[
            ContentBlock.from_text(
                block_id="b-equation",
                block_type="equation",
                order=0,
                text="E=mc^2",
                role="equation",
                source_position_id="pos:equation:000000",
                risk_level="high",
                requires_review=True,
                metadata={"migration_tier": "P2"},
            )
        ],
    )
    slots = TemplateSlotSet.create(
        template_document_id="doc-template",
        template_path="template.docx",
        template_hash=None,
        slots=[
            TemplateSlot(
                slot_id="slot-body",
                slot_type="body",
                order=0,
                label="正文",
                accepted_block_types=["paragraph", "heading", "equation"],
                required=True,
                confidence=0.9,
            )
        ],
    )

    plan = MigrationPlanner().plan(task_id="task-p2", content_blocks=blocks, template_slots=slots, out_json=tmp_path / "plan.json")

    assert plan.summary["action_count"] == 1
    action = plan.actions[0]
    assert action.operation == "skip"
    assert action.target_slot_id == "p2-deferred"
    assert action.review_status == "required"
    assert action.risk_level == "high"
    assert action.metadata["migration_tier"] == "P2"
    assert action.metadata["safe_default"] == "skip_without_mutation"
    assert "P2 对象" in action.reason


def test_real_docx_baseline_generates_migration_plan(tmp_path: Path):
    template = Path("test_thesis/reference_template.docx")
    thesis = Path("test_thesis/source_thesis.docx")
    if not template.exists() or not thesis.exists():
        return

    blocks_path = tmp_path / "real_content_blocks.json"
    slots_path = tmp_path / "real_template_slots.json"
    plan_path = tmp_path / "real_migration_plan.json"
    blocks = ThesisContentExtractor().extract(thesis, source_document_id="real-thesis", out_json=blocks_path)
    slots = TemplateSlotDetector().detect(template, template_document_id="real-template", out_json=slots_path)

    plan = MigrationPlanner().plan(
        task_id="real-baseline",
        content_blocks=blocks,
        template_slots=slots,
        content_blocks_path=blocks_path,
        template_slots_path=slots_path,
        out_json=plan_path,
    )

    assert plan_path.exists()
    assert plan.source_document_id == "real-thesis"
    assert plan.template_document_id == "real-template"
    assert plan.summary["action_count"] == blocks.summary["block_count"]
    assert plan.summary["unmapped_count"] == 0
    assert len(plan.actions) > 100
    assert any(action.target_slot_id.startswith("slot:body") for action in plan.actions)
    assert any(action.review_status == "required" for action in plan.actions)
    assert any(action.metadata.get("source_position_id") for action in plan.actions)
