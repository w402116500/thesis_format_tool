"""Thesis DOCX structure analyzer.

Phase 5 provides deterministic paragraph-level structure recognition. Later
phases can augment low-confidence cases with the Agent planner.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from tools.core.template_profile import NS, W_NS, _attr, _child_val, _read_xml
from tools.db.repositories import sha256_file

MATH_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
IMAGE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
HEADER_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/header"
FOOTER_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer"


@dataclass(frozen=True)
class ParagraphStructure:
    index: int
    text: str
    text_preview: str
    text_hash: str
    style_id: str | None
    detected_role: str
    confidence: float
    reason: str
    section_index: int = 0
    body_child_index: int | None = None


@dataclass(frozen=True)
class ObjectStructure:
    index: int
    object_type: str
    anchor_paragraph_index: int | None
    caption_paragraph_index: int | None
    text_preview: str
    text_hash: str
    detected_role: str
    confidence: float
    reason: str
    section_index: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ThesisStructure:
    schema_version: int
    thesis_path: str
    thesis_hash: str | None
    paragraphs: list[ParagraphStructure] = field(default_factory=list)
    objects: list[ObjectStructure] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["paragraphs"] = [asdict(p) for p in self.paragraphs]
        data["objects"] = [asdict(o) for o in self.objects]
        return data

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ThesisStructure":
        if data.get("schema_version") != 1:
            raise ValueError("unsupported thesis structure schema_version")
        paragraphs = [ParagraphStructure(**dict(item)) for item in data.get("paragraphs", [])]
        objects = [ObjectStructure(**dict(item)) for item in data.get("objects", [])]
        return cls(
            schema_version=int(data["schema_version"]),
            thesis_path=str(data["thesis_path"]),
            thesis_hash=data.get("thesis_hash"),
            paragraphs=paragraphs,
            objects=objects,
            summary=dict(data.get("summary") or {}),
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "ThesisStructure":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class ThesisAnalyzer:
    def analyze(self, thesis_docx: str | Path, out_json: str | Path | None = None) -> ThesisStructure:
        thesis_path = Path(thesis_docx)
        if not thesis_path.is_file():
            raise FileNotFoundError(f"Thesis DOCX not found: {thesis_path}")
        if thesis_path.suffix.lower() != ".docx":
            raise ValueError("Thesis file must be .docx")

        with zipfile.ZipFile(thesis_path) as zf:
            document_xml = _read_xml(zf, "word/document.xml")
            styles_xml = _read_xml(zf, "word/styles.xml", required=False)
            rel_targets, image_parts = _document_relationship_maps(zf)
            header_footer_objects = self._extract_header_footer_objects(zf)
        style_outline = self._style_outline_map(styles_xml) if styles_xml else {}
        paragraphs, objects = self._extract_structure(document_xml, style_outline, rel_targets=rel_targets, image_parts=image_parts)
        objects.extend(header_footer_objects)
        role_counts: dict[str, int] = {}
        for paragraph in paragraphs:
            role_counts[paragraph.detected_role] = role_counts.get(paragraph.detected_role, 0) + 1
        object_counts: dict[str, int] = {}
        for obj in objects:
            object_counts[obj.object_type] = object_counts.get(obj.object_type, 0) + 1
        structure = ThesisStructure(
            schema_version=1,
            thesis_path=str(thesis_path),
            thesis_hash=sha256_file(thesis_path),
            paragraphs=paragraphs,
            objects=objects,
            summary={
                "paragraph_count": len(paragraphs),
                "object_count": len(objects),
                "role_counts": role_counts,
                "object_counts": object_counts,
            },
        )
        if out_json:
            structure.write_json(out_json)
        return structure

    def _style_outline_map(self, styles_xml: bytes) -> dict[str, int]:
        root = ET.fromstring(styles_xml)
        mapping: dict[str, int] = {}
        for style in root.findall("w:style", NS):
            style_id = _attr(style, "styleId")
            p_pr = style.find("w:pPr", NS)
            outline = _child_val(p_pr, "outlineLvl")
            if style_id is not None and outline is not None:
                try:
                    mapping[style_id] = int(outline)
                except ValueError:
                    pass
        return mapping

    def _extract_structure(
        self,
        document_xml: bytes,
        style_outline: dict[str, int],
        *,
        rel_targets: dict[str, str] | None = None,
        image_parts: set[str] | None = None,
    ) -> tuple[list[ParagraphStructure], list[ObjectStructure]]:
        root = ET.fromstring(document_xml)
        body = root.find("w:body", NS)
        if body is None:
            return [], []
        paragraphs: list[ParagraphStructure] = []
        objects: list[ObjectStructure] = []
        section_index = 0
        in_references = False
        pending_figures: list[int] = []
        pending_tables: list[int] = []
        rel_targets = rel_targets or {}
        image_parts = image_parts or set()
        for child in list(body):
            if child.tag == f"{{{W_NS}}}p":
                text = _paragraph_text(child)
                has_drawing = _paragraph_has_drawing(child)
                has_equation = _paragraph_has_equation(child)
                if not text.strip():
                    if has_drawing:
                        drawing_rels = _drawing_relationship_ids(child)
                        drawing_parts = _relationship_parts(drawing_rels, rel_targets, allowed_parts=image_parts)
                        objects.append(
                            ObjectStructure(
                                index=len(objects),
                                object_type="figure",
                                anchor_paragraph_index=len(paragraphs),
                                caption_paragraph_index=None,
                                text_preview="图对象（未绑定图题）",
                                text_hash=_text_hash("figure:" + ",".join(drawing_parts)),
                                detected_role="figure",
                                confidence=0.6,
                                reason="段落包含 drawing 对象",
                                section_index=section_index,
                                metadata={
                                    "body_child_index": _body_child_index(body, child),
                                    "relationship_ids": drawing_rels,
                                    "package_part_refs": drawing_parts,
                                },
                            )
                        )
                        pending_figures.append(len(objects) - 1)
                    if has_equation:
                        equation_text = _paragraph_text(child) or "公式对象"
                        objects.append(
                            ObjectStructure(
                                index=len(objects),
                                object_type="equation",
                                anchor_paragraph_index=len(paragraphs),
                                caption_paragraph_index=None,
                                text_preview=_preview(equation_text),
                                text_hash=_text_hash(equation_text),
                                detected_role="equation",
                                confidence=0.75,
                                reason="段落包含 Office Math 对象",
                                section_index=section_index,
                                metadata={"body_child_index": _body_child_index(body, child)},
                            )
                        )
                    if child.find("w:pPr/w:sectPr", NS) is not None:
                        section_index += 1
                    continue
                style_id = _paragraph_style(child)
                role, confidence, reason = self._detect_role(text, style_id, style_outline, in_references)
                if role == "reference_heading":
                    in_references = True
                elif in_references and role == "body":
                    role, confidence, reason = "reference_item", 0.72, "位于参考文献标题之后"
                paragraph_index = len(paragraphs)
                paragraphs.append(
                    ParagraphStructure(
                        index=paragraph_index,
                        text=text,
                        text_preview=_preview(text),
                        text_hash=_text_hash(text),
                        style_id=style_id,
                        detected_role=role,
                        confidence=confidence,
                        reason=reason,
                        section_index=section_index,
                        body_child_index=_body_child_index(body, child),
                    )
                )
                if has_equation:
                    objects.append(
                        ObjectStructure(
                            index=len(objects),
                            object_type="equation",
                            anchor_paragraph_index=paragraph_index,
                            caption_paragraph_index=None,
                            text_preview=_preview(text),
                            text_hash=_text_hash(text),
                            detected_role="equation",
                            confidence=0.75,
                            reason="段落文本包含 Office Math 对象",
                            section_index=section_index,
                            metadata={"body_child_index": _body_child_index(body, child)},
                        )
                    )
                if role == "figure_caption":
                    bound_anchor = None
                    bound = False
                    if pending_figures:
                        pending_index = pending_figures.pop()
                        pending_object = objects[pending_index]
                        objects[pending_index] = _bind_caption(pending_object, paragraph_index, text, confidence)
                        bound_anchor = pending_object.anchor_paragraph_index
                        bound = True
                    objects.append(
                        ObjectStructure(
                            index=len(objects),
                            object_type="figure",
                            anchor_paragraph_index=bound_anchor,
                            caption_paragraph_index=paragraph_index,
                            text_preview=_preview(text),
                            text_hash=_text_hash(text),
                            detected_role="figure",
                            confidence=confidence,
                            reason="图题绑定到图对象" if bound else "图题未找到相邻图对象",
                            section_index=section_index,
                            metadata={"caption_text": text, "caption_block": True},
                        )
                    )
                elif role == "table_caption":
                    bound_anchor = None
                    bound = False
                    if pending_tables:
                        pending_index = pending_tables.pop()
                        pending_object = objects[pending_index]
                        objects[pending_index] = _bind_caption(pending_object, paragraph_index, text, confidence)
                        bound_anchor = pending_object.anchor_paragraph_index
                        bound = True
                    objects.append(
                        ObjectStructure(
                            index=len(objects),
                            object_type="table",
                            anchor_paragraph_index=bound_anchor,
                            caption_paragraph_index=paragraph_index,
                            text_preview=_preview(text),
                            text_hash=_text_hash(text),
                            detected_role="table",
                            confidence=confidence,
                            reason="表题绑定到表格对象" if bound else "表题未找到相邻表格对象",
                            section_index=section_index,
                            metadata={"caption_text": text, "caption_block": True},
                        )
                    )
            elif child.tag == f"{{{W_NS}}}tbl":
                table_text = _paragraph_text(child)
                objects.append(
                    ObjectStructure(
                        index=len(objects),
                        object_type="table",
                        anchor_paragraph_index=len(paragraphs),
                        caption_paragraph_index=None,
                        text_preview=_preview(table_text) or "表格对象（未绑定表题）",
                        text_hash=_text_hash(table_text or "table"),
                        detected_role="table",
                        confidence=0.7,
                        reason="检测到 w:tbl 表格对象",
                        section_index=section_index,
                        metadata={"body_child_index": _body_child_index(body, child)},
                    )
                )
                pending_tables.append(len(objects) - 1)
        return paragraphs, objects

    def _extract_header_footer_objects(self, zf: zipfile.ZipFile) -> list[ObjectStructure]:
        try:
            rels_xml = zf.read("word/_rels/document.xml.rels")
        except KeyError:
            return []
        root = ET.fromstring(rels_xml)
        objects: list[ObjectStructure] = []
        for rel in root.findall(f"{{{REL_NS}}}Relationship"):
            rel_type = rel.attrib.get("Type")
            if rel_type not in {HEADER_REL, FOOTER_REL}:
                continue
            target = rel.attrib.get("Target")
            if not target:
                continue
            part_name = "word/" + target.lstrip("/")
            xml = _read_xml(zf, part_name, required=False)
            if xml is None:
                continue
            text = _part_text(xml)
            object_type = "header_footer"
            detected_role = "header_footer"
            label = "页眉" if rel_type == HEADER_REL else "页脚"
            preview = _preview(text) if text else f"{label}对象"
            objects.append(
                ObjectStructure(
                    index=len(objects),
                    object_type=object_type,
                    anchor_paragraph_index=None,
                    caption_paragraph_index=None,
                    text_preview=preview,
                    text_hash=_text_hash(text or f"{label}:{target}"),
                    detected_role=detected_role,
                    confidence=0.8,
                    reason=f"检测到{label}部件 {target}",
                    section_index=0,
                )
            )
        return objects

    def _detect_role(
        self,
        text: str,
        style_id: str | None,
        style_outline: dict[str, int],
        in_references: bool,
    ) -> tuple[str, float, str]:
        normalized = text.strip()
        style_token = (style_id or "").lower().replace(" ", "")
        if style_id in style_outline:
            level = style_outline[style_id] + 1
            if 1 <= level <= 6:
                return f"heading_{level}", 0.96, f"样式 {style_id} 具有 outline level {style_outline[style_id]}"
        if re.search(r"heading1|标题1", style_token):
            return "heading_1", 0.93, f"样式 {style_id} 匹配一级标题"
        if re.search(r"heading2|标题2", style_token):
            return "heading_2", 0.93, f"样式 {style_id} 匹配二级标题"
        if re.search(r"heading3|标题3", style_token):
            return "heading_3", 0.93, f"样式 {style_id} 匹配三级标题"
        if re.match(r"^(第\s*[一二三四五六七八九十百千万0-9]+\s*[章节]|Chapter\s+\d+)", normalized, re.I):
            return "heading_1", 0.9, "文本匹配章标题模式"
        if re.match(r"^\d+(\.\d+){0,2}\s+\S+", normalized):
            level = min(normalized.split()[0].count(".") + 1, 3)
            return f"heading_{level}", 0.86, "文本匹配数字编号标题模式"
        if re.match(r"^(图|Figure)\s*\d+([-.]\d+)*", normalized, re.I):
            return "figure_caption", 0.9, "文本匹配图题模式"
        if re.match(r"^(表|Table)\s*\d+([-.]\d+)*", normalized, re.I):
            return "table_caption", 0.9, "文本匹配表题模式"
        if normalized in {"参考文献", "References", "REFERENCES"}:
            return "reference_heading", 0.95, "文本匹配参考文献标题"
        if in_references or re.match(r"^\[?\d+\]?\s*[.、]", normalized):
            return "reference_item", 0.78, "文本匹配参考文献条目模式"
        if normalized in {"摘要", "中文摘要"}:
            return "abstract_heading", 0.88, "文本匹配摘要标题"
        if normalized.lower() in {"abstract", "英文摘要"}:
            return "abstract_heading", 0.88, "文本匹配英文摘要标题"
        if normalized in {"目录", "目 录", "Table of Contents"}:
            return "toc_heading", 0.88, "文本匹配目录标题"
        return "body", 0.7, "默认识别为正文"


def _paragraph_style(p: ET.Element) -> str | None:
    p_style = p.find("w:pPr/w:pStyle", NS)
    return _attr(p_style, "val")


def _paragraph_has_drawing(p: ET.Element) -> bool:
    return p.find(".//w:drawing", NS) is not None or p.find(".//w:pict", NS) is not None


def _paragraph_has_equation(p: ET.Element) -> bool:
    return p.find(f".//{{{MATH_NS}}}oMath", NS) is not None or p.find(f".//{{{MATH_NS}}}oMathPara", NS) is not None


def _paragraph_text(p: ET.Element) -> str:
    parts: list[str] = []
    for node in p.iter():
        if node.tag == f"{{{W_NS}}}t" and node.text:
            parts.append(node.text)
        elif node.tag == f"{{{W_NS}}}tab":
            parts.append("\t")
        elif node.tag == f"{{{W_NS}}}br":
            parts.append("\n")
    return "".join(parts).strip()


def _part_text(xml: bytes) -> str:
    root = ET.fromstring(xml)
    parts: list[str] = []
    for node in root.iter():
        if node.tag == f"{{{W_NS}}}t" and node.text:
            parts.append(node.text)
        elif node.tag == f"{{{MATH_NS}}}t" and node.text:
            parts.append(node.text)
    return "".join(parts).strip()


def _preview(text: str, limit: int = 80) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


def _text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _document_relationship_maps(zf: zipfile.ZipFile) -> tuple[dict[str, str], set[str]]:
    try:
        rels_xml = zf.read("word/_rels/document.xml.rels")
    except KeyError:
        return {}, set()
    root = ET.fromstring(rels_xml)
    rel_targets: dict[str, str] = {}
    image_parts: set[str] = set()
    for rel in root.findall(f"{{{REL_NS}}}Relationship"):
        rel_id = rel.attrib.get("Id")
        target = rel.attrib.get("Target")
        rel_type = rel.attrib.get("Type")
        if not rel_id or not target:
            continue
        part = _normalize_word_part(target)
        rel_targets[rel_id] = part
        if rel_type == IMAGE_REL:
            image_parts.add(part)
    return rel_targets, image_parts


def _normalize_word_part(target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    if target.startswith("word/"):
        return target
    return "word/" + target.lstrip("/")


def _drawing_relationship_ids(p: ET.Element) -> list[str]:
    ids: list[str] = []
    rel_attrs = {
        f"{{{R_NS}}}embed",
        f"{{{R_NS}}}link",
        f"{{{R_NS}}}id",
    }
    for node in p.iter():
        for attr_name, value in node.attrib.items():
            if attr_name in rel_attrs and value and value not in ids:
                ids.append(value)
    return ids


def _relationship_parts(rel_ids: list[str], rel_targets: dict[str, str], *, allowed_parts: set[str]) -> list[str]:
    parts: list[str] = []
    for rel_id in rel_ids:
        part = rel_targets.get(rel_id)
        if not part:
            continue
        if allowed_parts and part not in allowed_parts:
            continue
        if part not in parts:
            parts.append(part)
    return parts


def _body_child_index(body: ET.Element, child: ET.Element) -> int | None:
    for index, item in enumerate(list(body)):
        if item is child:
            return index
    return None


def _bind_caption(obj: ObjectStructure, caption_index: int, caption_text: str, confidence: float) -> ObjectStructure:
    metadata = dict(obj.metadata)
    metadata["caption_paragraph_index"] = caption_index
    metadata["caption_text"] = caption_text
    metadata["caption_bound"] = True
    return ObjectStructure(
        index=obj.index,
        object_type=obj.object_type,
        anchor_paragraph_index=obj.anchor_paragraph_index,
        caption_paragraph_index=caption_index,
        text_preview=_preview(caption_text) if caption_text else obj.text_preview,
        text_hash=_text_hash(f"{obj.text_hash}:{caption_text}"),
        detected_role=obj.detected_role,
        confidence=max(obj.confidence, confidence),
        reason=("图题绑定到图对象" if obj.object_type == "figure" else "表题绑定到表格对象"),
        section_index=obj.section_index,
        metadata=metadata,
    )
