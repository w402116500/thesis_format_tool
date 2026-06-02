"""Document position indexer.

Creates stable position_id records for modifiable objects detected by the
ThesisAnalyzer. Phase 5 indexes paragraph-like structures.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from tools.core.thesis_analyzer import ThesisStructure


@dataclass(frozen=True)
class PositionRecord:
    position_id: str
    object_type: str
    paragraph_index: int | None
    section_index: int | None
    text_preview: str
    full_text_hash: str
    detected_role: str
    style_id: str | None
    risk_level: str
    modifiable_fields: list[str]
    user_location_label: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DocumentPositionIndex:
    schema_version: int
    document_id: str
    source_path: str
    positions: list[PositionRecord] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["positions"] = [asdict(p) for p in self.positions]
        return data

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocumentPositionIndex":
        if data.get("schema_version") != 1:
            raise ValueError("unsupported document position index schema_version")
        positions = [PositionRecord(**dict(item)) for item in data.get("positions", [])]
        return cls(
            schema_version=int(data["schema_version"]),
            document_id=str(data["document_id"]),
            source_path=str(data["source_path"]),
            positions=positions,
            summary=dict(data.get("summary") or {}),
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "DocumentPositionIndex":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class PositionIndexer:
    def build(
        self,
        structure: ThesisStructure,
        *,
        document_id: str = "thesis",
        out_json: str | Path | None = None,
    ) -> DocumentPositionIndex:
        positions = [self._paragraph_position(paragraph) for paragraph in structure.paragraphs]
        positions.extend(self._object_position(obj) for obj in getattr(structure, "objects", []))
        risk_counts: dict[str, int] = {}
        type_counts: dict[str, int] = {}
        for position in positions:
            risk_counts[position.risk_level] = risk_counts.get(position.risk_level, 0) + 1
            type_counts[position.object_type] = type_counts.get(position.object_type, 0) + 1
        index = DocumentPositionIndex(
            schema_version=1,
            document_id=document_id,
            source_path=structure.thesis_path,
            positions=positions,
            summary={
                "position_count": len(positions),
                "risk_counts": risk_counts,
                "type_counts": type_counts,
            },
        )
        if out_json:
            index.write_json(out_json)
        return index

    def _paragraph_position(self, paragraph) -> PositionRecord:
        object_type = _object_type_for_role(paragraph.detected_role)
        position_id = f"pos:{object_type}:{paragraph.index:06d}"
        return PositionRecord(
            position_id=position_id,
            object_type=object_type,
            paragraph_index=paragraph.index,
            section_index=paragraph.section_index,
            text_preview=paragraph.text_preview,
            full_text_hash=paragraph.text_hash,
            detected_role=paragraph.detected_role,
            style_id=paragraph.style_id,
            risk_level=_risk_level(paragraph.confidence, paragraph.detected_role),
            modifiable_fields=_modifiable_fields(paragraph.detected_role),
            user_location_label=f"第 {paragraph.index + 1} 段",
        )

    def _object_position(self, obj) -> PositionRecord:
        position_id = f"pos:{obj.object_type}:{obj.index:06d}"
        return PositionRecord(
            position_id=position_id,
            object_type=obj.object_type,
            paragraph_index=obj.caption_paragraph_index if obj.caption_paragraph_index is not None else obj.anchor_paragraph_index,
            section_index=obj.section_index,
            text_preview=obj.text_preview,
            full_text_hash=obj.text_hash,
            detected_role=obj.detected_role,
            style_id=None,
            risk_level=_risk_level(obj.confidence, obj.detected_role),
            modifiable_fields=_modifiable_fields(obj.detected_role),
            user_location_label=f"{_object_label(obj.object_type)}对象 {obj.index + 1}",
            metadata={
                "anchor_paragraph_index": obj.anchor_paragraph_index,
                "caption_paragraph_index": obj.caption_paragraph_index,
                "reason": obj.reason,
            },
        )


def _object_type_for_role(role: str) -> str:
    if role.startswith("heading_") or role.endswith("_heading"):
        return "heading"
    if role == "figure_caption":
        return "figure_caption"
    if role == "table_caption":
        return "table_caption"
    if role == "reference_item":
        return "reference_item"
    return "paragraph"


def _object_label(object_type: str) -> str:
    return {
        "figure": "图",
        "table": "表",
        "equation": "公式",
        "header_footer": "页眉页脚",
    }.get(object_type, object_type)


def _risk_level(confidence: float, role: str) -> str:
    if role in {"reference_item"} and confidence < 0.85:
        return "medium"
    if confidence >= 0.9:
        return "low"
    if confidence >= 0.75:
        return "medium"
    return "high"


def _modifiable_fields(role: str) -> list[str]:
    base = ["role", "style", "font", "paragraph_spacing", "line_spacing", "alignment", "indent"]
    if role.startswith("heading_"):
        return base + ["numbering", "page_break_before", "keep_with_next"]
    if role in {"figure_caption", "table_caption"}:
        return base + ["caption_label", "numbering"]
    if role == "figure":
        return ["caption_label", "numbering", "alignment"]
    if role == "table":
        return ["caption_label", "numbering", "alignment"]
    if role == "equation":
        return ["numbering", "alignment"]
    if role == "header_footer":
        return ["role", "font", "alignment"]
    if role == "reference_item":
        return base + ["numbering"]
    return base
