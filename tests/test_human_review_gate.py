import json
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx, create_complex_thesis_docx
from tools.app.models import CreateTaskRequest, TaskStatus
from tools.app.task_service import TaskService
from tools.core.format_planner import FormatPlanner, validate_format_plan_dict
from tools.core.human_review import DECISION_APPLY_SIMILAR, HumanReviewGate, ReviewDecision, queue_to_user_cards
from tools.core.position_indexer import PositionIndexer
from tools.core.template_profile import TemplateProfiler
from tools.core.thesis_analyzer import ThesisAnalyzer
from tools.db.database import initialize_database


def _sample_pipeline(tmp_path: Path):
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
    position_index = PositionIndexer().build(structure, document_id="task_demo")
    plan = FormatPlanner().create_plan(
        task_id="task_demo",
        thread_id="task_demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    return template, thesis, profile, structure, position_index, plan


def test_human_review_gate_builds_user_safe_cards(tmp_path: Path):
    *_, position_index, plan = _sample_pipeline(tmp_path)
    previews = {position.position_id: position.text_preview for position in position_index.positions}

    queue = HumanReviewGate().build_queue(task_id="task_demo", plan=plan, text_previews=previews)
    cards = queue_to_user_cards(queue)

    assert queue.schema_version == 1
    assert queue.summary["total"] == plan.summary["manual_review_count"] + plan.summary["blocking_count"]
    assert queue.summary["pending"] == queue.summary["total"]
    assert queue.items
    assert cards[0]["review_id"] == queue.items[0].review_id
    card_text = json.dumps(cards, ensure_ascii=False)
    assert "suggested_action_json" not in card_text
    assert "api_key" not in card_text.lower()
    assert "<w:" not in card_text


def test_human_review_cards_explain_object_level_safety(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template-object-review.docx", include_heading_styles=True)
    thesis = create_complex_thesis_docx(tmp_path / "thesis-object-review.docx", body_paragraph_count=1)
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="object-review-demo")
    plan = FormatPlanner().create_plan(
        task_id="object-review-demo",
        thread_id="object-review-demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )

    queue = HumanReviewGate().build_queue(
        task_id="object-review-demo",
        plan=plan,
        text_previews={position.position_id: position.text_preview for position in position_index.positions},
    )
    cards = queue_to_user_cards(queue)

    object_cards = [card for card in cards if "对象级位置" in card["suggested_action"]]
    assert object_cards
    assert all("不自动改写" in card["suggested_action"] for card in object_cards)
    assert all(card["risk_level"] in {"low", "medium", "high"} for card in object_cards)
    assert all(card["choices"] == ["accept", "skip"] for card in object_cards)
    assert all("change" not in card["choices"] for card in object_cards)


def test_apply_decisions_outputs_approved_plan_without_unconfirmed_actions(tmp_path: Path):
    *_, position_index, plan = _sample_pipeline(tmp_path)
    previews = {position.position_id: position.text_preview for position in position_index.positions}
    gate = HumanReviewGate()
    queue = gate.build_queue(task_id="task_demo", plan=plan, text_previews=previews)
    out_json = tmp_path / "approved_format_plan.json"
    decisions = [ReviewDecision(review_id=item.review_id, decision="accept") for item in queue.items]

    approved = gate.apply_decisions(plan=plan, queue=queue, decisions=decisions, output_path=out_json)

    assert out_json.exists()
    validate_format_plan_dict(approved.to_dict(), root=True)
    assert approved.summary["manual_review_count"] == 0
    assert approved.summary["review_summary"]["accepted"] == len(queue.items)
    assert all(action.review_status == "approved" for action in approved.actions)


def test_apply_decisions_can_skip_and_change_actions(tmp_path: Path):
    *_, position_index, plan = _sample_pipeline(tmp_path)
    previews = {position.position_id: position.text_preview for position in position_index.positions}
    gate = HumanReviewGate()
    queue = gate.build_queue(task_id="task_demo", plan=plan, text_previews=previews)
    assert len(queue.items) >= 2
    first, second = queue.items[0], queue.items[1]
    decisions = [
        ReviewDecision(review_id=first.review_id, decision="skip"),
        ReviewDecision(
            review_id=second.review_id,
            decision="change",
            final_action={"after": {"style_id": "Normal"}, "reason": "用户改为正文样式"},
        ),
    ]

    approved = gate.apply_decisions(plan=plan, queue=queue, decisions=decisions)

    assert first.action_id not in {action.action_id for action in approved.actions}
    changed = next(action for action in approved.actions if action.action_id == second.action_id)
    assert changed.source == "human_review"
    assert changed.after["style_id"] == "Normal"
    assert approved.summary["review_summary"]["pending"] == len(queue.items) - 2


def test_apply_decisions_can_apply_to_similar_style_actions(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template-similar.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-similar.docx",
        include_heading_styles=True,
        paragraphs=[
            ("1.1 研究背景", None),
            ("1.2 研究意义", None),
            ("这是正文段落。", None),
        ],
    )
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="similar-demo")
    plan = FormatPlanner().create_plan(
        task_id="similar-demo",
        thread_id="similar-demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    gate = HumanReviewGate()
    queue = gate.build_queue(
        task_id="similar-demo",
        plan=plan,
        text_previews={position.position_id: position.text_preview for position in position_index.positions},
    )
    cards = queue_to_user_cards(queue)
    style_cards = [card for card in cards if card["suggested_action"] == "套用样式 Heading2"]
    assert len(style_cards) == 2
    assert all(DECISION_APPLY_SIMILAR in card["choices"] for card in style_cards)

    approved = gate.apply_decisions(
        plan=plan,
        queue=queue,
        decisions=[ReviewDecision(review_id=style_cards[0]["review_id"], decision=DECISION_APPLY_SIMILAR)],
    )

    approved_heading_actions = [
        action
        for action in approved.actions
        if action.operation == "apply_style" and action.after.get("style_id") == "Heading2"
    ]
    assert len(approved_heading_actions) == 2
    assert approved.summary["review_summary"]["accepted"] == 2
    assert approved.summary["review_summary"]["applied_similar"] == 2
    assert approved.summary["review_summary"]["pending"] == len(queue.items) - 2
    assert all(action.review_status == "approved" for action in approved_heading_actions)
    assert all("应用到类似项" in action.reason for action in approved_heading_actions)


def test_task_service_review_persistence_and_approved_plan(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, profile, structure, position_index, plan = _sample_pipeline(tmp_path)
    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out",
        )
    )
    # Align plan identity with actual task id for DB persistence checks.
    plan = FormatPlanner().create_plan(
        task_id=state.task_id,
        thread_id=state.task_id,
        profile=profile,
        structure=structure,
        position_index=position_index,
    )

    queue = service.prepare_human_review(state.task_id, plan, position_index)
    queue_state = service.get_review_queue_state(state.task_id, queue)
    decisions = [ReviewDecision(review_id=item.review_id, decision="accept") for item in queue.items]
    approved = service.approve_format_plan(state.task_id, plan, queue, decisions)

    assert queue_state.total == len(queue.items)
    assert queue_state.pending == len(queue.items)
    assert approved.summary["review_summary"]["accepted"] == len(queue.items)
    with db.connection() as conn:
        review_rows = conn.execute("SELECT user_decision FROM review_items WHERE task_id = ?", (state.task_id,)).fetchall()
        patch_count = conn.execute("SELECT COUNT(*) FROM patches WHERE task_id = ?", (state.task_id,)).fetchone()[0]
        task = conn.execute("SELECT status, stage, progress FROM tasks WHERE task_id = ?", (state.task_id,)).fetchone()
    assert all(row["user_decision"] == "accept" for row in review_rows)
    assert patch_count == len(approved.actions)
    assert Path(tmp_path / "out" / state.task_id / "approved_format_plan.json").exists()
    assert task["status"] == TaskStatus.RUNNING.value
    assert task["stage"] == "human_review"
    assert task["progress"] == 78


def test_task_service_review_persistence_records_apply_to_similar(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template-similar-db.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-similar-db.docx",
        include_heading_styles=True,
        paragraphs=[("1.1 研究背景", None), ("1.2 研究意义", None)],
    )
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="similar-db-demo")
    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out-similar-db",
        )
    )
    plan = FormatPlanner().create_plan(
        task_id=state.task_id,
        thread_id=state.task_id,
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    queue = service.prepare_human_review(state.task_id, plan, position_index)

    approved = service.approve_format_plan(
        state.task_id,
        plan,
        queue,
        [ReviewDecision(review_id=queue.items[0].review_id, decision=DECISION_APPLY_SIMILAR)],
    )
    summary = service.repos.review_items.summary(state.task_id)
    with db.connection() as conn:
        review_rows = conn.execute(
            "SELECT user_decision FROM review_items WHERE task_id = ? ORDER BY review_id",
            (state.task_id,),
        ).fetchall()

    assert approved.summary["review_summary"]["accepted"] == 2
    assert summary["accept"] == 2
    assert summary["apply_similar"] == 2
    assert [row["user_decision"] for row in review_rows] == ["apply_similar", "apply_similar"]
