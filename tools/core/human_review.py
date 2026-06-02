"""Human review gate for structured format plans.

The gate turns `manual_review` and `blocking` plan actions into user-facing
review items, records decisions, and emits `approved_format_plan.json` without
exposing raw prompts or OOXML internals.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

from tools.core.format_planner import FormatPlan, FormatPlanAction, validate_format_plan_dict
from tools.db.database import utc_now_iso

DECISION_ACCEPT = "accept"
DECISION_CHANGE = "change"
DECISION_SKIP = "skip"
DECISION_BLOCK = "block"
DECISION_APPLY_SIMILAR = "apply_similar"
VALID_DECISIONS = {DECISION_ACCEPT, DECISION_CHANGE, DECISION_SKIP, DECISION_BLOCK, DECISION_APPLY_SIMILAR}


@dataclass(frozen=True)
class ReviewItem:
    review_id: str
    task_id: str
    action_id: str
    position_id: str
    issue: str
    suggested_action: dict[str, Any]
    text_preview: str | None
    user_location_label: str | None
    risk_level: str
    reason: str
    user_decision: str | None = None
    final_action: dict[str, Any] | None = None
    decided_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReviewDecision:
    review_id: str
    decision: str
    final_action: dict[str, Any] | None = None
    apply_to_similar: bool = False


@dataclass(frozen=True)
class ReviewQueue:
    schema_version: int
    task_id: str
    items: list[ReviewItem] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["items"] = [item.to_dict() for item in self.items]
        return data


class HumanReviewGate:
    def build_queue(self, *, task_id: str, plan: FormatPlan, text_previews: Mapping[str, str] | None = None) -> ReviewQueue:
        previews = dict(text_previews or {})
        items: list[ReviewItem] = []
        for action in plan.actions:
            if action.review_status not in {"manual_review", "blocking"}:
                continue
            items.append(
                ReviewItem(
                    review_id=f"rev-{len(items) + 1:04d}",
                    task_id=task_id,
                    action_id=action.action_id,
                    position_id=action.position_id,
                    issue=_issue_for_action(action),
                    suggested_action=asdict(action),
                    text_preview=previews.get(action.position_id),
                    user_location_label=action.user_location_label,
                    risk_level=action.risk_level,
                    reason=action.reason,
                )
            )
        return ReviewQueue(
            schema_version=1,
            task_id=task_id,
            items=items,
            summary={
                "total": len(items),
                "accepted": 0,
                "changed": 0,
                "skipped": 0,
                "blocked": 0,
                "pending": len(items),
            },
        )

    def apply_decisions(
        self,
        *,
        plan: FormatPlan,
        queue: ReviewQueue,
        decisions: list[ReviewDecision],
        output_path: str | Path | None = None,
    ) -> FormatPlan:
        decisions = self.expand_similar_decisions(plan=plan, queue=queue, decisions=decisions)
        queue_by_id = {item.review_id: item for item in queue.items}
        action_by_id = {action.action_id: action for action in plan.actions}
        decisions_by_review_id: dict[str, ReviewDecision] = {}
        for decision in decisions:
            if decision.decision not in VALID_DECISIONS:
                raise ValueError(f"Unsupported review decision: {decision.decision}")
            if decision.review_id not in queue_by_id:
                raise KeyError(f"Review item not found: {decision.review_id}")
            decisions_by_review_id[decision.review_id] = decision

        approved_actions: list[FormatPlanAction] = []
        review_counts = {
            "accepted": 0,
            "changed": 0,
            "skipped": 0,
            "blocked": 0,
            "pending": 0,
            "applied_similar": 0,
        }
        skipped_action_ids: set[str] = set()
        blocked_action_ids: set[str] = set()
        overrides: dict[str, FormatPlanAction] = {}

        for item in queue.items:
            decision = decisions_by_review_id.get(item.review_id)
            action = action_by_id[item.action_id]
            if decision is None:
                review_counts["pending"] += 1
                skipped_action_ids.add(action.action_id)
                continue
            if decision.decision == DECISION_ACCEPT:
                review_counts["accepted"] += 1
                if decision.apply_to_similar:
                    review_counts["applied_similar"] += 1
                overrides[action.action_id] = _approved_action_from_decision(action, decision)
            elif decision.decision == DECISION_CHANGE:
                review_counts["changed"] += 1
                if decision.apply_to_similar:
                    review_counts["applied_similar"] += 1
                overrides[action.action_id] = _action_from_change_decision(action, decision)
            elif decision.decision == DECISION_SKIP:
                review_counts["skipped"] += 1
                skipped_action_ids.add(action.action_id)
            elif decision.decision == DECISION_BLOCK:
                review_counts["blocked"] += 1
                blocked_action_ids.add(action.action_id)

        for action in plan.actions:
            if action.action_id in skipped_action_ids or action.action_id in blocked_action_ids:
                continue
            if action.action_id in overrides:
                approved_actions.append(overrides[action.action_id])
            elif action.review_status == "approved":
                approved_actions.append(action)
            elif action.review_status in {"manual_review", "blocking"}:
                # Undecided manual/blocking actions must not pass through.
                continue
            else:
                approved_actions.append(action)

        approved = FormatPlan(
            schema_version=plan.schema_version,
            prompt_version=plan.prompt_version,
            task_id=plan.task_id,
            thread_id=plan.thread_id,
            source="human_review",
            actions=approved_actions,
            warnings=list(plan.warnings),
            metadata={**plan.metadata, "reviewed_at": utc_now_iso()},
            summary={
                **plan.summary,
                "action_count": len(approved_actions),
                "approved_count": len(approved_actions),
                "manual_review_count": 0,
                "blocking_count": 0,
                "review_summary": review_counts,
            },
        )
        validate_format_plan_dict(approved.to_dict(), root=True)
        if output_path:
            approved.write_json(output_path)
        return approved

    def expand_similar_decisions(
        self,
        *,
        plan: FormatPlan,
        queue: ReviewQueue,
        decisions: list[ReviewDecision],
    ) -> list[ReviewDecision]:
        """Expand batched review decisions to queue items with the same safe action signature."""

        queue_by_id = {item.review_id: item for item in queue.items}
        action_by_id = {action.action_id: action for action in plan.actions}
        decisions_by_review_id: dict[str, ReviewDecision] = {}
        for decision in decisions:
            decision = _normalize_decision(decision)
            if decision.decision not in VALID_DECISIONS:
                raise ValueError(f"Unsupported review decision: {decision.decision}")
            if decision.review_id not in queue_by_id:
                raise KeyError(f"Review item not found: {decision.review_id}")
            decisions_by_review_id[decision.review_id] = decision

        for decision in list(decisions_by_review_id.values()):
            if not decision.apply_to_similar:
                continue
            source_item = queue_by_id[decision.review_id]
            source_action = action_by_id[source_item.action_id]
            signature = _similar_action_signature(source_action)
            for item in queue.items:
                if item.review_id in decisions_by_review_id:
                    continue
                action = action_by_id[item.action_id]
                if _similar_action_signature(action) != signature:
                    continue
                decisions_by_review_id[item.review_id] = ReviewDecision(
                    review_id=item.review_id,
                    decision=decision.decision,
                    final_action=dict(decision.final_action) if isinstance(decision.final_action, dict) else None,
                    apply_to_similar=True,
                )
        return [decisions_by_review_id[item.review_id] for item in queue.items if item.review_id in decisions_by_review_id]


def _issue_for_action(action: FormatPlanAction) -> str:
    if action.review_status == "blocking":
        return "该格式动作存在阻断风险，需要人工处理"
    if action.operation == "choose_style":
        return "模板缺少明确样式，需要选择处理方式"
    if action.operation == "confirm_role":
        return "该位置结构识别不确定，需要确认"
    if action.operation == "confirm_object":
        return "该对象级位置需要确认；当前版本不会自动改写该对象"
    return "该格式动作需要人工确认"


def _replace_action(action: FormatPlanAction, **changes: Any) -> FormatPlanAction:
    data = asdict(action)
    data.update(changes)
    return FormatPlanAction(**data)


def _action_from_override(action: FormatPlanAction, override: Mapping[str, Any]) -> FormatPlanAction:
    data = asdict(action)
    allowed = {"operation", "field", "before", "after", "risk_level", "reason", "user_location_label"}
    for key in allowed:
        if key in override:
            data[key] = override[key]
    data["review_status"] = "approved"
    data["source"] = "human_review"
    return FormatPlanAction(**data)


def _approved_action_from_decision(action: FormatPlanAction, decision: ReviewDecision) -> FormatPlanAction:
    reason = action.reason
    if decision.apply_to_similar:
        reason = f"{reason}；用户选择应用到类似项"
    return _replace_action(
        action,
        review_status="approved",
        source="human_review" if decision.apply_to_similar else action.source,
        reason=reason,
    )


def _action_from_change_decision(action: FormatPlanAction, decision: ReviewDecision) -> FormatPlanAction:
    if not decision.final_action:
        raise ValueError(f"Review decision {decision.review_id} requires final_action")
    changed = _action_from_override(action, decision.final_action)
    if not decision.apply_to_similar:
        return changed
    return _replace_action(
        changed,
        reason=f"{changed.reason}；用户选择应用到类似项",
        source="human_review",
    )


def _normalize_decision(decision: ReviewDecision) -> ReviewDecision:
    if decision.decision == DECISION_APPLY_SIMILAR:
        return ReviewDecision(
            review_id=decision.review_id,
            decision=DECISION_ACCEPT,
            final_action=decision.final_action,
            apply_to_similar=True,
        )
    return decision


def _similar_action_signature(action: FormatPlanAction) -> str:
    payload = {
        "operation": action.operation,
        "field": action.field,
        "after": action.after,
        "reason": action.reason,
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def decisions_from_mapping(values: Mapping[str, str]) -> list[ReviewDecision]:
    return [ReviewDecision(review_id=review_id, decision=decision) for review_id, decision in values.items()]


def queue_to_user_cards(queue: ReviewQueue) -> list[dict[str, Any]]:
    """Return GUI-safe cards without raw JSON, OOXML paths, prompts, or secrets."""

    cards: list[dict[str, Any]] = []
    for index, item in enumerate(queue.items, start=1):
        suggested = item.suggested_action
        operation = suggested.get("operation") if isinstance(suggested, Mapping) else None
        cards.append(
            {
                "review_id": item.review_id,
                "index": index,
                "total": len(queue.items),
                "position": item.user_location_label or item.position_id,
                "text_preview": item.text_preview,
                "suggested_action": _friendly_action_label(suggested),
                "reason": item.reason,
                "risk_level": item.risk_level,
                "choices": _choices_for_operation(operation),
            }
        )
    return cards


def _choices_for_operation(operation: Any) -> list[str]:
    if operation == "visual_review":
        return [DECISION_ACCEPT, DECISION_SKIP]
    if operation == "confirm_rebuild_migration":
        return [DECISION_ACCEPT, DECISION_SKIP]
    if operation == "confirm_object":
        return [DECISION_ACCEPT, DECISION_SKIP]
    if operation == "confirm_role":
        return [DECISION_ACCEPT, DECISION_APPLY_SIMILAR, DECISION_SKIP]
    if operation == "apply_style":
        return [DECISION_ACCEPT, DECISION_APPLY_SIMILAR, DECISION_CHANGE, DECISION_SKIP]
    return [DECISION_ACCEPT, DECISION_CHANGE, DECISION_SKIP]


def _friendly_action_label(action: Mapping[str, Any]) -> str:
    operation = action.get("operation")
    after = action.get("after") if isinstance(action.get("after"), Mapping) else {}
    style_id = after.get("style_id") if isinstance(after, Mapping) else None
    if operation == "apply_style" and style_id:
        return f"套用样式 {style_id}"
    if operation == "choose_style":
        return "选择合适格式"
    if operation == "confirm_role":
        return "确认该位置的结构角色"
    if operation == "confirm_object":
        return "确认对象级位置（不自动改写）"
    if operation == "visual_review":
        suggestion = action.get("suggestion")
        return f"人工确认视觉问题：{suggestion}" if suggestion else "人工确认视觉审核问题"
    if operation == "confirm_rebuild_migration":
        return "确认该内容迁移到模板结构"
    return "确认建议处理"


def read_format_plan(path: str | Path) -> FormatPlan:
    return FormatPlan.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
