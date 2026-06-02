"""Deterministic migration planning for Template-First Rebuild.

The planner maps `content_blocks.v1` to `template_slots.v1` without mutating any
DOCX files. It is intentionally conservative: risky objects and low-confidence
slot matches are marked for human review before the future rebuild engine uses
this plan.
"""

from __future__ import annotations

from pathlib import Path

from tools.rebuild.schemas import ContentBlock, ContentBlockSet, MigrationAction, MigrationPlan, TemplateSlot, TemplateSlotSet

_P2_BLOCK_TYPES = {"equation", "footnote"}
_DIRECT_BODY_BLOCK_TYPES = {"heading", "paragraph", "list", "toc"}


class MigrationPlanner:
    """Create `migration_plan.v1` from extracted content blocks and template slots."""

    def plan(
        self,
        *,
        task_id: str,
        content_blocks: ContentBlockSet,
        template_slots: TemplateSlotSet,
        content_blocks_path: str | Path | None = None,
        template_slots_path: str | Path | None = None,
        out_json: str | Path | None = None,
    ) -> MigrationPlan:
        slot_by_type = _slot_by_type(template_slots)
        body_slot = slot_by_type.get("body") or _first_slot(template_slots)
        actions: list[MigrationAction] = []
        unmapped_count = 0
        for block in content_blocks.blocks:
            if block.block_type in _P2_BLOCK_TYPES:
                actions.append(_p2_deferred_action(block, len(actions)))
                continue
            target_slot = _target_slot_for_block(block, slot_by_type, body_slot)
            if target_slot is None:
                unmapped_count += 1
                actions.append(_skip_action(block, len(actions), "未找到可用模板槽位"))
                continue
            actions.append(_action_for_block(block, target_slot, len(actions)))
        plan = MigrationPlan.create(
            task_id=task_id,
            source_document_id=content_blocks.source_document_id,
            template_document_id=template_slots.template_document_id,
            content_blocks_path=content_blocks_path,
            template_slots_path=template_slots_path,
            actions=actions,
            summary={
                "planner": "MigrationPlanner",
                "source_block_count": len(content_blocks.blocks),
                "template_slot_count": len(template_slots.slots),
                "unmapped_count": unmapped_count,
                "requires_review_reasons": _review_reason_counts(actions),
            },
        )
        if out_json:
            plan.write_json(out_json)
        return plan


def _slot_by_type(template_slots: TemplateSlotSet) -> dict[str, TemplateSlot]:
    mapping: dict[str, TemplateSlot] = {}
    for slot in template_slots.slots:
        mapping.setdefault(slot.slot_type, slot)
    return mapping


def _first_slot(template_slots: TemplateSlotSet) -> TemplateSlot | None:
    return template_slots.slots[0] if template_slots.slots else None


def _target_slot_for_block(
    block: ContentBlock,
    slot_by_type: dict[str, TemplateSlot],
    body_slot: TemplateSlot | None,
) -> TemplateSlot | None:
    if block.block_type in {"abstract", "abstract_heading"}:
        return slot_by_type.get("abstract") or body_slot
    if block.block_type == "keyword":
        return slot_by_type.get("keywords") or slot_by_type.get("abstract") or body_slot
    if block.block_type in {"reference_heading", "reference_item"}:
        return slot_by_type.get("references") or body_slot
    if block.block_type == "table":
        return slot_by_type.get("table") or body_slot
    if block.block_type == "figure":
        return slot_by_type.get("figure") or body_slot
    if block.block_type in {"figure_caption", "table_caption"}:
        return slot_by_type.get("caption") or body_slot
    if block.block_type in _DIRECT_BODY_BLOCK_TYPES or block.block_type == "equation":
        return body_slot
    if block.block_type == "appendix":
        return slot_by_type.get("appendix") or body_slot
    return body_slot


def _action_for_block(block: ContentBlock, slot: TemplateSlot, order: int) -> MigrationAction:
    if block.block_type == "toc":
        return _toc_rebuild_action(block, slot, order)
    confidence = _confidence(block, slot)
    risk_level = _risk_level(block, slot, confidence)
    review_status = "required" if _requires_review(block, slot, risk_level, confidence) else "not_required"
    reason = _reason(block, slot, review_status, confidence)
    return MigrationAction(
        action_id=f"migrate:{order:06d}",
        source_block_id=block.block_id,
        target_slot_id=slot.slot_id,
        operation="insert",
        order=order,
        target_style_id=_target_style(block, slot),
        confidence=confidence,
        risk_level=risk_level,
        review_status=review_status,
        reason=reason,
        preserves_template_structure=slot.preserves_template_structure,
        metadata={
            "block_type": block.block_type,
            "block_role": block.role,
            "slot_type": slot.slot_type,
            "source_position_id": block.source_position_id,
            "slot_confidence": slot.confidence,
            "block_requires_review": block.requires_review,
        },
    ).validated()


def _skip_action(block: ContentBlock, order: int, reason: str) -> MigrationAction:
    return MigrationAction(
        action_id=f"migrate:{order:06d}",
        source_block_id=block.block_id,
        target_slot_id="unmapped",
        operation="skip",
        order=order,
        confidence=0.0,
        risk_level="blocking",
        review_status="required",
        reason=reason,
        preserves_template_structure=True,
        metadata={"block_type": block.block_type, "source_position_id": block.source_position_id},
    ).validated()


