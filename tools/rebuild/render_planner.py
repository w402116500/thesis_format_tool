"""Phase 110 render plan generation for template skeleton filling."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

RENDER_PLAN_SCHEMA_VERSION = "render_plan.v1"


@dataclass(frozen=True)
class RenderPlan:
    schema_version: str
    task_id: str
    source_document_id: str
    template_document_id: str
    operations: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RenderPlan":
        if data.get("schema_version") != RENDER_PLAN_SCHEMA_VERSION:
            raise ValueError("unsupported render plan schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "RenderPlan":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class RenderPlanner:
    def plan(
        self,
        *,
        source_semantic_model: dict[str, Any] | str | Path,
        template_profile: dict[str, Any] | str | Path,
        skeleton_map: dict[str, Any] | str | Path,
        task_id: str = "phase110-render",
        out_json: str | Path | None = None,
    ) -> RenderPlan:
        model = _read_json(source_semantic_model)
        profile = _read_json(template_profile)
        skeleton = _read_json(skeleton_map)
        style_roles = profile.get("style_roles") or {}
        operations: list[dict[str, Any]] = []
        order = 0
        front = model.get("front_matter") or {}
        if front.get("cover_candidates"):
            operations.append(
                _operation(
                    order,
                    "fill_cover",
                    "skeleton-cover",
                    front["cover_candidates"],
                    style_roles.get("body"),
                    "填充封面候选字段",
                )
            )
            order += 1
        abstract_refs = []
        if front.get("abstract_heading"):
            abstract_refs.append(front["abstract_heading"])
        abstract_refs.extend(front.get("abstract_blocks") or [])
        if abstract_refs:
            operations.append(
                _operation(order, "fill_abstract", "skeleton-abstract", abstract_refs, style_roles.get("body"), "填充摘要")
            )
            order += 1
        if front.get("keywords"):
            operations.append(
                _operation(order, "fill_keywords", "skeleton-abstract", front["keywords"], style_roles.get("body"), "填充关键词")
            )
            order += 1
        body_refs = _body_refs(model)
        operations.append(
            _operation(order, "fill_body", "skeleton-body", body_refs, style_roles.get("body"), "按章节树填充正文")
        )
        order += 1
        ref_items = []
        refs = model.get("references") or {}
        if refs.get("heading"):
            ref_items.append(refs["heading"])
        ref_items.extend(refs.get("items") or [])
        if ref_items:
            operations.append(
                _operation(order, "fill_references", "skeleton-references", ref_items, style_roles.get("body"), "填充参考文献")
            )
            order += 1
        operations.append(
            {
                "operation_id": f"render-op-{order:04d}",
                "operation": "refresh_toc",
                "target_slot_id": "skeleton-toc",
                "source_refs": [],
                "target_style_id": style_roles.get("toc"),
                "order": order,
                "confidence": 0.92,
                "risk_level": "low",
                "reason": "使用模板骨架中的 Word TOC 域，PDF Gate/Word 打开时刷新",
                "metadata": {"skeleton_slot_count": len(skeleton.get("slots", []))},
            }
        )
        summary = {
            "operation_count": len(operations),
            "source_candidate_count": model.get("summary", {}).get("candidate_count", 0),
            "chapter_count": model.get("summary", {}).get("chapter_count", 0),
            "skeleton_slot_count": len(skeleton.get("slots", [])),
            "template_profile_schema": profile.get("schema_version"),
        }
        plan = RenderPlan(
            schema_version=RENDER_PLAN_SCHEMA_VERSION,
            task_id=task_id,
            source_document_id=model.get("source_document_id") or "source",
            template_document_id=profile.get("template_document_id") or skeleton.get("template_document_id") or "template",
            operations=operations,
            summary=summary,
        )
        if out_json:
            plan.write_json(out_json)
        return plan


def _operation(order: int, operation: str, slot: str, refs: list[dict[str, Any]], style_id: str | None, reason: str) -> dict[str, Any]:
    return {
        "operation_id": f"render-op-{order:04d}",
        "operation": operation,
        "target_slot_id": slot,
        "source_refs": refs,
        "target_style_id": style_id,
        "order": order,
        "confidence": 0.82,
        "risk_level": "medium" if any((ref.get("confidence") or 1) < 0.75 for ref in refs) else "low",
        "reason": reason,
        "metadata": {"source_ref_count": len(refs)},
    }


def _body_refs(model: dict[str, Any]) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for chapter in (model.get("body") or {}).get("chapters", []):
        refs.extend(_heading_tree_refs(chapter))
    return refs


def _heading_tree_refs(node: dict[str, Any]) -> list[dict[str, Any]]:
    refs = [_heading_ref(node, f"heading_{int(node.get('level') or 1)}")]
    for block in node.get("content_blocks") or []:
        refs.append(block)
    for child in _heading_children(node):
        refs.extend(_heading_tree_refs(child))
    return refs


def _heading_children(node: dict[str, Any]) -> list[dict[str, Any]]:
    if node.get("children") is not None:
        return list(node.get("children") or [])
    if int(node.get("level") or 1) == 1:
        return list(node.get("sections") or [])
    return list(node.get("subsections") or [])


def _heading_ref(node: dict[str, Any], role: str) -> dict[str, Any]:
    return {
        "candidate_id": node.get("candidate_id"),
        "role": role,
        "block_ref": node.get("block_ref"),
        "body_child_index": node.get("body_child_index"),
        "text_preview": node.get("title"),
        "text_hash": None,
        "confidence": node.get("confidence", 0.9),
    }


def _read_json(value: dict[str, Any] | str | Path) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return json.loads(Path(value).read_text(encoding="utf-8"))
