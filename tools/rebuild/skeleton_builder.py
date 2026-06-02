"""Phase 110 template skeleton builder.

The builder copies a reference template DOCX, keeps package-level formatting
assets intact, and rewrites only ``word/document.xml`` into a placeholder
skeleton.  The skeleton is intentionally conservative: it preserves template
styles, relationships, sections, header/footer/page rules, and cover/front
matter structure while removing replaceable example body text.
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

from tools.core.ooxml_package import OoxmlPackage
from tools.db.repositories import sha256_file

from .openxml_inventory import NS, W_NS, OpenXmlInventory

TEMPLATE_SKELETON_MAP_SCHEMA_VERSION = "template_skeleton_map.v1"


ET.register_namespace("w", W_NS)
ET.register_namespace("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships")
ET.register_namespace("mc", "http://schemas.openxmlformats.org/markup-compatibility/2006")
_KNOWN_IGNORABLE_NAMESPACES = {
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
    "w16": "http://schemas.microsoft.com/office/word/2018/wordml",
    "w16cex": "http://schemas.microsoft.com/office/word/2018/wordml/cex",
    "w16cid": "http://schemas.microsoft.com/office/word/2016/wordml/cid",
    "w16du": "http://schemas.microsoft.com/office/word/2023/wordml/word16du",
    "w16sdtdh": "http://schemas.microsoft.com/office/word/2020/wordml/sdtdatahash",
    "w16se": "http://schemas.microsoft.com/office/word/2015/wordml/symex",
    "w16sdtfl": "http://schemas.microsoft.com/office/word/2024/wordml/sdtformatlock",
    "wp14": "http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing",
}
for _prefix, _uri in _KNOWN_IGNORABLE_NAMESPACES.items():
    ET.register_namespace(_prefix, _uri)


@dataclass(frozen=True)
class TemplateSkeletonMap:
    schema_version: str
    template_document_id: str
    template_path: str
    template_hash: str | None
    skeleton_path: str
    skeleton_hash: str | None
    slots: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TemplateSkeletonMap":
        if data.get("schema_version") != TEMPLATE_SKELETON_MAP_SCHEMA_VERSION:
            raise ValueError("unsupported template skeleton map schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "TemplateSkeletonMap":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class TemplateSkeletonBuilder:
    """Generate a DOCX skeleton from a reference template."""

    def build(
        self,
        *,
        template_docx: str | Path,
        output_docx: str | Path,
        template_profile: dict[str, Any] | str | Path | None = None,
        template_document_id: str = "template",
        out_map: str | Path | None = None,
        validate_output: bool = True,
    ) -> TemplateSkeletonMap:
        template_path = Path(template_docx)
        output_path = Path(output_docx)
        if not template_path.is_file():
            raise FileNotFoundError(f"Template DOCX not found: {template_path}")
        if output_path.resolve() == template_path.resolve():
            raise ValueError("output_docx must not overwrite template_docx")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        profile = _read_json_artifact(template_profile)
        with zipfile.ZipFile(template_path, "r") as src:
            document_xml = src.read("word/document.xml")
            skeleton_xml, slots, rewrite_summary = _rewrite_document_to_skeleton(document_xml, profile)
            with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
                for info in src.infolist():
                    data = skeleton_xml if info.filename == "word/document.xml" else src.read(info.filename)
                    dst.writestr(info, data)
        validation_summary: dict[str, Any] = {"requested": validate_output, "ok": None}
        if validate_output:
            result = OoxmlPackage().validate(output_path, original_docx=template_path)
            validation_summary = {
                "requested": True,
                "ok": result.ok,
                "returncode": result.returncode,
                "message": result.message[:500],
            }
            if not result.ok:
                raise ValueError(f"template skeleton validation failed: {result.message[:500]}")
        skeleton_map = TemplateSkeletonMap(
            schema_version=TEMPLATE_SKELETON_MAP_SCHEMA_VERSION,
            template_document_id=template_document_id,
            template_path=str(template_path),
            template_hash=sha256_file(template_path),
            skeleton_path=str(output_path),
            skeleton_hash=sha256_file(output_path),
            slots=slots,
            summary={
                **rewrite_summary,
                "validation": validation_summary,
                "template_profile_schema": profile.get("schema_version") if profile else None,
                "template_hash_preserved": sha256_file(template_path) is not None,
            },
        )
        if out_map:
            skeleton_map.write_json(out_map)
        return skeleton_map


def _read_json_artifact(value: dict[str, Any] | str | Path | None) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    return json.loads(Path(value).read_text(encoding="utf-8"))


def _rewrite_document_to_skeleton(document_xml: bytes, profile: dict[str, Any]) -> tuple[bytes, list[dict[str, Any]], dict[str, Any]]:
    root = ET.fromstring(document_xml)
    body = root.find("w:body", NS)
    if body is None:
        raise ValueError("Template document.xml does not contain w:body")
    original_children = list(body)
    tail_sect_pr = None
    body_children = []
    for child in original_children:
        if child.tag == _qn("sectPr"):
            tail_sect_pr = _clone(child)
        else:
            body_children.append(child)
    cover_blocks = _template_cover_blocks(profile, body_children)
    if not cover_blocks:
        cover_blocks = [_placeholder_paragraph("【封面字段由源论文语义模型填充】", style_id=_first_role_style(profile, "body"))]
    front_matter = [
        _placeholder_paragraph("摘 要", style_id=_first_role_style(profile, "abstract") or _first_role_style(profile, "heading_1")),
        _placeholder_paragraph("【中文摘要内容】", style_id=_first_role_style(profile, "body")),
        _placeholder_paragraph("关键词：【关键词】", style_id=_first_role_style(profile, "keywords") or _first_role_style(profile, "body")),
        _toc_heading_paragraph(style_id=_first_role_style(profile, "toc") or _first_role_style(profile, "heading_1")),
        _toc_field_paragraph(),
    ]
    body_placeholder = [
        _placeholder_paragraph("【正文内容由 source_semantic_model 填充】", style_id=_first_role_style(profile, "body")),
    ]
    refs_placeholder = [
        _placeholder_paragraph("参考文献", style_id=_first_role_style(profile, "references") or _first_role_style(profile, "heading_1")),
        _placeholder_paragraph("【参考文献条目】", style_id=_first_role_style(profile, "body")),
    ]
    for child in original_children:
        body.remove(child)
    new_children = cover_blocks + front_matter + body_placeholder + refs_placeholder
    for child in new_children:
        body.append(child)
    if tail_sect_pr is not None:
        body.append(tail_sect_pr)
    slots = [
        _slot("skeleton-cover", "cover", 0, len(cover_blocks) - 1, cover_blocks),
        _slot("skeleton-abstract", "abstract", len(cover_blocks), len(cover_blocks) + 2, front_matter[:3]),
        _slot("skeleton-toc", "toc", len(cover_blocks) + 3, len(cover_blocks) + 4, front_matter[3:]),
        _slot("skeleton-body", "body", len(cover_blocks) + len(front_matter), len(cover_blocks) + len(front_matter), body_placeholder),
        _slot("skeleton-references", "references", len(cover_blocks) + len(front_matter) + 1, len(new_children) - 1, refs_placeholder),
        {
            "slot_id": "skeleton-section-rules",
            "slot_type": "page_rules",
            "body_child_range": None,
            "block_refs": [],
            "style_ids": [],
            "section_indices": [section.get("section_index") for section in profile.get("sections", [])],
            "preserves_template_structure": True,
            "evidence": ["section properties copied from template document.xml"],
        },
    ]
    _ensure_ignorable_namespace_declarations(root)
    xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return _with_standalone_xml_declaration(xml), slots, {
        "original_body_child_count": len(original_children),
        "skeleton_body_child_count": len(new_children) + (1 if tail_sect_pr is not None else 0),
        "placeholder_count": len(new_children),
        "tail_section_preserved": tail_sect_pr is not None,
        "source": "template_document_xml",
    }


def _slot(slot_id: str, slot_type: str, start: int, end: int, elements: list[ET.Element]) -> dict[str, Any]:
    return {
        "slot_id": slot_id,
        "slot_type": slot_type,
        "body_child_range": [start, end],
        "block_refs": [f"body:{idx}" for idx in range(start, end + 1)],
        "style_ids": sorted({_paragraph_style(elem) for elem in elements if _paragraph_style(elem)}),
        "section_indices": [],
        "preserves_template_structure": True,
        "text_hash": _text_hash(" ".join(_element_text(elem) for elem in elements)),
    }


def _template_cover_blocks(profile: dict[str, Any], body_children: list[ET.Element]) -> list[ET.Element]:
    for slot in profile.get("slots") or []:
        if slot.get("slot_type") != "cover":
            continue
        span = slot.get("body_child_range")
        if not isinstance(span, list) or len(span) != 2:
            continue
        try:
            start, end = int(span[0]), int(span[1])
        except (TypeError, ValueError):
            continue
        if start < 0 or end < start:
            continue
        return [_clone(child) for child in body_children[start : min(end + 1, len(body_children))]]
    return []


def _first_role_style(profile: dict[str, Any], role: str) -> str | None:
    style_roles = profile.get("style_roles") or {}
    aliases = {
        "abstract": ["abstract", "heading_1", "body"],
        "keywords": ["keywords", "body"],
        "toc": ["toc", "heading_1", "body"],
        "references": ["references", "heading_1", "body"],
        "body": ["body"],
        "heading_1": ["heading_1"],
    }
    for key in aliases.get(role, [role]):
        value = style_roles.get(key)
        if value:
            return value
    return None


def _placeholder_paragraph(text: str, *, style_id: str | None) -> ET.Element:
    p = ET.Element(_qn("p"))
    if style_id:
        p_pr = ET.SubElement(p, _qn("pPr"))
        p_style = ET.SubElement(p_pr, _qn("pStyle"))
        p_style.set(_qn("val"), style_id)
    r = ET.SubElement(p, _qn("r"))
    t = ET.SubElement(r, _qn("t"))
    t.text = text
    return p


def _toc_heading_paragraph(*, style_id: str | None) -> ET.Element:
    return _placeholder_paragraph("目 录", style_id=style_id)


def _toc_field_paragraph() -> ET.Element:
    paragraph = ET.Element(_qn("p"))
    begin_run = ET.SubElement(paragraph, _qn("r"))
    begin = ET.SubElement(begin_run, _qn("fldChar"))
    begin.set(_qn("fldCharType"), "begin")
    instr_run = ET.SubElement(paragraph, _qn("r"))
    instr = ET.SubElement(instr_run, _qn("instrText"))
    instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    instr.text = ' TOC \\o "1-3" \\h \\z \\u '
    separate_run = ET.SubElement(paragraph, _qn("r"))
    separate = ET.SubElement(separate_run, _qn("fldChar"))
    separate.set(_qn("fldCharType"), "separate")
    text_run = ET.SubElement(paragraph, _qn("r"))
    text = ET.SubElement(text_run, _qn("t"))
    text.text = "目录将在打开文档或导出 PDF 时自动更新"
    end_run = ET.SubElement(paragraph, _qn("r"))
    end = ET.SubElement(end_run, _qn("fldChar"))
    end.set(_qn("fldCharType"), "end")
    return paragraph


def _paragraph_style(paragraph: ET.Element) -> str | None:
    style = paragraph.find("w:pPr/w:pStyle", NS)
    return style.attrib.get(_qn("val")) if style is not None else None


def _element_text(element: ET.Element) -> str:
    parts = []
    for node in element.iter():
        if node.tag == _qn("t") and node.text:
            parts.append(node.text)
    return "".join(parts)


def _clone(element: ET.Element) -> ET.Element:
    return ET.fromstring(ET.tostring(element, encoding="utf-8"))


def _qn(local: str) -> str:
    return f"{{{W_NS}}}{local}"


def _text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _with_standalone_xml_declaration(xml: bytes) -> bytes:
    text = xml.decode("utf-8")
    if text.startswith("<?xml") and "standalone" not in text.split("?>", 1)[0]:
        text = re.sub(r"<\\?xml version='1.0' encoding='utf-8'\\?>", "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>", text, count=1)
        text = re.sub(r'<\\?xml version="1.0" encoding="utf-8"\\?>', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>', text, count=1)
    return text.encode("utf-8")


def _ensure_ignorable_namespace_declarations(root: ET.Element) -> None:
    mc_ns = "http://schemas.openxmlformats.org/markup-compatibility/2006"
    value = root.attrib.get(f"{{{mc_ns}}}Ignorable", "")
    for prefix in value.split():
        uri = _KNOWN_IGNORABLE_NAMESPACES.get(prefix)
        if uri and not _root_xml_has_namespace(root, prefix, uri):
            root.set(f"xmlns:{prefix}", uri)


def _root_xml_has_namespace(root: ET.Element, prefix: str, uri: str) -> bool:
    text = ET.tostring(root, encoding="unicode", short_empty_elements=False)
    start = text.split(">", 1)[0]
    return f'xmlns:{prefix}="{uri}"' in start or f"xmlns:{prefix}='{uri}'" in start
