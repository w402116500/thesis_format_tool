"""Schema-versioned models for Template-First Rebuild.

Phase 84 defines the stable artifact contracts used by later extraction,
template-slot recognition, migration planning, deterministic rebuild, and visual
QA phases. These models intentionally store summaries and hashes rather than raw
OOXML or full thesis text so they are safe to persist in SQLite and diagnostics.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Iterable

CONTENT_BLOCKS_SCHEMA_VERSION = "content_blocks.v1"
TEMPLATE_SLOTS_SCHEMA_VERSION = "template_slots.v1"
MIGRATION_PLAN_SCHEMA_VERSION = "migration_plan.v1"
REBUILD_RESULT_SCHEMA_VERSION = "rebuild_result.v1"
PDF_VISUAL_REVIEW_SCHEMA_VERSION = "pdf_visual_review.v1"

_ALLOWED_CONTENT_BLOCK_TYPES = {
    "cover_field",
    "abstract_heading",
    "abstract",
    "keyword",
    "toc",
    "heading",
    "paragraph",
    "list",
    "table",
    "figure",
    "figure_caption",
    "table_caption",
    "equation",
    "footnote",
    "reference_heading",
    "reference_item",
    "appendix",
    "unknown",
}

_P1_OBJECT_BLOCK_TYPES = {"table", "figure"}

_ALLOWED_SLOT_TYPES = {
    "cover",
    "abstract",
    "keywords",
    "toc",
    "body",
    "heading",
    "paragraph",
    "table",
    "figure",
    "caption",
    "equation",
    "references",
    "appendix",
    "unknown",
}

_ALLOWED_RISK_LEVELS = {"low", "medium", "high", "blocking"}
_ALLOWED_REVIEW_STATUSES = {"not_required", "required", "approved", "skipped", "blocked"}
_ALLOWED_ACTION_STATUSES = {"planned", "applied", "skipped", "failed"}
_ALLOWED_VISUAL_REVIEW_STATUSES = {"PASS", "WARNING", "BLOCKING", "UNAVAILABLE"}
_ALLOWED_VISUAL_REVIEW_SEVERITIES = {"INFO", "WARNING", "BLOCKING"}


def stable_hash(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def compact_preview(text: str | None, limit: int = 120) -> str:
    compact = " ".join((text or "").split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


def _require_schema(data: dict[str, Any], expected: str) -> None:
    if data.get("schema_version") != expected:
        raise ValueError(f"unsupported schema_version: expected {expected}")


def _validate_choice(value: str, allowed: set[str], field_name: str) -> None:
    if value not in allowed:
        raise ValueError(f"{field_name} must be one of {sorted(allowed)}")


def _validate_unique(values: Iterable[str], field_name: str) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for value in values:
        if value in seen:
            duplicates.add(value)
        seen.add(value)
    if duplicates:
        raise ValueError(f"duplicate {field_name}: {sorted(duplicates)}")


@dataclass(frozen=True)
class JsonArtifactMixin:
    schema_version: ClassVar[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output


@dataclass(frozen=True)
class ContentBlock:
    block_id: str
    block_type: str
    source_position_id: str | None
    order: int
    text_preview: str
    text_hash: str
    role: str
    style_id: str | None = None
    section_index: int | None = None
    paragraph_index: int | None = None
    object_ref: str | None = None
    package_part_refs: list[str] = field(default_factory=list)
    relationship_ids: list[str] = field(default_factory=list)
    risk_level: str = "medium"
    requires_review: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_text(
        cls,
        *,
        block_id: str,
        block_type: str,
        order: int,
        text: str,
        role: str | None = None,
        source_position_id: str | None = None,
        style_id: str | None = None,
        section_index: int | None = None,
        paragraph_index: int | None = None,
        object_ref: str | None = None,
        package_part_refs: list[str] | None = None,
        relationship_ids: list[str] | None = None,
        risk_level: str = "medium",
        requires_review: bool | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "ContentBlock":
        return cls(
            block_id=block_id,
            block_type=block_type,
            source_position_id=source_position_id,
            order=order,
            text_preview=compact_preview(text),
            text_hash=stable_hash(text),
            role=role or block_type,
            style_id=style_id,
            section_index=section_index,
            paragraph_index=paragraph_index,
            object_ref=object_ref,
            package_part_refs=list(package_part_refs or []),
            relationship_ids=list(relationship_ids or []),
            risk_level=risk_level,
            requires_review=(risk_level in {"high", "blocking"}) if requires_review is None else requires_review,
            metadata=dict(metadata or {}),
        ).validated()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ContentBlock":
        return cls(**dict(data)).validated()

    def validated(self) -> "ContentBlock":
        _validate_choice(self.block_type, _ALLOWED_CONTENT_BLOCK_TYPES, "block_type")
        _validate_choice(self.risk_level, _ALLOWED_RISK_LEVELS, "risk_level")
        if self.order < 0:
            raise ValueError("order must be non-negative")
        if not self.block_id:
            raise ValueError("block_id is required")
        if not self.text_hash.startswith("sha256:"):
            raise ValueError("text_hash must be a sha256: value")
        if self.block_type in _P1_OBJECT_BLOCK_TYPES and not self.object_ref:
            raise ValueError("P1 object content blocks require object_ref")
        return self


@dataclass(frozen=True)
class ContentBlockSet(JsonArtifactMixin):
    schema_version: str
    source_document_id: str
    source_path: str
    source_hash: str | None
    blocks: list[ContentBlock] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        source_document_id: str,
        source_path: str | Path,
        source_hash: str | None,
        blocks: list[ContentBlock],
        summary: dict[str, Any] | None = None,
    ) -> "ContentBlockSet":
        role_counts: dict[str, int] = {}
        type_counts: dict[str, int] = {}
        review_count = 0
        for block in blocks:
            role_counts[block.role] = role_counts.get(block.role, 0) + 1
            type_counts[block.block_type] = type_counts.get(block.block_type, 0) + 1
            if block.requires_review:
                review_count += 1
        merged_summary = {
            "block_count": len(blocks),
            "review_required_count": review_count,
            "role_counts": role_counts,
            "type_counts": type_counts,
        }
        merged_summary.update(summary or {})
        return cls(
            schema_version=CONTENT_BLOCKS_SCHEMA_VERSION,
            source_document_id=source_document_id,
            source_path=str(source_path),
            source_hash=source_hash,
            blocks=[block.validated() for block in blocks],
            summary=merged_summary,
        ).validated()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ContentBlockSet":
        _require_schema(data, CONTENT_BLOCKS_SCHEMA_VERSION)
        return cls(
            schema_version=str(data["schema_version"]),
            source_document_id=str(data["source_document_id"]),
            source_path=str(data["source_path"]),
            source_hash=data.get("source_hash"),
            blocks=[ContentBlock.from_dict(item) for item in data.get("blocks", [])],
            summary=dict(data.get("summary") or {}),
        ).validated()

    @classmethod
    def read_json(cls, path: str | Path) -> "ContentBlockSet":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def validated(self) -> "ContentBlockSet":
        _require_schema(self.to_dict(), CONTENT_BLOCKS_SCHEMA_VERSION)
        _validate_unique([block.block_id for block in self.blocks], "block_id")
        return self


@dataclass(frozen=True)
class TemplateSlot:
    slot_id: str
    slot_type: str
    order: int
    label: str
    target_style_id: str | None = None
    section_index: int | None = None
    anchor_position_id: str | None = None
    accepted_block_types: list[str] = field(default_factory=list)
    preserves_template_structure: bool = True
    required: bool = False
    confidence: float = 0.7
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TemplateSlot":
        return cls(**dict(data)).validated()

    def validated(self) -> "TemplateSlot":
        _validate_choice(self.slot_type, _ALLOWED_SLOT_TYPES, "slot_type")
        for block_type in self.accepted_block_types:
            _validate_choice(block_type, _ALLOWED_CONTENT_BLOCK_TYPES, "accepted_block_types")
        if self.order < 0:
            raise ValueError("order must be non-negative")
        if not (0 <= self.confidence <= 1):
            raise ValueError("confidence must be between 0 and 1")
        if not self.slot_id:
            raise ValueError("slot_id is required")
        return self


@dataclass(frozen=True)
class TemplateSlotSet(JsonArtifactMixin):
    schema_version: str
    template_document_id: str
    template_path: str
    template_hash: str | None
    slots: list[TemplateSlot] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        template_document_id: str,
        template_path: str | Path,
        template_hash: str | None,
        slots: list[TemplateSlot],
        summary: dict[str, Any] | None = None,
    ) -> "TemplateSlotSet":
        type_counts: dict[str, int] = {}
        required_count = 0
        for slot in slots:
            type_counts[slot.slot_type] = type_counts.get(slot.slot_type, 0) + 1
            if slot.required:
                required_count += 1
        merged_summary = {
            "slot_count": len(slots),
            "required_count": required_count,
            "type_counts": type_counts,
        }
        merged_summary.update(summary or {})
        return cls(
            schema_version=TEMPLATE_SLOTS_SCHEMA_VERSION,
            template_document_id=template_document_id,
            template_path=str(template_path),
            template_hash=template_hash,
            slots=[slot.validated() for slot in slots],
            summary=merged_summary,
        ).validated()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TemplateSlotSet":
        _require_schema(data, TEMPLATE_SLOTS_SCHEMA_VERSION)
        return cls(
            schema_version=str(data["schema_version"]),
            template_document_id=str(data["template_document_id"]),
            template_path=str(data["template_path"]),
            template_hash=data.get("template_hash"),
            slots=[TemplateSlot.from_dict(item) for item in data.get("slots", [])],
            summary=dict(data.get("summary") or {}),
        ).validated()

    @classmethod
    def read_json(cls, path: str | Path) -> "TemplateSlotSet":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def validated(self) -> "TemplateSlotSet":
        _require_schema(self.to_dict(), TEMPLATE_SLOTS_SCHEMA_VERSION)
        _validate_unique([slot.slot_id for slot in self.slots], "slot_id")
        return self


@dataclass(frozen=True)
class MigrationAction:
    action_id: str
    source_block_id: str
    target_slot_id: str
    operation: str
    order: int
    target_style_id: str | None = None
    confidence: float = 0.7
    risk_level: str = "medium"
    review_status: str = "required"
    reason: str = ""
    preserves_template_structure: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MigrationAction":
        return cls(**dict(data)).validated()

    def validated(self) -> "MigrationAction":
        if not self.action_id:
            raise ValueError("action_id is required")
        if not self.source_block_id:
            raise ValueError("source_block_id is required")
        if not self.target_slot_id:
            raise ValueError("target_slot_id is required")
        if self.operation not in {"insert", "replace", "append", "skip"}:
            raise ValueError("operation must be insert, replace, append, or skip")
        if self.order < 0:
            raise ValueError("order must be non-negative")
        if not (0 <= self.confidence <= 1):
            raise ValueError("confidence must be between 0 and 1")
        _validate_choice(self.risk_level, _ALLOWED_RISK_LEVELS, "risk_level")
        _validate_choice(self.review_status, _ALLOWED_REVIEW_STATUSES, "review_status")
        return self


@dataclass(frozen=True)
class MigrationPlan(JsonArtifactMixin):
    schema_version: str
    task_id: str
    source_document_id: str
    template_document_id: str
    content_blocks_path: str | None
    template_slots_path: str | None
    actions: list[MigrationAction] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        task_id: str,
        source_document_id: str,
        template_document_id: str,
        actions: list[MigrationAction],
        content_blocks_path: str | Path | None = None,
        template_slots_path: str | Path | None = None,
        summary: dict[str, Any] | None = None,
    ) -> "MigrationPlan":
        review_required_count = sum(1 for action in actions if action.review_status == "required")
        risk_counts: dict[str, int] = {}
        for action in actions:
            risk_counts[action.risk_level] = risk_counts.get(action.risk_level, 0) + 1
        merged_summary = {
            "action_count": len(actions),
            "review_required_count": review_required_count,
            "risk_counts": risk_counts,
        }
        merged_summary.update(summary or {})
        return cls(
            schema_version=MIGRATION_PLAN_SCHEMA_VERSION,
            task_id=task_id,
            source_document_id=source_document_id,
            template_document_id=template_document_id,
            content_blocks_path=str(content_blocks_path) if content_blocks_path is not None else None,
            template_slots_path=str(template_slots_path) if template_slots_path is not None else None,
            actions=[action.validated() for action in actions],
            summary=merged_summary,
        ).validated()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MigrationPlan":
        _require_schema(data, MIGRATION_PLAN_SCHEMA_VERSION)
        return cls(
            schema_version=str(data["schema_version"]),
            task_id=str(data["task_id"]),
            source_document_id=str(data["source_document_id"]),
            template_document_id=str(data["template_document_id"]),
            content_blocks_path=data.get("content_blocks_path"),
            template_slots_path=data.get("template_slots_path"),
            actions=[MigrationAction.from_dict(item) for item in data.get("actions", [])],
            summary=dict(data.get("summary") or {}),
        ).validated()

    @classmethod
    def read_json(cls, path: str | Path) -> "MigrationPlan":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def validated(self) -> "MigrationPlan":
        _require_schema(self.to_dict(), MIGRATION_PLAN_SCHEMA_VERSION)
        _validate_unique([action.action_id for action in self.actions], "action_id")
        return self


@dataclass(frozen=True)
class RebuildStepResult:
    action_id: str
    source_block_id: str | None
    target_slot_id: str | None
    status: str
    message: str
    output_position_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RebuildStepResult":
        return cls(**dict(data)).validated()

    def validated(self) -> "RebuildStepResult":
        _validate_choice(self.status, _ALLOWED_ACTION_STATUSES, "status")
        if not self.action_id:
            raise ValueError("action_id is required")
        return self


@dataclass(frozen=True)
class RebuildArtifact:
    artifact_type: str
    path: str
    file_hash: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RebuildArtifact":
        return cls(**dict(data))


@dataclass(frozen=True)
class RebuildResult(JsonArtifactMixin):
    schema_version: str
    task_id: str
    migration_plan_path: str | None
    status: str
    deliverable: bool
    artifacts: list[RebuildArtifact] = field(default_factory=list)
    steps: list[RebuildStepResult] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        task_id: str,
        status: str,
        deliverable: bool,
        migration_plan_path: str | Path | None = None,
        artifacts: list[RebuildArtifact] | None = None,
        steps: list[RebuildStepResult] | None = None,
        summary: dict[str, Any] | None = None,
    ) -> "RebuildResult":
        steps = list(steps or [])
        status_counts: dict[str, int] = {}
        for step in steps:
            status_counts[step.status] = status_counts.get(step.status, 0) + 1
        merged_summary = {
            "step_count": len(steps),
            "status_counts": status_counts,
        }
        merged_summary.update(summary or {})
        return cls(
            schema_version=REBUILD_RESULT_SCHEMA_VERSION,
            task_id=task_id,
            migration_plan_path=str(migration_plan_path) if migration_plan_path is not None else None,
            status=status,
            deliverable=deliverable,
            artifacts=list(artifacts or []),
            steps=[step.validated() for step in steps],
            summary=merged_summary,
        ).validated()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RebuildResult":
        _require_schema(data, REBUILD_RESULT_SCHEMA_VERSION)
        return cls(
            schema_version=str(data["schema_version"]),
            task_id=str(data["task_id"]),
            migration_plan_path=data.get("migration_plan_path"),
            status=str(data["status"]),
            deliverable=bool(data["deliverable"]),
            artifacts=[RebuildArtifact.from_dict(item) for item in data.get("artifacts", [])],
            steps=[RebuildStepResult.from_dict(item) for item in data.get("steps", [])],
            summary=dict(data.get("summary") or {}),
        ).validated()

    @classmethod
    def read_json(cls, path: str | Path) -> "RebuildResult":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def validated(self) -> "RebuildResult":
        _require_schema(self.to_dict(), REBUILD_RESULT_SCHEMA_VERSION)
        if self.status not in {"PASS", "WARNING", "BLOCKING", "FAILED"}:
            raise ValueError("status must be PASS, WARNING, BLOCKING, or FAILED")
        if self.status in {"BLOCKING", "FAILED"} and self.deliverable:
            raise ValueError("blocking or failed rebuild result cannot be deliverable")
        _validate_unique([step.action_id for step in self.steps], "step action_id")
        return self


@dataclass(frozen=True)
class PdfVisualReviewItem:
    visual_issue_id: str
    page: int | None
    severity: str
    issue_type: str
    region: str | None
    description: str
    suggestion: str | None = None
    position_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PdfVisualReviewItem":
        return cls(
            visual_issue_id=str(data.get("visual_issue_id") or ""),
            page=data.get("page"),
            severity=str(data.get("severity") or "WARNING"),
            issue_type=str(data.get("issue_type") or "unknown"),
            region=data.get("region"),
            description=str(data.get("description") or ""),
            suggestion=data.get("suggestion"),
            position_id=data.get("position_id"),
            metadata=dict(data.get("metadata") or {}),
        ).validated()

    def validated(self) -> "PdfVisualReviewItem":
        if not self.visual_issue_id:
            raise ValueError("visual_issue_id is required")
        if self.page is not None and self.page < 1:
            raise ValueError("page must be positive when present")
        _validate_choice(self.severity, _ALLOWED_VISUAL_REVIEW_SEVERITIES, "severity")
        if not self.issue_type:
            raise ValueError("issue_type is required")
        if not self.description:
            raise ValueError("description is required")
        return self


@dataclass(frozen=True)
class PdfVisualReviewResult(JsonArtifactMixin):
    schema_version: str
    task_id: str
    pdf_path: str | None
    provider: str
    model_name: str | None
    summary: dict[str, Any] = field(default_factory=dict)
    items: list[PdfVisualReviewItem] = field(default_factory=list)

    @classmethod
    def create(
        cls,
        *,
        task_id: str,
        status: str,
        pdf_path: str | Path | None = None,
        provider: str = "zatechs_gemini",
        model_name: str | None = None,
        items: list[PdfVisualReviewItem] | None = None,
        summary: dict[str, Any] | None = None,
    ) -> "PdfVisualReviewResult":
        items = [item.validated() for item in list(items or [])]
        severity_counts: dict[str, int] = {}
        issue_type_counts: dict[str, int] = {}
        for item in items:
            severity_counts[item.severity] = severity_counts.get(item.severity, 0) + 1
            issue_type_counts[item.issue_type] = issue_type_counts.get(item.issue_type, 0) + 1
        merged_summary = {
            "status": status,
            "item_count": len(items),
            "severity_counts": severity_counts,
            "issue_type_counts": issue_type_counts,
            "requires_human_review": status in {"WARNING", "BLOCKING", "UNAVAILABLE"},
        }
        merged_summary.update(summary or {})
        merged_summary["status"] = status
        return cls(
            schema_version=PDF_VISUAL_REVIEW_SCHEMA_VERSION,
            task_id=task_id,
            pdf_path=str(pdf_path) if pdf_path is not None else None,
            provider=provider,
            model_name=model_name,
            summary=merged_summary,
            items=items,
        ).validated()

    @classmethod
    def unavailable(
        cls,
        *,
        task_id: str,
        pdf_path: str | Path | None,
        provider: str = "zatechs_gemini",
        model_name: str | None = None,
        reason: str,
        error_type: str = "VISUAL_QA_UNAVAILABLE",
    ) -> "PdfVisualReviewResult":
        item = PdfVisualReviewItem(
            visual_issue_id="V-UNAVAILABLE",
            page=None,
            severity="WARNING",
            issue_type="visual_qa_unavailable",
            region=None,
            description=reason,
            suggestion="请进行人工 PDF 评审，或检查 ZA_GEMINI_* 配置后重试视觉审核。",
            metadata={"error_type": error_type},
        )
        return cls.create(
            task_id=task_id,
            status="UNAVAILABLE",
            pdf_path=pdf_path,
            provider=provider,
            model_name=model_name,
            items=[item],
            summary={
                "error_type": error_type,
                "message": reason,
                "ready_for_human_review": True,
                "provider_available": False,
            },
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PdfVisualReviewResult":
        _require_schema(data, PDF_VISUAL_REVIEW_SCHEMA_VERSION)
        return cls(
            schema_version=str(data["schema_version"]),
            task_id=str(data.get("task_id") or ""),
            pdf_path=data.get("pdf_path"),
            provider=str(data.get("provider") or "zatechs_gemini"),
            model_name=data.get("model_name"),
            summary=dict(data.get("summary") or {}),
            items=[PdfVisualReviewItem.from_dict(item) for item in data.get("items", [])],
        ).validated()

    @classmethod
    def read_json(cls, path: str | Path) -> "PdfVisualReviewResult":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    @property
    def status(self) -> str:
        return str(self.summary.get("status") or "UNAVAILABLE")

    def validated(self) -> "PdfVisualReviewResult":
        _require_schema(self.to_dict(), PDF_VISUAL_REVIEW_SCHEMA_VERSION)
        if not self.task_id:
            raise ValueError("task_id is required")
        _validate_choice(self.status, _ALLOWED_VISUAL_REVIEW_STATUSES, "summary.status")
        _validate_unique([item.visual_issue_id for item in self.items], "visual_issue_id")
        if self.status == "PASS" and any(item.severity == "BLOCKING" for item in self.items):
            raise ValueError("PASS visual review cannot include BLOCKING items")
        return self
