"""Structured format planning foundation.

The planner creates schema-versioned `format_plan.json` artifacts. It never
modifies DOCX content directly; later phases convert approved actions into
patch records and deterministic OOXML edits.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

from tools.core.position_indexer import DocumentPositionIndex, PositionRecord
from tools.core.template_profile import TemplateProfile
from tools.core.thesis_analyzer import ThesisStructure

PROMPT_VERSION = "format-planner-v1"
VALID_REVIEW_STATUSES = {"approved", "manual_review", "blocking"}
VALID_RISK_LEVELS = {"low", "medium", "high"}
OBJECT_LEVEL_ROLES = {"figure", "table", "equation", "header_footer"}
VALID_OPERATIONS = {"apply_style", "choose_style", "confirm_role", "confirm_object"}


class FormatPlanValidationError(ValueError):
    pass


@dataclass(frozen=True)
class FormatPlanAction:
    action_id: str
    position_id: str
    operation: str
    field: str | None
    before: dict[str, Any]
    after: dict[str, Any]
    source: str
    review_status: str
    risk_level: str
    reason: str
    user_location_label: str | None = None


@dataclass(frozen=True)
class FormatPlan:
    schema_version: int
    prompt_version: str
    task_id: str
    thread_id: str
    source: str
    actions: list[FormatPlanAction] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["actions"] = [asdict(action) for action in self.actions]
        return data

    def write_json(self, path: str | Path) -> Path:
        validate_format_plan_dict(self.to_dict(), root=True)
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FormatPlan":
        validate_format_plan_dict(data, root=True)
        actions = [FormatPlanAction(**dict(item)) for item in data["actions"]]
        return cls(
            schema_version=int(data["schema_version"]),
            prompt_version=str(data["prompt_version"]),
            task_id=str(data["task_id"]),
            thread_id=str(data["thread_id"]),
            source=str(data["source"]),
            actions=actions,
            summary=dict(data.get("summary") or {}),
            warnings=list(data.get("warnings") or []),
            metadata=dict(data.get("metadata") or {}),
        )


class FormatPlanner:
    """Deterministic baseline planner used by the Agent fallback path."""

    def create_plan(
        self,
        *,
        task_id: str,
        profile: TemplateProfile,
        structure: ThesisStructure,
        position_index: DocumentPositionIndex,
        thread_id: str | None = None,
        source: str = "rule_fallback",
    ) -> FormatPlan:
        actions: list[FormatPlanAction] = []
        warnings: list[str] = []
        seen_missing_roles: set[str] = set()

        for position in position_index.positions:
            if _is_object_level_position(position):
                actions.append(
                    _object_action(
                        sequence=len(actions) + 1,
                        position=position,
                        source=source,
                    )
                )
                continue
            target_style = _target_style_for_position(position, profile.role_candidates)
            current_style = position.style_id
            if target_style is None:
                if position.detected_role not in seen_missing_roles:
                    warnings.append(f"模板缺少 {position.detected_role} 对应样式候选")
                    seen_missing_roles.add(position.detected_role)
                actions.append(
                    _action(
                        sequence=len(actions) + 1,
                        position=position,
                        operation="choose_style",
                        before={"style_id": current_style},
                        after={},
                        source=source,
                        review_status="manual_review",
                        reason=f"模板未提供 {position.detected_role} 的明确样式，需要人工选择",
                    )
                )
                continue

            if current_style == target_style and position.risk_level == "low":
                continue

            if current_style == target_style and position.risk_level != "low":
                actions.append(
                    _action(
                        sequence=len(actions) + 1,
                        position=position,
                        operation="confirm_role",
                        before={"style_id": current_style, "detected_role": position.detected_role},
                        after={"style_id": target_style, "detected_role": position.detected_role},
                        source=source,
                        review_status="manual_review",
                        reason="当前位置样式已匹配，但识别风险不是 low，需要人工确认角色",
                    )
                )
                continue

            review_status = "approved" if position.risk_level == "low" else "manual_review"
            actions.append(
                _action(
                    sequence=len(actions) + 1,
                    position=position,
                    operation="apply_style",
                    before={"style_id": current_style},
                    after={"style_id": target_style},
                    source=source,
                    review_status=review_status,
                    reason=f"将 {position.detected_role} 套用模板样式 {target_style}",
                )
            )

        summary = _summary(actions, len(position_index.positions), structure.summary.get("role_counts", {}))
        plan = FormatPlan(
            schema_version=1,
            prompt_version=PROMPT_VERSION,
            task_id=task_id,
            thread_id=thread_id or task_id,
            source=source,
            actions=actions,
            summary=summary,
            warnings=warnings,
            metadata={
                "profile_schema_version": profile.schema_version,
                "structure_schema_version": structure.schema_version,
                "position_index_schema_version": position_index.schema_version,
            },
        )
        validate_format_plan_dict(plan.to_dict(), root=True)
        return plan


def validate_format_plan_dict(data: Mapping[str, Any], *, root: bool = False) -> None:
    required = ["schema_version", "prompt_version", "task_id", "thread_id", "source", "actions"]
    for key in required:
        if key not in data:
            raise FormatPlanValidationError(f"format plan missing required key: {key}")
    if data["schema_version"] != 1:
        raise FormatPlanValidationError("unsupported format plan schema_version")
    if not isinstance(data["actions"], list):
        raise FormatPlanValidationError("format plan actions must be a list")
    _reject_forbidden_payload(data, allow_prompt_version=root)

    action_ids: set[str] = set()
    for index, raw_action in enumerate(data["actions"]):
        if not isinstance(raw_action, Mapping):
            raise FormatPlanValidationError(f"action {index} must be an object")
        for key in ["action_id", "position_id", "operation", "before", "after", "source", "review_status", "risk_level", "reason"]:
            if key not in raw_action:
                raise FormatPlanValidationError(f"action {index} missing required key: {key}")
        action_id = raw_action["action_id"]
        position_id = raw_action["position_id"]
        if not isinstance(action_id, str) or not action_id:
            raise FormatPlanValidationError(f"action {index} has invalid action_id")
        if action_id in action_ids:
            raise FormatPlanValidationError(f"duplicate action_id: {action_id}")
        action_ids.add(action_id)
        if not isinstance(position_id, str) or not position_id.startswith("pos:"):
            raise FormatPlanValidationError(f"action {index} must bind a valid position_id")
        if raw_action["operation"] not in VALID_OPERATIONS:
            raise FormatPlanValidationError(f"action {index} has invalid operation")
        if raw_action["review_status"] not in VALID_REVIEW_STATUSES:
            raise FormatPlanValidationError(f"action {index} has invalid review_status")
        if raw_action["risk_level"] not in VALID_RISK_LEVELS:
            raise FormatPlanValidationError(f"action {index} has invalid risk_level")
        if not isinstance(raw_action["before"], Mapping) or not isinstance(raw_action["after"], Mapping):
            raise FormatPlanValidationError(f"action {index} before/after must be objects")
        if raw_action["review_status"] != "approved" and raw_action["operation"] == "apply_style":
            # Non-approved apply actions are allowed, but they must be stopped by the next Human Review phase.
            pass


def _target_style_for_position(position: PositionRecord, candidates: Mapping[str, str | None]) -> str | None:
    role = position.detected_role
    if role in OBJECT_LEVEL_ROLES:
        return None
    if role.startswith("heading_"):
        return candidates.get(role)
    if role in {"abstract_heading", "toc_heading", "reference_heading"}:
        return candidates.get("heading_1") or candidates.get("reference")
    if role == "reference_item":
        return candidates.get("reference") or candidates.get("body")
    if role == "figure_caption":
        return candidates.get("figure_caption") or candidates.get("body")
    if role == "table_caption":
        return candidates.get("table_caption") or candidates.get("body")
    return candidates.get("body")


def _action(
    *,
    sequence: int,
    position: PositionRecord,
    operation: str,
    before: dict[str, Any],
    after: dict[str, Any],
    source: str,
    review_status: str,
    reason: str,
    field: str | None = "style",
) -> FormatPlanAction:
    return FormatPlanAction(
        action_id=f"act-{sequence:04d}",
        position_id=position.position_id,
        operation=operation,
        field=field,
        before=before,
        after=after,
        source=source,
        review_status=review_status,
        risk_level=position.risk_level,
        reason=reason,
        user_location_label=position.user_location_label,
    )


def _object_action(*, sequence: int, position: PositionRecord, source: str) -> FormatPlanAction:
    object_type = position.object_type if position.object_type in OBJECT_LEVEL_ROLES else position.detected_role
    return _action(
        sequence=sequence,
        position=position,
        operation="confirm_object",
        field="object_safety",
        before={
            "object_type": object_type,
            "detected_role": position.detected_role,
            "style_id": position.style_id,
            "modifiable_fields": list(position.modifiable_fields),
            "metadata": _safe_metadata(position.metadata),
        },
        after={
            "object_type": object_type,
            "detected_role": position.detected_role,
            "automatic_ooxml_mutation": False,
            "required_decision": "manual_object_safety_confirmation",
        },
        source=source,
        review_status="manual_review",
        reason=f"{_object_label(object_type)}对象需要人工确认；当前版本仅记录位置与风险，不自动改写对象级 OOXML",
    )


def _is_object_level_position(position: PositionRecord) -> bool:
    return position.object_type in OBJECT_LEVEL_ROLES or position.detected_role in OBJECT_LEVEL_ROLES


def _safe_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    if not metadata:
        return {}
    allowed = {"anchor_paragraph_index", "caption_paragraph_index", "reason"}
    return {key: metadata[key] for key in allowed if key in metadata}


def _object_label(object_type: str) -> str:
    return {
        "figure": "图",
        "table": "表格",
        "equation": "公式",
        "header_footer": "页眉页脚",
    }.get(object_type, object_type)


def _summary(actions: list[FormatPlanAction], positions_seen: int, role_counts: Any) -> dict[str, Any]:
    review_counts: dict[str, int] = {"approved": 0, "manual_review": 0, "blocking": 0}
    operation_counts: dict[str, int] = {}
    for action in actions:
        review_counts[action.review_status] = review_counts.get(action.review_status, 0) + 1
        operation_counts[action.operation] = operation_counts.get(action.operation, 0) + 1
    return {
        "positions_seen": positions_seen,
        "action_count": len(actions),
        "approved_count": review_counts.get("approved", 0),
        "manual_review_count": review_counts.get("manual_review", 0),
        "blocking_count": review_counts.get("blocking", 0),
        "operation_counts": operation_counts,
        "role_counts": role_counts if isinstance(role_counts, dict) else {},
    }


def _reject_forbidden_payload(value: Any, path: str = "$", *, allow_prompt_version: bool = False) -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            key_text = str(key).lower()
            if key_text in {"api_key", "apikey", "secret", "password"}:
                raise FormatPlanValidationError(f"forbidden secret-like key in format plan: {path}.{key}")
            if key_text in {"prompt", "raw_prompt", "full_prompt"}:
                raise FormatPlanValidationError(f"forbidden raw prompt key in format plan: {path}.{key}")
            if key_text == "prompt_version" and not allow_prompt_version:
                raise FormatPlanValidationError(f"forbidden raw prompt key in format plan: {path}.{key}")
            _reject_forbidden_payload(nested, f"{path}.{key}", allow_prompt_version=False)
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _reject_forbidden_payload(nested, f"{path}[{index}]", allow_prompt_version=False)
    elif isinstance(value, str) and ("<w:" in value or "</w:" in value):
        raise FormatPlanValidationError(f"forbidden OOXML fragment in format plan: {path}")
