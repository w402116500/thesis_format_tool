"""Structured patch builder.

Converts approved format-plan actions into executable patch records. The builder
is deterministic and refuses unapproved, unbound, or unsupported actions.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

from tools.core.format_planner import FormatPlan, FormatPlanAction
from tools.core.position_indexer import DocumentPositionIndex, PositionRecord

SUPPORTED_PATCH_OPERATIONS = {"apply_style", "confirm_role", "confirm_object"}


class PatchBuildError(ValueError):
    pass


@dataclass(frozen=True)
class StructuredPatch:
    action_id: str
    position_id: str
    operation: str
    field: str | None
    before: dict[str, Any]
    after: dict[str, Any]
    source: str
    review_status: str
    apply_status: str
    risk_level: str
    reason: str
    user_location_label: str | None = None
    error_message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PatchSet:
    schema_version: int
    task_id: str
    patches: list[StructuredPatch] = field(default_factory=list)
    records: list[StructuredPatch] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["patches"] = [patch.to_dict() for patch in self.patches]
        data["records"] = [record.to_dict() for record in self.records or self.patches]
        return data

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PatchSet":
        if data.get("schema_version") != 1:
            raise ValueError("unsupported patch set schema_version")
        patches = [StructuredPatch(**dict(item)) for item in data.get("patches", [])]
        records = [StructuredPatch(**dict(item)) for item in data.get("records", [])]
        return cls(
            schema_version=int(data["schema_version"]),
            task_id=str(data["task_id"]),
            patches=patches,
            records=records or list(patches),
            summary=dict(data.get("summary") or {}),
            warnings=list(data.get("warnings") or []),
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "PatchSet":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class PatchBuilder:
    def build(self, *, plan: FormatPlan, position_index: DocumentPositionIndex, out_json: str | Path | None = None) -> PatchSet:
        position_map = {position.position_id: position for position in position_index.positions}
        patches: list[StructuredPatch] = []
        executable_patches: list[StructuredPatch] = []
        warnings: list[str] = []
        skipped_count = 0
        blocking_count = 0
        for action in plan.actions:
            patch = self._patch_for_action(action, position_map)
            if patch.apply_status == "skipped":
                skipped_count += 1
            elif patch.apply_status == "blocked":
                blocking_count += 1
                warnings.append(patch.error_message or f"Blocked action {action.action_id}")
            elif patch.apply_status in {"pending", "planned"} and patch.operation == "apply_style" and patch.field == "style":
                executable_patches.append(patch)
            patches.append(patch)
        patch_set = PatchSet(
            schema_version=1,
            task_id=plan.task_id,
            patches=executable_patches,
            records=patches,
            summary={
                "plan_action_count": len(plan.actions),
                "patch_count": len(executable_patches),
                "record_count": len(patches),
                "executable_patch_count": len(executable_patches),
                "skipped_count": skipped_count,
                "blocking_count": blocking_count,
                "operation_counts": _operation_counts(executable_patches),
                "record_operation_counts": _operation_counts(patches),
                "executable_operation_counts": _operation_counts(executable_patches),
            },
            warnings=warnings,
        )
        if out_json:
            patch_set.write_json(out_json)
        return patch_set

    def _patch_for_action(self, action: FormatPlanAction, position_map: Mapping[str, PositionRecord]) -> StructuredPatch:
        if not action.position_id.startswith("pos:"):
            raise PatchBuildError(f"Action {action.action_id} has invalid position_id")
        position = position_map.get(action.position_id)
        if position is None:
            return _patch_from_action(
                action,
                apply_status="blocked",
                error_message=f"position_id not found: {action.position_id}",
            )
        if action.review_status != "approved":
            return _patch_from_action(
                action,
                apply_status="blocked",
                error_message=f"action is not approved: {action.review_status}",
            )
        if action.operation not in SUPPORTED_PATCH_OPERATIONS:
            return _patch_from_action(
                action,
                apply_status="skipped",
                error_message=f"unsupported patch operation: {action.operation}",
            )
        if action.operation == "confirm_role":
            return _patch_from_action(
                action,
                apply_status="skipped",
                error_message="confirm_role records a decision but does not modify DOCX",
            )
        if action.operation == "confirm_object":
            return _patch_from_action(
                action,
                apply_status="skipped",
                error_message="confirm_object records object-level safety review but does not modify DOCX",
            )
        if action.operation == "apply_style":
            _validate_style_patch(action, position)
        return _patch_from_action(action, apply_status="pending")


def _patch_from_action(action: FormatPlanAction, *, apply_status: str, error_message: str | None = None) -> StructuredPatch:
    return StructuredPatch(
        action_id=action.action_id,
        position_id=action.position_id,
        operation=action.operation,
        field=action.field,
        before=dict(action.before),
        after=dict(action.after),
        source=action.source,
        review_status=action.review_status,
        apply_status=apply_status,
        risk_level=action.risk_level,
        reason=action.reason,
        user_location_label=action.user_location_label,
        error_message=error_message,
    )


def _validate_style_patch(action: FormatPlanAction, position: PositionRecord) -> None:
    if action.field != "style":
        raise PatchBuildError(f"Action {action.action_id} field must be style for apply_style")
    if "style_id" not in action.after or not action.after.get("style_id"):
        raise PatchBuildError(f"Action {action.action_id} missing after.style_id")
    before_style = action.before.get("style_id")
    if before_style != position.style_id:
        raise PatchBuildError(
            f"Action {action.action_id} before.style_id mismatch: plan={before_style!r}, position={position.style_id!r}"
        )


def _operation_counts(patches: list[StructuredPatch]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for patch in patches:
        counts[patch.operation] = counts.get(patch.operation, 0) + 1
    return counts
