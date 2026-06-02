"""Position-specific edit planning and deterministic execution contracts.

Phase 96 keeps the same boundary as the main workflow: Agent/rules may produce
structured plans, but DOCX mutation is performed only by deterministic code.
The MVP supports safe paragraph-style edits bound to an existing position_id.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from tools.core.format_applier import ApplyResult, FormatApplier
from tools.core.patch_builder import PatchSet, StructuredPatch
from tools.core.position_indexer import DocumentPositionIndex, PositionRecord

POSITION_EDIT_PLAN_SCHEMA_VERSION = "position_edit_plan.v1"
POSITION_EDIT_RUN_SCHEMA_VERSION = "position_edit_run.v1"

_STYLE_OPERATION_TYPES = {"set_paragraph_style", "set_style", "apply_style"}
_SUPPORTED_OBJECT_TYPES = {"paragraph", "heading", "reference_item", "figure_caption", "table_caption"}


@dataclass(frozen=True)
class PositionEditOperation:
    operation_id: str
    operation: str
    target_position_id: str
    parameters: dict[str, Any]
    risk_level: str = "medium"
    requires_review: bool = True
    expected_effect: str | None = None

    def validated(self) -> "PositionEditOperation":
        if self.operation not in _STYLE_OPERATION_TYPES:
            raise ValueError(f"unsupported position edit operation: {self.operation}")
        if not self.target_position_id:
            raise ValueError("target_position_id is required")
        if self.risk_level not in {"low", "medium", "high", "blocking"}:
            raise ValueError("risk_level must be low/medium/high/blocking")
        style_id = self.parameters.get("style_id")
        if not isinstance(style_id, str) or not style_id.strip():
            raise ValueError("style edit operation requires parameters.style_id")
        return self


@dataclass(frozen=True)
class PositionEditPlan:
    schema_version: str
    edit_request_id: str
    task_id: str
    position_id: str
    intent_summary: str
    operations: list[PositionEditOperation] = field(default_factory=list)
    safety_checks: list[str] = field(default_factory=list)
    expected_effect: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)

    def validated(self) -> "PositionEditPlan":
        if self.schema_version != POSITION_EDIT_PLAN_SCHEMA_VERSION:
            raise ValueError("unsupported position_edit_plan schema_version")
        if not self.edit_request_id or not self.task_id or not self.position_id:
            raise ValueError("edit_request_id, task_id and position_id are required")
        if not self.operations:
            raise ValueError("position_edit_plan requires at least one operation")
        for operation in self.operations:
            operation.validated()
            if operation.target_position_id != self.position_id:
                raise ValueError("all Phase 96 MVP operations must target the request position_id")
        return self

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["operations"] = [asdict(operation) for operation in self.operations]
        return data

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PositionEditPlan":
        operations = [PositionEditOperation(**dict(item)).validated() for item in data.get("operations", [])]
        return cls(
            schema_version=str(data.get("schema_version")),
            edit_request_id=str(data.get("edit_request_id")),
            task_id=str(data.get("task_id")),
            position_id=str(data.get("position_id")),
            intent_summary=str(data.get("intent_summary") or ""),
            operations=operations,
            safety_checks=list(data.get("safety_checks") or []),
            expected_effect=data.get("expected_effect"),
            summary=dict(data.get("summary") or {}),
        ).validated()

    @classmethod
    def read_json(cls, path: str | Path) -> "PositionEditPlan":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass(frozen=True)
class PositionEditRun:
    schema_version: str
    edit_run_id: str
    edit_plan_id: str
    edit_request_id: str
    task_id: str
    position_id: str
    status: str
    input_docx_path: str
    output_docx_path: str
    apply_result_json_path: str | None = None
    pdf_gate_result_json_path: str | None = None
    visual_review_json_path: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output


class PositionEditPlanner:
    """Rule-first MVP planner for a single position_id."""

    def create_plan(
        self,
        *,
        task_id: str,
        edit_request_id: str,
        position: PositionRecord,
        user_intent: str,
        target_style_id: str | None = None,
    ) -> PositionEditPlan:
        if position.object_type not in _SUPPORTED_OBJECT_TYPES:
            raise ValueError(f"position type is not safely editable in Phase 96 MVP: {position.object_type}")
        style_id = target_style_id or _style_from_intent(user_intent, position)
        if not style_id:
            raise ValueError("无法从修改意图推断安全样式，请指定 target_style_id")
        risk_level = "low" if position.style_id == style_id else ("medium" if position.risk_level in {"low", "medium"} else "high")
        operation = PositionEditOperation(
            operation_id=f"{edit_request_id}:op-001",
            operation="set_paragraph_style",
            target_position_id=position.position_id,
            parameters={"style_id": style_id},
            risk_level=risk_level,
            requires_review=True,
            expected_effect=f"将 {position.user_location_label} 的段落样式设置为 {style_id}",
        ).validated()
        return PositionEditPlan(
            schema_version=POSITION_EDIT_PLAN_SCHEMA_VERSION,
            edit_request_id=edit_request_id,
            task_id=task_id,
            position_id=position.position_id,
            intent_summary=_safe_intent_summary(user_intent),
            operations=[operation],
            safety_checks=[
                "position_id exists in current task position index",
                "operation is limited to paragraph style mutation",
                "DOCX write is performed by deterministic FormatApplier",
                "raw OOXML and full thesis text are not persisted in the edit plan",
            ],
            expected_effect=operation.expected_effect,
            summary={
                "operation_count": 1,
                "requires_review": True,
                "target_style_id": style_id,
                "source_style_id": position.style_id,
                "position_object_type": position.object_type,
            },
        ).validated()


class PositionEditExecutor:
    """Execute an approved PositionEditPlan using existing deterministic patching."""

    def build_patch_set(self, *, plan: PositionEditPlan, position_index: DocumentPositionIndex) -> PatchSet:
        plan.validated()
        position = _find_position(position_index, plan.position_id)
        patches: list[StructuredPatch] = []
        for operation in plan.operations:
            style_id = str(operation.parameters["style_id"])
            patches.append(
                StructuredPatch(
                    action_id=operation.operation_id,
                    position_id=operation.target_position_id,
                    operation="apply_style",
                    field="style",
                    before={"style_id": position.style_id},
                    after={"style_id": style_id},
                    source="position_edit",
                    review_status="approved",
                    apply_status="pending",
                    risk_level=operation.risk_level,
                    reason=plan.intent_summary,
                    user_location_label=position.user_location_label,
                )
            )
        return PatchSet(
            schema_version=1,
            task_id=plan.task_id,
            patches=patches,
            records=patches,
            summary={
                "position_edit": True,
                "edit_request_id": plan.edit_request_id,
                "patch_count": len(patches),
                "operation_counts": {"apply_style": len(patches)},
            },
            warnings=[],
        )

    def execute(
        self,
        *,
        plan: PositionEditPlan,
        input_docx: str | Path,
        output_docx: str | Path,
        position_index: DocumentPositionIndex,
        result_json: str | Path | None = None,
    ) -> ApplyResult:
        patch_set = self.build_patch_set(plan=plan, position_index=position_index)
        return FormatApplier().apply(
            input_docx=input_docx,
            output_docx=output_docx,
            patch_set=patch_set,
            position_index=position_index,
            result_json=result_json,
            validate_output=False,
        )


def _find_position(position_index: DocumentPositionIndex, position_id: str) -> PositionRecord:
    for position in position_index.positions:
        if position.position_id == position_id:
            return position
    raise ValueError(f"position_id not found: {position_id}")


def _safe_intent_summary(user_intent: str, limit: int = 120) -> str:
    text = " ".join(str(user_intent or "").split())
    if not text:
        return "按位置执行局部格式修改"
    return text[:limit]


def _style_from_intent(user_intent: str, position: PositionRecord) -> str | None:
    text = str(user_intent or "").lower()
    if "heading1" in text or "heading 1" in text or "一级" in text or "章标题" in text:
        return "Heading1"
    if "heading2" in text or "heading 2" in text or "二级" in text or "节标题" in text:
        return "Heading2"
    if "normal" in text or "正文" in text:
        return "Normal"
    if position.detected_role.startswith("heading_"):
        return "Heading1" if position.detected_role == "heading_1" else "Heading2"
    if position.object_type in {"paragraph", "reference_item", "figure_caption", "table_caption"}:
        return "Normal"
    return None
