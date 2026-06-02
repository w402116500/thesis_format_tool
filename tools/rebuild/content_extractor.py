"""Content block extraction for Template-First Rebuild.

This module converts the existing deterministic ThesisAnalyzer output into the
`content_blocks.v1` artifact expected by the new rebuild pipeline. It does not
store raw OOXML and only keeps previews/hashes/metadata needed for mapping and
review.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from tools.core.thesis_analyzer import ObjectStructure, ParagraphStructure, ThesisAnalyzer, ThesisStructure
from tools.rebuild.schemas import ContentBlock, ContentBlockSet


class ThesisContentExtractor:
    """Build `content_blocks.v1` artifacts from a thesis DOCX or structure."""

    def __init__(self, analyzer: ThesisAnalyzer | None = None) -> None:
        self.analyzer = analyzer or ThesisAnalyzer()

    def extract(
        self,
        thesis_docx: str | Path,
        *,
        source_document_id: str = "thesis",
        out_json: str | Path | None = None,
        structure_out_json: str | Path | None = None,
    ) -> ContentBlockSet:
        structure = self.analyzer.analyze(thesis_docx, structure_out_json)
        return self.from_structure(structure, source_document_id=source_document_id, out_json=out_json)

    def from_structure(
        self,
        structure: ThesisStructure,
        *,
        source_document_id: str = "thesis",
        out_json: str | Path | None = None,
    ) -> ContentBlockSet:
        block_items: list[tuple[tuple[int, int, int], ContentBlock]] = []
        skipped_object_counts: dict[str, int] = {}
        derived_caption_object_count = 0
        toc_entry_blocks_marked = 0
        toc_active = False

        for paragraph in structure.paragraphs:
            block_type_override: str | None = None
            metadata_extra: dict[str, Any] = {}
            if paragraph.detected_role == "toc_heading":
                toc_active = True
                metadata_extra["toc_region"] = True
            elif toc_active and _looks_like_toc_entry(paragraph.text):
                block_type_override = "toc"
                toc_entry_blocks_marked += 1
                metadata_extra.update(
                    {
                        "toc_region": True,
                        "toc_entry": True,
                        "original_detected_role": paragraph.detected_role,
                    }
                )
            elif toc_active:
                toc_active = False

            block = _paragraph_to_block(
                paragraph,
                order=0,
                block_type_override=block_type_override,
                metadata_extra=metadata_extra,
            )
            if block is not None:
                block_items.append((_source_sort_key(block, fallback_sequence=len(block_items)), block))

        for obj in structure.objects:
            if isinstance(obj.metadata, dict) and obj.metadata.get("caption_block"):
                # Caption paragraphs are already present as paragraph blocks in
                # the source body.  The analyzer's derived caption objects are
                # binding telemetry only; copying them would duplicate captions
                # and distort source-order reconstruction.
                derived_caption_object_count += 1
                continue
            block = _object_to_block(obj, order=0)
            if block is not None:
                block_items.append((_source_sort_key(block, fallback_sequence=len(block_items)), block))
            elif obj.object_type:
                skipped_object_counts[obj.object_type] = skipped_object_counts.get(obj.object_type, 0) + 1

        block_items.sort(key=lambda item: item[0])
        blocks = [replace(block, order=order).validated() for order, (_, block) in enumerate(block_items)]
        block_set = ContentBlockSet.create(
            source_document_id=source_document_id,
            source_path=structure.thesis_path,
            source_hash=structure.thesis_hash,
            blocks=blocks,
            summary={
                "source_paragraph_count": len(structure.paragraphs),
                "source_object_count": len(structure.objects),
                "p2_object_counts": _p2_object_counts(blocks),
                "skipped_source_object_counts": skipped_object_counts,
                "derived_caption_object_count": derived_caption_object_count,
                "toc_entry_blocks_marked": toc_entry_blocks_marked,
                "source_ordering": "document_body_child_index",
                "extractor": "ThesisContentExtractor",
            },
        )
        if out_json:
            block_set.write_json(out_json)
        return block_set


def _paragraph_to_block(
    paragraph: ParagraphStructure,
    *,
    order: int,
    block_type_override: str | None = None,
    metadata_extra: dict[str, Any] | None = None,
) -> ContentBlock | None:
    block_type = block_type_override or _block_type_for_role(paragraph.detected_role)
    if block_type is None:
        return None
    risk_level = _risk_level_for_confidence(paragraph.confidence, paragraph.detected_role)
    metadata = {
        "confidence": paragraph.confidence,
        "reason": paragraph.reason,
        "body_child_index": paragraph.body_child_index,
        "source_kind": "paragraph",
    }
    metadata.update(metadata_extra or {})
    return ContentBlock.from_text(
        block_id=f"block:{paragraph.index:06d}:{block_type}",
        block_type=block_type,
        source_position_id=f"pos:{_position_object_type(paragraph.detected_role)}:{paragraph.index:06d}",
        order=order,
        text=paragraph.text,
        role=paragraph.detected_role,
        style_id=paragraph.style_id,
        section_index=paragraph.section_index,
        paragraph_index=paragraph.index,
        risk_level=risk_level,
        requires_review=risk_level in {"high", "blocking"},
        metadata=metadata,
    )


def _object_to_block(obj: ObjectStructure, *, order: int) -> ContentBlock | None:
    block_type = _object_block_type(obj)
    if block_type is None:
        return None
    risk_level = _risk_level_for_confidence(obj.confidence, obj.detected_role)
    return ContentBlock(
            block_id=f"block:object:{obj.index:06d}:{block_type}",
            block_type=block_type,
            source_position_id=f"pos:{obj.object_type}:{obj.index:06d}",
        order=order,
        text_preview=obj.text_preview,
        text_hash=obj.text_hash,
        role=obj.detected_role,
        style_id=None,
        section_index=obj.section_index,
        paragraph_index=obj.caption_paragraph_index,
        object_ref=f"{obj.object_type}:{obj.index}",
        risk_level=risk_level,
        requires_review=True if block_type in {"table", "figure", "equation", "footnote"} else risk_level in {"high", "blocking"},
        package_part_refs=list(obj.metadata.get("package_part_refs", [])) if isinstance(obj.metadata, dict) else [],
        relationship_ids=list(obj.metadata.get("relationship_ids", [])) if isinstance(obj.metadata, dict) else [],
        metadata={
            "confidence": obj.confidence,
            "reason": obj.reason,
            "anchor_paragraph_index": obj.anchor_paragraph_index,
            "caption_paragraph_index": obj.caption_paragraph_index,
            "source_kind": "object",
            **_p2_safety_metadata(block_type),
            **(obj.metadata if isinstance(obj.metadata, dict) else {}),
        },
    ).validated()


def _block_type_for_role(role: str) -> str | None:
    if role.startswith("heading_"):
        return "heading"
    mapping = {
        "abstract_heading": "abstract_heading",
        "toc_heading": "toc",
        "figure_caption": "figure_caption",
        "table_caption": "table_caption",
        "reference_heading": "reference_heading",
        "reference_item": "reference_item",
        "body": "paragraph",
    }
    return mapping.get(role, "paragraph")


def _object_block_type(obj: ObjectStructure) -> str | None:
    if obj.object_type in {"figure", "table", "equation"}:
        return obj.object_type
    if obj.object_type == "header_footer":
        # Header/footer belongs to the template preservation boundary, not thesis
        # body migration. Keep it out of content_blocks to avoid overwriting the
        # template's own header/footer structure.
        return None
    return "unknown"


def _p2_safety_metadata(block_type: str) -> dict[str, str | bool]:
    if block_type in {"equation", "footnote"}:
        return {
            "migration_tier": "P2",
            "migration_policy": "defer_for_deterministic_copy_rules",
            "safe_default": "skip_without_mutation",
            "requires_manual_review": True,
        }
    return {}


def _p2_object_counts(blocks: list[ContentBlock]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for block in blocks:
        if block.metadata.get("migration_tier") != "P2":
            continue
        counts[block.block_type] = counts.get(block.block_type, 0) + 1
    return counts


def _source_sort_key(block: ContentBlock, *, fallback_sequence: int) -> tuple[int, int, int]:
    body_child_index = _safe_int(block.metadata.get("body_child_index"))
    if body_child_index is None:
        paragraph_index = _safe_int(block.paragraph_index)
        if paragraph_index is not None:
            body_child_index = 1_000_000 + paragraph_index
        else:
            body_child_index = 2_000_000 + fallback_sequence

    priority = 1
    if block.metadata.get("source_kind") == "object":
        priority = 0
    elif block.block_type in {"figure_caption", "table_caption"}:
        priority = 2
    return (body_child_index, priority, fallback_sequence)


def _safe_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


_TOC_PAGE_TAIL_RE = re.compile(r"\s+(?:[ivxlcdm]+|\d+)$", re.IGNORECASE)
_TOC_ENTRY_RE = re.compile(
    r"""
    ^\s*
    (?:
        摘\s*要
        | abstract
        | 致\s*谢
        | 参考\s*文献
        | 附\s*录
        | 第\s*\d+\s*章\s+.+
        | \d+(?:[.．]\d+)*\s+.+
    )
    \s+
    (?:[ivxlcdm]+|\d+)
    \s*$
    """,
    re.IGNORECASE | re.VERBOSE,
)


def _looks_like_toc_entry(text: str) -> bool:
    normalized = " ".join((text or "").replace("\u3000", " ").split())
    if not normalized or not _TOC_PAGE_TAIL_RE.search(normalized):
        return False
    return bool(_TOC_ENTRY_RE.match(normalized))


def _position_object_type(role: str) -> str:
    if role.startswith("heading_") or role.endswith("_heading"):
        return "heading"
    if role == "figure_caption":
        return "figure_caption"
    if role == "table_caption":
        return "table_caption"
    if role == "reference_item":
        return "reference_item"
    return "paragraph"


def _risk_level_for_confidence(confidence: float, role: str) -> str:
    if role in {"figure", "table", "equation"}:
        return "medium"
    if confidence >= 0.9:
        return "low"
    if confidence >= 0.75:
        return "medium"
    return "high"
