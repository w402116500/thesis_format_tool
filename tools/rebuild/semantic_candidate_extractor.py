"""Phase 110 source semantic candidate and chapter-section model extraction.

The extractor consumes ``openxml_inventory.v1`` and builds a deterministic
source-side semantic model.  AI can later be inserted only for low-confidence
candidate decisions, but this module already provides the auditable baseline:
title hierarchy, chapter/section attribution, captions, objects, references,
front matter, and risky object summaries.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .openxml_inventory import OpenXmlInventory

SEMANTIC_CANDIDATES_SCHEMA_VERSION = "semantic_candidates.v1"
SOURCE_SEMANTIC_MODEL_SCHEMA_VERSION = "source_semantic_model.v1"


@dataclass(frozen=True)
class SemanticCandidates:
    schema_version: str
    source_document_id: str
    source_path: str
    source_hash: str | None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SemanticCandidates":
        if data.get("schema_version") != SEMANTIC_CANDIDATES_SCHEMA_VERSION:
            raise ValueError("unsupported semantic candidates schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "SemanticCandidates":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass(frozen=True)
class SourceSemanticModel:
    schema_version: str
    source_document_id: str
    source_path: str
    source_hash: str | None
    metadata: dict[str, Any] = field(default_factory=dict)
    front_matter: dict[str, Any] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)
    objects: list[dict[str, Any]] = field(default_factory=list)
    references: dict[str, Any] = field(default_factory=dict)
    risky_objects: list[dict[str, Any]] = field(default_factory=list)
    source_refs: dict[str, Any] = field(default_factory=dict)
    confidence: dict[str, Any] = field(default_factory=dict)
    auto_fixes: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SourceSemanticModel":
        if data.get("schema_version") != SOURCE_SEMANTIC_MODEL_SCHEMA_VERSION:
            raise ValueError("unsupported source semantic model schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "SourceSemanticModel":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class SemanticCandidateExtractor:
    """Build deterministic semantic candidates and a source semantic model."""

    def extract(
        self,
        inventory: OpenXmlInventory | dict[str, Any] | str | Path,
        *,
        source_document_id: str | None = None,
        candidates_out: str | Path | None = None,
        model_out: str | Path | None = None,
    ) -> tuple[SemanticCandidates, SourceSemanticModel]:
        inv = _coerce_inventory(inventory)
        document_id = source_document_id or inv.document_id
        candidates = _build_candidates(inv)
        model = _build_model(inv, document_id, candidates)
        candidate_set = SemanticCandidates(
            schema_version=SEMANTIC_CANDIDATES_SCHEMA_VERSION,
            source_document_id=document_id,
            source_path=inv.docx_path,
            source_hash=inv.docx_hash,
            candidates=candidates,
            summary=_candidate_summary(candidates),
        )
        if candidates_out:
            candidate_set.write_json(candidates_out)
        if model_out:
            model.write_json(model_out)
        return candidate_set, model


def _coerce_inventory(value: OpenXmlInventory | dict[str, Any] | str | Path) -> OpenXmlInventory:
    if isinstance(value, OpenXmlInventory):
        return value
    if isinstance(value, (str, Path)):
        return OpenXmlInventory.read_json(value)
    return OpenXmlInventory.from_dict(dict(value))


def _build_candidates(inv: OpenXmlInventory) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    current_heading_stack: list[dict[str, Any] | None] = [None] * 6
    in_references = False
    pending_object: dict[str, Any] | None = None
    for order, child in enumerate(inv.body.get("children", [])):
        role, confidence, evidence = _detect_candidate_role(child, in_references)
        if role == "reference_heading":
            in_references = True
        elif in_references and role == "body_paragraph":
            role, confidence, evidence = "reference_item", max(confidence, 0.72), evidence + ["inside references section"]
        heading_level = _heading_level(role)
        if heading_level:
            current_heading_stack[heading_level - 1] = {
                "candidate_id": f"cand-{order:05d}",
                "level": heading_level,
                "title": child.get("text_preview") or "",
                "block_ref": child.get("block_ref"),
                "body_child_index": child.get("body_child_index"),
            }
            for idx in range(heading_level, len(current_heading_stack)):
                current_heading_stack[idx] = None
        chapter = current_heading_stack[0]
        section = current_heading_stack[1]
        subsection = current_heading_stack[2]
        heading_path = [dict(node) for node in current_heading_stack if node is not None]
        candidate = {
            "candidate_id": f"cand-{order:05d}",
            "order": order,
            "block_ref": child.get("block_ref"),
            "block_kind": child.get("kind"),
            "body_child_index": child.get("body_child_index"),
            "section_index": child.get("section_index"),
            "role": role,
            "confidence": confidence,
            "evidence": evidence,
            "text_preview": child.get("text_preview") or "",
            "text_hash": child.get("text_hash"),
            "text_length": child.get("text_length", 0),
            "style_id": child.get("style_id"),
            "chapter": chapter,
            "section": section,
            "subsection": subsection,
            "heading_level": heading_level,
            "heading_path": heading_path,
            "object_summary": child.get("object_summary") or {},
            "anchor_summary": child.get("anchor_summary") or {},
            "numbering_summary": ((child.get("paragraph_properties") or {}).get("numbering") or {}),
            "paragraph_properties": child.get("paragraph_properties") or {},
            "field_instructions": child.get("field_instructions") or [],
            "relationship_ids": child.get("relationship_ids") or [],
            "relationship_targets": child.get("relationship_targets") or [],
            "source_refs": {
                "block_ref": child.get("block_ref"),
                "body_child_index": child.get("body_child_index"),
                "section_index": child.get("section_index"),
            },
        }
        if role in {"figure_object", "table_object", "equation_object"}:
            pending_object = candidate
        elif role in {"figure_caption", "table_caption"} and pending_object is not None:
            candidate["paired_object_candidate_id"] = pending_object["candidate_id"]
            pending_object["paired_caption_candidate_id"] = candidate["candidate_id"]
            pending_object = None
        candidates.append(candidate)
    return candidates


def _detect_candidate_role(child: dict[str, Any], in_references: bool) -> tuple[str, float, list[str]]:
    text = (child.get("text_preview") or "").strip()
    kind = child.get("kind")
    object_summary = child.get("object_summary") or {}
    field_instr = " ".join(child.get("field_instructions") or [])
    style_id = str(child.get("style_id") or "")
    style_token = style_id.lower().replace(" ", "")
    if kind == "table":
        return "table_object", 0.78, ["body child is table"]
    if kind == "section_properties":
        return "section_properties", 0.95, ["section property marker"]
    if field_instr and re.search(r"\bTOC\b", field_instr, re.I):
        return "toc", 0.96, ["field instruction contains TOC"]
    if (object_summary.get("drawing_count", 0) > 0 or object_summary.get("pict_count", 0) > 0) and not text:
        return "figure_object", 0.76, ["paragraph contains drawing or VML pict"]
    if object_summary.get("math_count", 0) > 0:
        return "equation_object", 0.78, ["paragraph contains Office Math"]
    if re.search(r"heading1|标题1", style_token):
        return "heading_1", 0.95, [f"style {style_id} matches heading 1"]
    if re.search(r"heading2|标题2", style_token):
        return "heading_2", 0.95, [f"style {style_id} matches heading 2"]
    if re.search(r"heading3|标题3", style_token):
        return "heading_3", 0.95, [f"style {style_id} matches heading 3"]
    outline = child.get("outline_level")
    if isinstance(outline, int) and 0 <= outline <= 5:
        return f"heading_{outline + 1}", 0.94, [f"paragraph outline level {outline}"]
    if re.match(r"^(第\s*[一二三四五六七八九十百千万0-9]+\s*[章节]|Chapter\s+\d+)", text, re.I):
        return "heading_1", 0.9, ["text matches chapter heading"]
    if _looks_like_toc_entry(text):
        return "toc_entry", 0.82, ["text matches static TOC entry"]
    if re.match(r"^\d+\s+\S+", text):
        return "heading_1", 0.86, ["text matches numbered chapter heading"]
    if re.match(r"^\d+(\.\d+){1,4}\s+\S+", text):
        level = min(text.split()[0].count(".") + 1, 5)
        return f"heading_{level}", 0.88, ["text matches numbered section heading"]
    if re.match(r"^(图|Figure)\s*\d+([-.]\d+)*", text, re.I):
        return "figure_caption", 0.9, ["text matches figure caption"]
    if re.match(r"^(表|Table)\s*\d+([-.]\d+)*", text, re.I):
        return "table_caption", 0.9, ["text matches table caption"]
    if _looks_like_abstract_heading(text):
        return "abstract_heading", 0.9, ["text matches abstract heading"]
    if re.match(r"^(关键词|关键字|Keywords?)[:：]", text, re.I):
        return "keywords", 0.88, ["text matches keywords"]
    if text in {"目录", "目 录", "Table of Contents"}:
        return "toc", 0.88, ["text matches TOC heading"]
    if text in {"参考文献", "References", "REFERENCES"}:
        return "reference_heading", 0.95, ["text matches references heading"]
    if in_references or re.match(r"^(\[?\d+\]?|[A-Z][a-z]+,\s).{2,}", text):
        if re.match(r"^\[?\d+\]?\s*[.、]?", text) or in_references:
            return "reference_item", 0.74, ["text is inside or matches references"]
    return "body_paragraph", 0.66, ["default body paragraph"]


def _looks_like_abstract_heading(text: str) -> bool:
    compact = re.sub(r"\s+", "", text or "")
    return compact in {"摘要", "中文摘要"} or (text or "").strip() in {"Abstract", "ABSTRACT"}


def _looks_like_toc_entry(text: str) -> bool:
    if not text:
        return False
    # Static TOC entries usually end with a page number and are extracted before
    # the real body starts.  They must not become body headings.
    return bool(re.match(r"^(\d+(\.\d+){0,4}|摘\s*要|Abstract|参考文献|致谢|附录)(?:\s+\S.*)?\s+\d+$", text, re.I))


def _heading_level(role: str) -> int | None:
    match = re.match(r"heading_(\d+)$", role)
    return int(match.group(1)) if match else None


def _build_model(inv: OpenXmlInventory, document_id: str, candidates: list[dict[str, Any]]) -> SourceSemanticModel:
    chapters = _build_chapter_tree(candidates)
    objects = _object_entries(candidates)
    references = _references(candidates)
    risky = _risky_objects(candidates, inv)
    risky_policy = _risky_object_policy(risky)
    list_numbering = _list_numbering_summary(candidates)
    caption_references = _caption_reference_policy(candidates)
    front_matter = _front_matter(candidates)
    confidence = _confidence(candidates)
    section_content_coverage = _section_content_coverage(chapters)
    source_refs = {
        "inventory_schema_version": inv.schema_version,
        "body_child_count": inv.coverage.get("body_child_count", 0),
        "paragraph_count": inv.coverage.get("paragraph_count", 0),
        "table_count": inv.coverage.get("table_count", 0),
        "section_count": inv.coverage.get("section_count", 0),
        "style_count": inv.coverage.get("style_count", 0),
        "media_part_count": inv.coverage.get("media_part_count", 0),
    }
    summary = {
        "candidate_count": len(candidates),
        "chapter_count": len(chapters),
        "object_count": len(objects),
        "reference_item_count": len(references.get("items", [])),
        "risky_object_count": len(risky),
        "risky_object_policy_status": risky_policy["status"],
        "risky_object_policy_action": risky_policy["action"],
        "risky_object_counts": risky_policy["counts"],
        "list_numbering_paragraph_count": list_numbering["paragraph_count"],
        "list_numbering_num_ids": list_numbering["num_ids"],
        "list_numbering_role_counts": list_numbering["role_counts"],
        "figure_caption_label_count": caption_references["figure_caption_label_count"],
        "table_caption_label_count": caption_references["table_caption_label_count"],
        "body_figure_reference_count": caption_references["body_figure_reference_count"],
        "body_table_reference_count": caption_references["body_table_reference_count"],
        "caption_sequence_field_count": caption_references["caption_sequence_field_count"],
        "unresolved_caption_reference_count": caption_references["unresolved_caption_reference_count"],
        "low_confidence_count": len([item for item in candidates if item.get("confidence", 0) < 0.75]),
        "section_node_count": section_content_coverage["summary"]["section_node_count"],
        "empty_section_node_count": section_content_coverage["summary"]["empty_section_node_count"],
        "section_content_block_count": section_content_coverage["summary"]["content_block_count"],
        "section_content_warning_count": section_content_coverage["summary"]["section_content_warning_count"],
        "section_content_scope_counts": {
            "direct": section_content_coverage["summary"]["direct_content_node_count"],
            "descendant_only": section_content_coverage["summary"]["descendant_only_node_count"],
            "object_only": section_content_coverage["summary"]["object_only_node_count"],
            "empty": section_content_coverage["summary"]["empty_section_node_count"],
        },
        "section_content_judgment_status_counts": section_content_coverage["summary"]["judgment_status_counts"],
    }
    return SourceSemanticModel(
        schema_version=SOURCE_SEMANTIC_MODEL_SCHEMA_VERSION,
        source_document_id=document_id,
        source_path=inv.docx_path,
        source_hash=inv.docx_hash,
        metadata={
            "document_id": document_id,
            "text_policy": "preview_and_hash_only",
            "ai_policy": "deterministic_baseline_ai_only_for_low_confidence_future_step",
            "risky_object_policy": risky_policy,
            "list_numbering_policy": list_numbering,
            "caption_reference_policy": caption_references,
        },
        front_matter=front_matter,
        body={
            "chapters": chapters,
            "unassigned_blocks": _unassigned_blocks(candidates),
            "section_content_coverage": section_content_coverage,
        },
        objects=objects,
        references=references,
        risky_objects=risky,
        source_refs=source_refs,
        confidence=confidence,
        auto_fixes=[],
        summary=summary,
    )


def _build_chapter_tree(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    chapters: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []
    for item in candidates:
        role = item["role"]
        level = _heading_level(role)
        if level:
            node = _heading_node(item, level)
            while stack and int(stack[-1].get("level") or 1) >= level:
                stack.pop()
            if stack:
                _append_heading_child(stack[-1], node)
            else:
                chapters.append(node)
            stack.append(node)
        elif role not in {"section_properties"}:
            target = stack[-1] if stack else None
            if target is not None:
                target["content_blocks"].append(_content_ref(item))
    return chapters


def _heading_node(item: dict[str, Any], level: int) -> dict[str, Any]:
    children: list[dict[str, Any]] = []
    return {
        "title": item.get("text_preview"),
        "level": level,
        "candidate_id": item.get("candidate_id"),
        "block_ref": item.get("block_ref"),
        "body_child_index": item.get("body_child_index"),
        "confidence": item.get("confidence"),
        "children": children,
        # Backward-compatible aliases used by Phase110-D/E renderers and tests.
        # Level-1 headings expose children as sections; lower headings expose
        # deeper headings as subsections.  Both aliases point at the same list.
        "sections": children if level == 1 else None,
        "subsections": children if level >= 2 else None,
        "content_blocks": [],
    }


def _append_heading_child(parent: dict[str, Any], child: dict[str, Any]) -> None:
    children = parent.setdefault("children", [])
    children.append(child)
    if int(parent.get("level") or 1) == 1:
        parent["sections"] = children
    else:
        parent["subsections"] = children


def _content_ref(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "candidate_id": item.get("candidate_id"),
        "role": item.get("role"),
        "block_ref": item.get("block_ref"),
        "body_child_index": item.get("body_child_index"),
        "text_preview": item.get("text_preview"),
        "text_hash": item.get("text_hash"),
        "confidence": item.get("confidence"),
        "block_kind": item.get("block_kind"),
        "object_summary": item.get("object_summary") or {},
        "anchor_summary": item.get("anchor_summary") or {},
        "numbering_summary": item.get("numbering_summary") or {},
        "paragraph_properties": item.get("paragraph_properties") or {},
        "field_instructions": item.get("field_instructions") or [],
        "relationship_ids": item.get("relationship_ids") or [],
        "relationship_targets": item.get("relationship_targets") or [],
    }


def _section_content_coverage(chapters: list[dict[str, Any]]) -> dict[str, Any]:
    nodes: list[dict[str, Any]] = []
    for chapter in chapters:
        _collect_section_coverage_node(chapter, [], nodes)
    empty_nodes = [node for node in nodes if node["direct_content_count"] == 0 and node["descendant_content_count"] == 0]
    leaf_nodes = [node for node in nodes if node["is_leaf"]]
    empty_leaf_nodes = [node for node in leaf_nodes if node["descendant_content_count"] == 0]
    judgment_status_counts = _status_counts(nodes, "judgment_status")
    return {
        "nodes": nodes,
        "summary": {
            "section_node_count": len(nodes),
            "leaf_node_count": len(leaf_nodes),
            "content_block_count": sum(int(node["direct_content_count"]) for node in nodes),
            "object_block_count": sum(int(node["object_count"]) for node in nodes),
            "empty_section_node_count": len(empty_nodes),
            "empty_leaf_node_count": len(empty_leaf_nodes),
            "max_depth": max((int(node["level"]) for node in nodes), default=0),
            "judgment_status_counts": judgment_status_counts,
            "section_content_warning_count": int(judgment_status_counts.get("WARNING", 0)),
            "direct_content_node_count": sum(1 for node in nodes if node.get("content_scope") == "direct"),
            "descendant_only_node_count": sum(1 for node in nodes if node.get("content_scope") == "descendant_only"),
            "object_only_node_count": sum(1 for node in nodes if node.get("content_scope") == "object_only"),
        },
        "empty_nodes": [
            {
                "candidate_id": node["candidate_id"],
                "level": node["level"],
                "title": node["title"],
                "heading_path": node["heading_path"],
            }
            for node in empty_nodes[:50]
        ],
    }


def _collect_section_coverage_node(node: dict[str, Any], parent_path: list[str], output: list[dict[str, Any]]) -> int:
    title = str(node.get("title") or "").strip()
    heading_path = [*parent_path, title] if title else list(parent_path)
    children = list(node.get("children") or [])
    content_blocks = list(node.get("content_blocks") or [])
    child_total = 0
    for child in children:
        child_total += _collect_section_coverage_node(child, heading_path, output)
    direct_roles = _role_counts(content_blocks)
    direct_count = len(content_blocks)
    descendant_count = direct_count + child_total
    object_count = sum(
        1
        for block in content_blocks
        if block.get("role") in {"figure_object", "table_object", "equation_object"}
    )
    text_samples = _coverage_text_samples(content_blocks)
    judgment_status, content_scope, judgment_reasons = _node_content_judgment(
        direct_count=direct_count,
        descendant_count=descendant_count,
        object_count=object_count,
        text_sample_count=len(text_samples),
    )
    output.append(
        {
            "candidate_id": node.get("candidate_id"),
            "level": int(node.get("level") or 1),
            "title": title,
            "heading_path": heading_path,
            "is_leaf": not children,
            "child_heading_count": len(children),
            "direct_content_count": direct_count,
            "descendant_content_count": descendant_count,
            "role_counts": direct_roles,
            "object_count": object_count,
            "textual_sample_count": len(text_samples),
            "content_scope": content_scope,
            "judgment_status": judgment_status,
            "judgment_reasons": judgment_reasons,
            "first_block_refs": [block.get("block_ref") for block in content_blocks[:5] if block.get("block_ref")],
            "first_text_previews": text_samples,
        }
    )
    return descendant_count


def _coverage_text_samples(blocks: list[dict[str, Any]]) -> list[str]:
    samples: list[str] = []
    for block in blocks:
        role = block.get("role")
        if role in {"table_object", "figure_object", "equation_object"}:
            continue
        preview = str(block.get("text_preview") or "").strip()
        if preview:
            samples.append(preview)
        if len(samples) >= 3:
            break
    return samples


def _role_counts(blocks: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for block in blocks:
        role = str(block.get("role") or "unknown")
        counts[role] = counts.get(role, 0) + 1
    return counts


def _status_counts(items: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        value = str(item.get(key) or "UNKNOWN")
        counts[value] = counts.get(value, 0) + 1
    return counts


def _node_content_judgment(
    *,
    direct_count: int,
    descendant_count: int,
    object_count: int,
    text_sample_count: int,
) -> tuple[str, str, list[str]]:
    """Classify whether a chapter/section node has attributable content.

    The judgment is structural rather than editorial: it tells downstream QA
    whether this heading owns direct content, only inherits content through
    child headings, is object-only, or is empty.  It intentionally does not
    decide whether the prose itself is semantically correct.
    """

    if descendant_count <= 0:
        return "WARNING", "empty", ["no direct or descendant content under this heading"]
    if direct_count <= 0:
        return "PASS", "descendant_only", ["content exists in descendant headings"]
    if object_count >= direct_count and text_sample_count == 0:
        return "PASS", "object_only", ["direct content is object-only"]
    return "PASS", "direct", ["direct content exists under this heading"]


def _object_entries(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    objects = []
    for item in candidates:
        if item["role"] not in {"figure_object", "table_object", "equation_object", "figure_caption", "table_caption"}:
            continue
        objects.append(
            {
                "candidate_id": item["candidate_id"],
                "object_type": item["role"].replace("_object", "").replace("_caption", ""),
                "role": item["role"],
                "paired_candidate_id": item.get("paired_caption_candidate_id") or item.get("paired_object_candidate_id"),
                "chapter": (item.get("chapter") or {}).get("title") if item.get("chapter") else None,
                "section": (item.get("section") or {}).get("title") if item.get("section") else None,
                "text_preview": item.get("text_preview"),
                "source_refs": item.get("source_refs"),
                "relationship_targets": item.get("relationship_targets") or [],
                "confidence": item.get("confidence"),
            }
        )
    return objects


def _references(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    heading = next((item for item in candidates if item["role"] == "reference_heading"), None)
    items = [_content_ref(item) for item in candidates if item["role"] == "reference_item"]
    return {
        "heading": _content_ref(heading) if heading else None,
        "items": items,
        "item_count": len(items),
        "confidence": 0.9 if heading and items else (0.65 if items else 0.0),
    }


def _front_matter(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    abstract_indices = [idx for idx, item in enumerate(candidates) if item["role"] == "abstract_heading"]
    abstract_index = abstract_indices[0] if abstract_indices else None
    abstract_heading = candidates[abstract_index] if abstract_index is not None else None
    abstract_blocks: list[dict[str, Any]] = []
    if abstract_index is not None:
        for item in candidates[abstract_index + 1 :]:
            if item["role"] in {"keywords", "toc", "heading_1", "abstract_heading"}:
                break
            if item["role"] == "body_paragraph":
                abstract_blocks.append(_content_ref(item))
    additional_abstracts: list[dict[str, Any]] = []
    for extra_index in abstract_indices[1:]:
        blocks: list[dict[str, Any]] = []
        for item in candidates[extra_index + 1 :]:
            if item["role"] in {"keywords", "toc", "heading_1", "abstract_heading"}:
                break
            if item["role"] == "body_paragraph":
                blocks.append(_content_ref(item))
        additional_abstracts.append({"heading": _content_ref(candidates[extra_index]), "blocks": blocks})
    keywords = [item for item in candidates if item["role"] == "keywords"]
    toc = [item for item in candidates if item["role"] == "toc"]
    first_heading_index = next((idx for idx, item in enumerate(candidates) if item["role"] == "heading_1"), None)
    cover_candidates = [
        _content_ref(item)
        for idx, item in enumerate(candidates)
        if first_heading_index is not None
        and idx < first_heading_index
        and item["role"] in {"body_paragraph", "table_object"}
    ][:30]
    return {
        "cover_candidates": cover_candidates,
        "abstract_heading": _content_ref(abstract_heading) if abstract_heading else None,
        "abstract_blocks": abstract_blocks,
        "additional_abstracts": additional_abstracts,
        "keywords": [_content_ref(item) for item in keywords],
        "toc": [_content_ref(item) for item in toc],
    }


def _risky_objects(candidates: list[dict[str, Any]], inv: OpenXmlInventory) -> list[dict[str, Any]]:
    risky = []
    for item in candidates:
        object_summary = item.get("object_summary") or {}
        anchor_summary = item.get("anchor_summary") or {}
        reasons = []
        if object_summary.get("footnote_ref_count", 0) or object_summary.get("endnote_ref_count", 0):
            reasons.append("note reference requires relationship/part merge policy")
        if object_summary.get("comment_ref_count", 0):
            reasons.append("comment reference requires comments part policy")
        if _is_toc_like_anchor_candidate(item):
            pass
        elif anchor_summary.get("relationship_hyperlink_count", 0):
            reasons.append("external hyperlink relationship requires relationship remap policy")
        else:
            if anchor_summary.get("anchor_hyperlink_count", 0):
                reasons.append("internal hyperlink anchor requires paragraph XML preservation")
            if anchor_summary.get("bookmark_start_count", 0) or anchor_summary.get("bookmark_end_count", 0):
                reasons.append("bookmark markers require paragraph XML preservation")
            if anchor_summary.get("field_reference_count", 0):
                reasons.append("cross-reference field requires paragraph XML preservation")
        if item.get("relationship_targets"):
            for rel in item["relationship_targets"]:
                rel_type = rel.get("type") or ""
                if any(token in rel_type for token in ("oleObject", "chart", "diagram")):
                    reasons.append(f"complex relationship type: {rel_type}")
        if reasons:
            risky.append(
                {
                    "candidate_id": item["candidate_id"],
                    "role": item["role"],
                    "block_ref": item["block_ref"],
                    "body_child_index": item["body_child_index"],
                    "text_preview": item["text_preview"],
                    "reasons": sorted(set(reasons)),
                    "safe_default": "copy_visible_anchor_and_flag_for_part_merge_policy",
                }
            )
    notes = inv.notes_comments or {}
    for key in ("footnotes", "endnotes", "comments"):
        part = notes.get(key) or {}
        if part.get("present"):
            risky.append(
                {
                    "candidate_id": f"part-{key}",
                    "role": key,
                    "block_ref": None,
                    "body_child_index": None,
                    "text_preview": part.get("text_preview"),
                    "reasons": [f"{key} part present"],
                    "safe_default": "requires_part_merge_policy",
                }
            )
    return risky


def _list_numbering_summary(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    numbered = [
        item
        for item in candidates
        if (item.get("numbering_summary") or {}).get("num_id") is not None
        and item.get("role") not in {"toc", "toc_entry", "section_properties"}
        and not _heading_level(str(item.get("role") or ""))
    ]
    role_counts: dict[str, int] = {}
    num_ids: list[str] = []
    levels: list[str] = []
    for item in numbered:
        role = str(item.get("role") or "unknown")
        role_counts[role] = role_counts.get(role, 0) + 1
        numbering = item.get("numbering_summary") or {}
        num_id = str(numbering.get("num_id"))
        ilvl = str(numbering.get("ilvl")) if numbering.get("ilvl") is not None else None
        if num_id not in num_ids:
            num_ids.append(num_id)
        if ilvl is not None and ilvl not in levels:
            levels.append(ilvl)
    return {
        "status": "PASS" if not numbered else "REQUIRES_NUMBERING_PART_MERGE",
        "paragraph_count": len(numbered),
        "num_ids": num_ids,
        "levels": levels,
        "role_counts": role_counts,
        "sample_items": [
            {
                "candidate_id": item.get("candidate_id"),
                "role": item.get("role"),
                "block_ref": item.get("block_ref"),
                "numbering": item.get("numbering_summary") or {},
            }
            for item in numbered[:20]
        ],
    }


def _caption_reference_policy(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    figure_captions = [_caption_label_entry(item, "figure") for item in candidates if item.get("role") == "figure_caption"]
    table_captions = [_caption_label_entry(item, "table") for item in candidates if item.get("role") == "table_caption"]
    figure_captions = [item for item in figure_captions if item is not None]
    table_captions = [item for item in table_captions if item is not None]
    figure_labels = sorted({str(item["label"]) for item in figure_captions})
    table_labels = sorted({str(item["label"]) for item in table_captions})
    figure_label_tokens = {_caption_label_tokens(label): label for label in figure_labels}
    table_label_tokens = {_caption_label_tokens(label): label for label in table_labels}
    figure_reference_items: list[dict[str, Any]] = []
    table_reference_items: list[dict[str, Any]] = []
    for item in candidates:
        if not _caption_reference_scan_role(item):
            continue
        text = str(item.get("text_preview") or "")
        figure_reference_items.extend(_caption_reference_entries(item, "figure", text))
        table_reference_items.extend(_caption_reference_entries(item, "table", text))
    figure_reference_labels = sorted({str(item["label"]) for item in figure_reference_items})
    table_reference_labels = sorted({str(item["label"]) for item in table_reference_items})
    unresolved_figures = [label for label in figure_reference_labels if not _caption_label_has_match(label, figure_label_tokens)]
    unresolved_tables = [label for label in table_reference_labels if not _caption_label_has_match(label, table_label_tokens)]
    seq_caption_items = [
        {
            "candidate_id": item.get("candidate_id"),
            "role": item.get("role"),
            "block_ref": item.get("block_ref"),
            "label": (_caption_label_entry(item, "figure") or _caption_label_entry(item, "table") or {}).get("label"),
            "field_sequence_count": int((item.get("anchor_summary") or {}).get("field_sequence_count") or 0),
            "field_sequence_instructions": (item.get("anchor_summary") or {}).get("field_sequence_instructions") or [],
        }
        for item in candidates
        if item.get("role") in {"figure_caption", "table_caption"} and _has_caption_sequence_field(item)
        ]
    unresolved_count = len(unresolved_figures) + len(unresolved_tables)
    status = "PASS" if unresolved_count == 0 else "WARNING"
    return {
        "status": status,
        "figure_caption_label_count": len(figure_labels),
        "table_caption_label_count": len(table_labels),
        "body_figure_reference_count": len(figure_reference_items),
        "body_table_reference_count": len(table_reference_items),
        "body_figure_reference_label_count": len(figure_reference_labels),
        "body_table_reference_label_count": len(table_reference_labels),
        "caption_sequence_field_count": sum(int(item.get("field_sequence_count") or 0) for item in seq_caption_items),
        "caption_sequence_paragraph_count": len(seq_caption_items),
        "unresolved_caption_reference_count": unresolved_count,
        "figure_caption_labels": figure_labels[:200],
        "table_caption_labels": table_labels[:200],
        "body_figure_reference_labels": figure_reference_labels[:200],
        "body_table_reference_labels": table_reference_labels[:200],
        "unresolved_figure_reference_labels": unresolved_figures[:200],
        "unresolved_table_reference_labels": unresolved_tables[:200],
        "caption_items": (figure_captions + table_captions)[:200],
        "body_reference_items": (figure_reference_items + table_reference_items)[:200],
        "caption_sequence_items": seq_caption_items[:200],
    }


def _caption_reference_scan_role(item: dict[str, Any]) -> bool:
    role = item.get("role")
    if role in {"body_paragraph", "figure_caption", "table_caption", "reference_item"}:
        return True
    return False


def _caption_label_entry(item: dict[str, Any], kind: str) -> dict[str, Any] | None:
    label = _first_caption_label(str(item.get("text_preview") or ""), kind)
    if not label:
        return None
    return {
        "label": label,
        "candidate_id": item.get("candidate_id"),
        "role": item.get("role"),
        "block_ref": item.get("block_ref"),
        "heading_path": [node.get("title") for node in item.get("heading_path") or [] if node.get("title")],
        "text_preview": item.get("text_preview"),
    }


def _caption_reference_entries(item: dict[str, Any], kind: str, text: str) -> list[dict[str, Any]]:
    labels = _caption_labels(text, kind)
    caption_label = _first_caption_label(text, kind) if item.get("role") in {"figure_caption", "table_caption"} else None
    entries: list[dict[str, Any]] = []
    for label in labels:
        if caption_label and label == caption_label:
            continue
        entries.append(
            {
                "label": label,
                "candidate_id": item.get("candidate_id"),
                "role": item.get("role"),
                "block_ref": item.get("block_ref"),
                "heading_path": [node.get("title") for node in item.get("heading_path") or [] if node.get("title")],
                "text_preview": item.get("text_preview"),
            }
        )
    return entries


def _caption_labels(text: str, kind: str) -> list[str]:
    pattern = (
        r"(?:图|Figure)\s*[0-9]+(?:[-.][0-9]+)*"
        if kind == "figure"
        else r"(?:表|Table)\s*[0-9]+(?:[-.][0-9]+)*"
    )
    labels: list[str] = []
    for match in re.finditer(pattern, text or "", re.I):
        label = _normalize_caption_label(match.group(0))
        if label and label not in labels:
            labels.append(label)
    return labels


def _first_caption_label(text: str, kind: str) -> str | None:
    labels = _caption_labels(text, kind)
    return labels[0] if labels else None


def _caption_label_tokens(value: str) -> tuple[str, tuple[int, ...]] | None:
    compact = re.sub(r"\s+", "", value or "")
    match = re.match(r"^(图|表|Figure|Table)([0-9]+(?:[.-][0-9]+)*)$", compact, re.I)
    if not match:
        return None
    prefix = match.group(1)
    prefix = prefix if prefix in {"图", "表"} else prefix.lower()
    parts = tuple(int(part) for part in re.split(r"[.-]", match.group(2)) if part != "")
    return prefix, parts


def _caption_label_has_match(reference_label: str, caption_tokens: dict[tuple[str, tuple[int, ...]] | None, str]) -> bool:
    ref_tokens = _caption_label_tokens(reference_label)
    if ref_tokens is None:
        return False
    if ref_tokens in caption_tokens:
        return True
    ref_prefix, ref_parts = ref_tokens
    for tokens in caption_tokens:
        if tokens is None:
            continue
        prefix, parts = tokens
        if prefix != ref_prefix or len(parts) < len(ref_parts):
            continue
        if parts[: len(ref_parts)] == ref_parts:
            return True
    return False


def _normalize_caption_label(value: str) -> str:
    text = re.sub(r"\s+", "", value or "")
    text = re.sub(r"^figure", "Figure", text, flags=re.I)
    text = re.sub(r"^table", "Table", text, flags=re.I)
    return text


def _has_caption_sequence_field(item: dict[str, Any]) -> bool:
    summary = item.get("anchor_summary") or {}
    if int(summary.get("field_sequence_count") or 0) > 0:
        return True
    instructions = " ".join(str(value or "") for value in item.get("field_instructions") or [])
    return bool(re.search(r"\bSEQ\b", instructions, re.I))


def _is_toc_like_anchor_candidate(item: dict[str, Any]) -> bool:
    role = item.get("role")
    text = str(item.get("text_preview") or "").strip()
    anchor_summary = item.get("anchor_summary") or {}
    bookmark_names = [str(value or "") for value in anchor_summary.get("bookmark_names") or []]
    if bookmark_names and all(value.startswith("_Toc") for value in bookmark_names):
        return True
    if role in {"toc", "toc_entry"}:
        return True
    field_instr = " ".join(str(value or "") for value in item.get("field_instructions") or [])
    if re.search(r"\bTOC\b", field_instr, re.I):
        return True
    if field_instr and _field_instructions_are_toc_links(field_instr):
        return True
    return bool(_looks_like_toc_entry(text))


def _field_instructions_are_toc_links(value: str) -> bool:
    instructions = re.findall(r"\b(?:HYPERLINK\s+\\l|PAGEREF)\s+\"?(_Toc[\w-]+)\"?", value or "", re.I)
    if not instructions:
        return False
    field_tokens = re.findall(r"\b(?:HYPERLINK|PAGEREF|REF|NOTEREF)\b", value or "", re.I)
    return len(instructions) == len(field_tokens)


def _risky_object_policy(risky_objects: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    reason_counts: dict[str, int] = {}
    for item in risky_objects:
        role = str(item.get("role") or "unknown")
        counts[role] = counts.get(role, 0) + 1
        for reason in item.get("reasons") or []:
            reason_text = str(reason)
            reason_counts[reason_text] = reason_counts.get(reason_text, 0) + 1
    status = "PASS"
    action = "none_required"
    if risky_objects:
        status = "WARNING"
        action = "conservative_visible_anchor_only_requires_manual_or_future_part_merge"
    return {
        "status": status,
        "action": action,
        "counts": counts,
        "reason_counts": reason_counts,
        "item_count": len(risky_objects),
        "policy": (
            "Phase110 copies normal visible text/table/figure/math anchors when safe, "
            "but footnote/endnote/comment parts and complex relationship families are not silently merged until deterministic part-merge rules exist."
        ),
        "sample_items": [
            {
                "candidate_id": item.get("candidate_id"),
                "role": item.get("role"),
                "reasons": item.get("reasons"),
                "safe_default": item.get("safe_default"),
            }
            for item in risky_objects[:10]
        ],
    }


def _unassigned_blocks(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        _content_ref(item)
        for item in candidates
        if not item.get("chapter") and item["role"] not in {"abstract_heading", "keywords", "toc", "reference_heading", "reference_item", "section_properties"}
    ][:100]


def _confidence(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    if not candidates:
        return {"average": 0.0, "low_confidence": []}
    low = [
        {
            "candidate_id": item["candidate_id"],
            "role": item["role"],
            "confidence": item["confidence"],
            "text_preview": item["text_preview"],
            "suggested_ai_task": "classify_boundary_or_role",
        }
        for item in candidates
        if item.get("confidence", 0) < 0.75
    ]
    return {
        "average": round(sum(float(item.get("confidence", 0)) for item in candidates) / len(candidates), 4),
        "low_confidence_count": len(low),
        "low_confidence": low[:200],
    }


def _candidate_summary(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    role_counts: dict[str, int] = {}
    for item in candidates:
        role_counts[item["role"]] = role_counts.get(item["role"], 0) + 1
    return {
        "candidate_count": len(candidates),
        "role_counts": role_counts,
        "low_confidence_count": sum(1 for item in candidates if item.get("confidence", 0) < 0.75),
    }