def _toc_rebuild_action(block: ContentBlock, slot: TemplateSlot, order: int) -> MigrationAction:
    """Plan TOC blocks as one deterministic rebuilt field region.

    Source static TOC paragraphs carry stale page numbers after Template-First
    pagination changes.  They are therefore not copied verbatim; the rebuilder
    synthesizes one Word TOC field from the first TOC block and treats the
    remaining source TOC paragraphs as covered by that generated field region.
    """

    is_region_start = bool(block.metadata.get("toc_region")) and not bool(block.metadata.get("toc_entry"))
    operation = "insert" if is_region_start else "skip"
    return MigrationAction(
        action_id=f"migrate:{order:06d}",
        source_block_id=block.block_id,
        target_slot_id=slot.slot_id,
        operation=operation,
        order=order,
        target_style_id=slot.target_style_id,
        confidence=0.9 if is_region_start else 1.0,
        risk_level="medium",
        review_status="not_required",
        reason=(
            "目录域起点：重建为 Word TOC 字段并由 Word/LibreOffice 刷新页码"
            if is_region_start
            else "静态目录条目由已重建 TOC 字段覆盖，避免复制旧页码"
        ),
        preserves_template_structure=slot.preserves_template_structure,
        metadata={
            "block_type": block.block_type,
            "block_role": block.role,
            "slot_type": slot.slot_type,
            "source_position_id": block.source_position_id,
            "toc_region": bool(block.metadata.get("toc_region")),
            "toc_entry": bool(block.metadata.get("toc_entry")),
            "toc_rebuild": True,
            "toc_strategy": "word_field_rebuild",
            "static_page_numbers_copied": False,
            "block_requires_review": block.requires_review,
        },
    ).validated()


def _p2_deferred_action(block: ContentBlock, order: int) -> MigrationAction:
    return MigrationAction(
        action_id=f"migrate:{order:06d}",
        source_block_id=block.block_id,
        target_slot_id="p2-deferred",
        operation="skip",
        order=order,
        confidence=0.0,
        risk_level="high",
        review_status="required",
        reason=f"{block.block_type} 属于 P2 对象；默认跳过并进入人工复核，等待专门 deterministic copy rules",
        preserves_template_structure=True,
        metadata={
            "block_type": block.block_type,
            "block_role": block.role,
            "source_position_id": block.source_position_id,
            "migration_tier": "P2",
            "migration_policy": "defer_for_deterministic_copy_rules",
            "safe_default": "skip_without_mutation",
            "block_requires_review": block.requires_review,
        },
    ).validated()


def _confidence(block: ContentBlock, slot: TemplateSlot) -> float:
    base = min(max(slot.confidence, 0.0), 1.0)
    if block.block_type in slot.accepted_block_types:
        base += 0.12
    elif slot.slot_type == "body" and block.block_type in {"heading", "paragraph", "table", "figure", "equation", "toc"}:
        base += 0.05
    else:
        base -= 0.18
    if block.risk_level == "high":
        base -= 0.18
    elif block.risk_level == "medium":
        base -= 0.06
    elif block.risk_level == "blocking":
        base -= 0.35
    return round(min(max(base, 0.0), 1.0), 3)


def _risk_level(block: ContentBlock, slot: TemplateSlot, confidence: float) -> str:
    if block.risk_level == "blocking" or confidence < 0.35:
        return "blocking"
    if block.block_type in _P2_BLOCK_TYPES:
        return "high"
    if block.block_type in {"table", "figure", "figure_caption", "table_caption"}:
        return "medium" if confidence >= 0.75 else "high"
    if block.requires_review or block.risk_level == "high" or confidence < 0.62:
        return "high"
    if block.risk_level == "medium" or confidence < 0.82 or not slot.required:
        return "medium"
    return "low"


def _requires_review(block: ContentBlock, slot: TemplateSlot, risk_level: str, confidence: float) -> bool:
    if block.block_type in {"table", "figure", "figure_caption", "table_caption"}:
        return True
    if block.requires_review or risk_level in {"high", "blocking"}:
        return True
    if confidence < 0.75:
        return True
    if block.block_type not in slot.accepted_block_types and slot.slot_type != "body":
        return True
    return False


def _target_style(block: ContentBlock, slot: TemplateSlot) -> str | None:
    if block.block_type in {"heading", "figure_caption", "table_caption", "reference_item"}:
        return slot.target_style_id
    return slot.target_style_id


def _reason(block: ContentBlock, slot: TemplateSlot, review_status: str, confidence: float) -> str:
    base = f"{block.block_type}/{block.role} -> {slot.slot_type}（置信度 {confidence:.3f}）"
    if review_status == "required":
        return base + "；需要人工确认后再用于重建"
    return base + "；可直接进入确定性重建"


def _review_reason_counts(actions: list[MigrationAction]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for action in actions:
        if action.review_status != "required":
            continue
        key = action.risk_level
        counts[key] = counts.get(key, 0) + 1
    return counts
