"""Phase 110 OpenXML inventory scanner.

This module is the deterministic read-only substrate for the new
template-skeleton route.  It inspects the DOCX package and records document
order, style/section/header/footer/object evidence with compact previews and
hashes only; it never persists raw OOXML or full document text.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from tools.db.repositories import sha256_file

OPENXML_INVENTORY_SCHEMA_VERSION = "openxml_inventory.v1"

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
V_NS = "urn:schemas-microsoft-com:vml"
XML_NS = "http://www.w3.org/XML/1998/namespace"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

NS = {"w": W_NS, "r": R_NS, "rel": REL_NS, "m": M_NS, "a": A_NS, "wp": WP_NS, "v": V_NS}


@dataclass(frozen=True)
class OpenXmlInventory:
    schema_version: str
    document_id: str
    docx_path: str
    docx_hash: str | None
    package: dict[str, Any] = field(default_factory=dict)
    relationships: dict[str, Any] = field(default_factory=dict)
    styles: dict[str, Any] = field(default_factory=dict)
    numbering: dict[str, Any] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)
    sections: list[dict[str, Any]] = field(default_factory=list)
    headers_footers: dict[str, Any] = field(default_factory=dict)
    notes_comments: dict[str, Any] = field(default_factory=dict)
    media: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OpenXmlInventory":
        if data.get("schema_version") != OPENXML_INVENTORY_SCHEMA_VERSION:
            raise ValueError("unsupported openxml inventory schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "OpenXmlInventory":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output


class OpenXmlInventoryScanner:
    """Build a privacy-safe DOCX package inventory without mutating the file."""

    def scan(
        self,
        docx_path: str | Path,
        *,
        document_id: str = "document",
        out_json: str | Path | None = None,
    ) -> OpenXmlInventory:
        path = Path(docx_path)
        if not path.is_file():
            raise FileNotFoundError(f"DOCX not found: {path}")
        if path.suffix.lower() != ".docx":
            raise ValueError("OpenXmlInventoryScanner only accepts .docx files")

        with zipfile.ZipFile(path) as zf:
            document_xml = _read_xml(zf, "word/document.xml")
            document_root = _parse_xml(document_xml, "word/document.xml")
            styles_root = _parse_optional_xml(zf, "word/styles.xml")
            numbering_root = _parse_optional_xml(zf, "word/numbering.xml")
            settings_root = _parse_optional_xml(zf, "word/settings.xml")
            content_types_root = _parse_optional_xml(zf, "[Content_Types].xml")
            rels = _relationship_inventory(zf)
            document_rels = {item["id"]: item for item in rels.get("document", [])}
            body, sections = _body_inventory(document_root, document_rels)
            package = _package_summary(zf, content_types_root)
            headers_footers = _headers_footers_inventory(zf, rels)
            notes_comments = _notes_comments_inventory(zf)
            media = _media_inventory(zf)
            styles = _styles_inventory(styles_root)
            numbering = _numbering_inventory(numbering_root)
            settings = _settings_inventory(settings_root)
            coverage = _coverage_summary(
                package=package,
                relationships=rels,
                body=body,
                sections=sections,
                styles=styles,
                headers_footers=headers_footers,
                notes_comments=notes_comments,
                media=media,
                numbering=numbering,
                settings=settings,
            )

        inventory = OpenXmlInventory(
            schema_version=OPENXML_INVENTORY_SCHEMA_VERSION,
            document_id=document_id,
            docx_path=str(path),
            docx_hash=sha256_file(path),
            package=package,
            relationships=rels,
            styles=styles,
            numbering=numbering,
            settings=settings,
            body=body,
            sections=sections,
            headers_footers=headers_footers,
            notes_comments=notes_comments,
            media=media,
            coverage=coverage,
        )
        if out_json:
            inventory.write_json(out_json)
        return inventory


def _read_xml(zf: zipfile.ZipFile, name: str, *, required: bool = True) -> bytes | None:
    try:
        return zf.read(name)
    except KeyError:
        if required:
            raise FileNotFoundError(f"DOCX is missing required part: {name}")
        return None


def _parse_xml(xml: bytes, part_name: str) -> ET.Element:
    try:
        return ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError(f"invalid XML in {part_name}: {exc}") from exc


def _parse_optional_xml(zf: zipfile.ZipFile, name: str) -> ET.Element | None:
    xml = _read_xml(zf, name, required=False)
    return _parse_xml(xml, name) if xml is not None else None


def _qn(ns: str, local: str) -> str:
    return f"{{{ns}}}{local}"


def _w(local: str) -> str:
    return _qn(W_NS, local)


def _attr(elem: ET.Element | None, local: str, ns: str = W_NS) -> str | None:
    if elem is None:
        return None
    return elem.attrib.get(_qn(ns, local))


def _int_attr(elem: ET.Element | None, local: str, ns: str = W_NS) -> int | None:
    value = _attr(elem, local, ns)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _child_val(elem: ET.Element | None, child: str) -> str | None:
    if elem is None:
        return None
    target = elem.find(f"w:{child}", NS)
    return _attr(target, "val")


def _flag(elem: ET.Element | None, child: str) -> bool | None:
    if elem is None:
        return None
    target = elem.find(f"w:{child}", NS)
    if target is None:
        return None
    value = _attr(target, "val")
    if value is None:
        return True
    return value not in {"0", "false", "False", "off"}


def _package_summary(zf: zipfile.ZipFile, content_types_root: ET.Element | None) -> dict[str, Any]:
    names = sorted(zf.namelist())
    part_counts: dict[str, int] = {}
    for name in names:
        prefix = name.split("/", 1)[0] if "/" in name else "(root)"
        part_counts[prefix] = part_counts.get(prefix, 0) + 1
    overrides: list[dict[str, Any]] = []
    defaults: dict[str, str] = {}
    if content_types_root is not None:
        for child in list(content_types_root):
            local = _local_name(child.tag)
            if local == "Default":
                ext = child.attrib.get("Extension")
                if ext:
                    defaults[ext] = child.attrib.get("ContentType", "")
            elif local == "Override":
                overrides.append(
                    {
                        "part_name": child.attrib.get("PartName"),
                        "content_type": child.attrib.get("ContentType"),
                    }
                )
    return {
        "part_count": len(names),
        "parts": names,
        "part_counts_by_root": part_counts,
        "content_type_defaults": defaults,
        "content_type_override_count": len(overrides),
        "content_type_overrides": overrides,
        "has_document_xml": "word/document.xml" in names,
        "has_styles_xml": "word/styles.xml" in names,
        "has_numbering_xml": "word/numbering.xml" in names,
        "has_settings_xml": "word/settings.xml" in names,
    }


def _relationship_inventory(zf: zipfile.ZipFile) -> dict[str, Any]:
    by_part: dict[str, list[dict[str, Any]]] = {}
    for rel_part in sorted(name for name in zf.namelist() if name.endswith(".rels")):
        base_part = _relationship_base_part(rel_part)
        rels_xml = _read_xml(zf, rel_part, required=False)
        rels: list[dict[str, Any]] = []
        if rels_xml is not None:
            root = _parse_xml(rels_xml, rel_part)
            for rel in root.findall(f"{{{REL_NS}}}Relationship"):
                target = rel.attrib.get("Target") or ""
                mode = rel.attrib.get("TargetMode")
                rels.append(
                    {
                        "id": rel.attrib.get("Id"),
                        "type": rel.attrib.get("Type"),
                        "target": target,
                        "target_mode": mode,
                        "source_part": base_part,
                        "target_part": None if mode == "External" else _resolve_target_part(base_part, target),
                    }
                )
        by_part[base_part or "(package)"] = rels
    return {
        "package": by_part.get("(package)", []),
        "document": by_part.get("word/document.xml", []),
        "by_part": by_part,
        "relationship_part_count": len(by_part),
        "relationship_count": sum(len(items) for items in by_part.values()),
    }


def _relationship_base_part(rel_part: str) -> str | None:
    if rel_part == "_rels/.rels":
        return None
    if "/_rels/" not in rel_part:
        return rel_part
    prefix, rest = rel_part.split("/_rels/", 1)
    if rest.endswith(".rels"):
        rest = rest[:-5]
    return f"{prefix}/{rest}".lstrip("/")


def _resolve_target_part(source_part: str | None, target: str) -> str:
    if not target:
        return ""
    if target.startswith("/"):
        return target.lstrip("/")
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
        return target
    base_dir = posixpath.dirname(source_part or "")
    return posixpath.normpath(posixpath.join(base_dir, target)).lstrip("./")


def _body_inventory(root: ET.Element, document_rels: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    body = root.find("w:body", NS)
    if body is None:
        return {"children": [], "summary": {"body_child_count": 0}}, []
    children: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    section_index = 0
    paragraph_index = 0
    table_index = 0
    for body_child_index, child in enumerate(list(body)):
        if child.tag == _w("p"):
            block = _paragraph_block(
                child,
                block_ref=f"p:{paragraph_index}",
                body_child_index=body_child_index,
                section_index=section_index,
                document_rels=document_rels,
            )
            paragraph_index += 1
            children.append(block)
            sect_pr = child.find("w:pPr/w:sectPr", NS)
            if sect_pr is not None:
                sections.append(_section_summary(sect_pr, len(sections), "paragraph", body_child_index, document_rels))
                section_index += 1
        elif child.tag == _w("tbl"):
            children.append(
                _table_block(
                    child,
                    block_ref=f"tbl:{table_index}",
                    body_child_index=body_child_index,
                    section_index=section_index,
                    document_rels=document_rels,
                )
            )
            table_index += 1
        elif child.tag == _w("sectPr"):
            sections.append(_section_summary(child, len(sections), "body_tail", body_child_index, document_rels))
            children.append(
                {
                    "block_ref": f"sectPr:{len(sections) - 1}",
                    "kind": "section_properties",
                    "body_child_index": body_child_index,
                    "section_index": len(sections) - 1,
                    "summary": sections[-1],
                }
            )
        else:
            text = _element_text(child)
            children.append(
                {
                    "block_ref": f"body_child:{body_child_index}",
                    "kind": "unknown",
                    "tag": _local_name(child.tag),
                    "body_child_index": body_child_index,
                    "section_index": section_index,
                    "text_preview": _preview(text),
                    "text_hash": _text_hash(text),
                    "text_length": len(text),
                }
            )
    summary = {
        "body_child_count": len(children),
        "paragraph_count": paragraph_index,
        "table_count": table_index,
        "section_properties_count": len(sections),
        "direct_kind_counts": _count_by(children, "kind"),
    }
    return {"children": children, "summary": summary}, sections


def _paragraph_block(
    p: ET.Element,
    *,
    block_ref: str,
    body_child_index: int,
    section_index: int,
    document_rels: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    text = _element_text(p)
    rel_ids = _relationship_ids(p)
    return {
        "block_ref": block_ref,
        "kind": "paragraph",
        "body_child_index": body_child_index,
        "section_index": section_index,
        "text_preview": _preview(text),
        "text_hash": _text_hash(text),
        "text_length": len(text),
        "style_id": _paragraph_style(p),
        "outline_level": _paragraph_outline_level(p),
        "paragraph_properties": _paragraph_properties(p),
        "run_summary": _run_summary(p),
        "object_summary": _object_summary(p),
        "anchor_summary": _anchor_summary(p),
        "field_instructions": _field_instructions(p),
        "relationship_ids": rel_ids,
        "relationship_targets": _relationship_targets(rel_ids, document_rels),
        "has_section_properties": p.find("w:pPr/w:sectPr", NS) is not None,
    }


def _table_block(
    tbl: ET.Element,
    *,
    block_ref: str,
    body_child_index: int,
    section_index: int,
    document_rels: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    text = _element_text(tbl)
    rows = tbl.findall("w:tr", NS)
    row_cell_counts = [len(row.findall("w:tc", NS)) for row in rows]
    rel_ids = _relationship_ids(tbl)
    return {
        "block_ref": block_ref,
        "kind": "table",
        "body_child_index": body_child_index,
        "section_index": section_index,
        "text_preview": _preview(text),
        "text_hash": _text_hash(text),
        "text_length": len(text),
        "rows": len(rows),
        "max_columns": max(row_cell_counts) if row_cell_counts else 0,
        "cell_count": sum(row_cell_counts),
        "nested_paragraph_count": len(tbl.findall(".//w:p", NS)),
        "nested_table_count": len(tbl.findall(".//w:tbl", NS)),
        "table_properties": _table_properties(tbl),
        "object_summary": _object_summary(tbl),
        "relationship_ids": rel_ids,
        "relationship_targets": _relationship_targets(rel_ids, document_rels),
    }


def _section_summary(
    sect_pr: ET.Element,
    section_index: int,
    source: str,
    body_child_index: int,
    document_rels: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    pg_sz = sect_pr.find("w:pgSz", NS)
    pg_mar = sect_pr.find("w:pgMar", NS)
    pg_num = sect_pr.find("w:pgNumType", NS)
    cols = sect_pr.find("w:cols", NS)
    headers = []
    footers = []
    for ref in sect_pr.findall("w:headerReference", NS):
        rel_id = _attr(ref, "id", R_NS)
        headers.append(
            {
                "type": _attr(ref, "type"),
                "r_id": rel_id,
                "target_part": document_rels.get(rel_id or "", {}).get("target_part"),
            }
        )
    for ref in sect_pr.findall("w:footerReference", NS):
        rel_id = _attr(ref, "id", R_NS)
        footers.append(
            {
                "type": _attr(ref, "type"),
                "r_id": rel_id,
                "target_part": document_rels.get(rel_id or "", {}).get("target_part"),
            }
        )
    return {
        "section_index": section_index,
        "source": source,
        "body_child_index": body_child_index,
        "type": _child_val(sect_pr, "type"),
        "page_size": {
            "width_dxa": _int_attr(pg_sz, "w"),
            "height_dxa": _int_attr(pg_sz, "h"),
            "orientation": _attr(pg_sz, "orient"),
        },
        "page_margin": {
            "top": _int_attr(pg_mar, "top"),
            "right": _int_attr(pg_mar, "right"),
            "bottom": _int_attr(pg_mar, "bottom"),
            "left": _int_attr(pg_mar, "left"),
            "header": _int_attr(pg_mar, "header"),
            "footer": _int_attr(pg_mar, "footer"),
            "gutter": _int_attr(pg_mar, "gutter"),
        },
        "page_numbering": {
            "format": _attr(pg_num, "fmt"),
            "start": _int_attr(pg_num, "start"),
            "chapter_style": _attr(pg_num, "chapStyle"),
        },
        "title_page": sect_pr.find("w:titlePg", NS) is not None,
        "header_references": headers,
        "footer_references": footers,
        "column_count": _int_attr(cols, "num") or (1 if cols is not None else None),
    }


def _headers_footers_inventory(zf: zipfile.ZipFile, rels: dict[str, Any]) -> dict[str, Any]:
    document_rels = rels.get("document", [])
    doc_part_by_target = {item.get("target_part"): item for item in document_rels if item.get("target_part")}
    parts: list[dict[str, Any]] = []
    for part_name in sorted(
        name for name in zf.namelist() if re.match(r"word/(header|footer)\d*\.xml$", name, re.I)
    ):
        root = _parse_xml(zf.read(part_name), part_name)
        text = _element_text(root)
        rels_for_part = rels.get("by_part", {}).get(part_name, [])
        doc_rel = doc_part_by_target.get(part_name, {})
        parts.append(
            {
                "part_name": part_name,
                "kind": "header" if "/header" in part_name else "footer",
                "document_r_id": doc_rel.get("id"),
                "text_preview": _preview(text),
                "text_hash": _text_hash(text),
                "text_length": len(text),
                "paragraph_count": len(root.findall(".//w:p", NS)),
                "table_count": len(root.findall(".//w:tbl", NS)),
                "relationship_count": len(rels_for_part),
                "relationship_targets": rels_for_part,
                "object_summary": _object_summary(root),
            }
        )
    return {"parts": parts, "part_count": len(parts), "kind_counts": _count_by(parts, "kind")}


def _notes_comments_inventory(zf: zipfile.ZipFile) -> dict[str, Any]:
    part_specs = {
        "footnotes": "word/footnotes.xml",
        "endnotes": "word/endnotes.xml",
        "comments": "word/comments.xml",
    }
    result: dict[str, Any] = {}
    for key, part_name in part_specs.items():
        xml = _read_xml(zf, part_name, required=False)
        if xml is None:
            result[key] = {"present": False, "part_name": part_name, "item_count": 0}
            continue
        root = _parse_xml(xml, part_name)
        if key == "comments":
            items = root.findall("w:comment", NS)
        else:
            singular = key[:-1]
            items = root.findall(f"w:{singular}", NS)
        text = _element_text(root)
        result[key] = {
            "present": True,
            "part_name": part_name,
            "item_count": len(items),
            "paragraph_count": len(root.findall(".//w:p", NS)),
            "text_preview": _preview(text),
            "text_hash": _text_hash(text),
            "text_length": len(text),
        }
    return result


def _media_inventory(zf: zipfile.ZipFile) -> dict[str, Any]:
    parts = sorted(name for name in zf.namelist() if name.startswith("word/media/"))
    extension_counts: dict[str, int] = {}
    items: list[dict[str, Any]] = []
    for name in parts:
        ext = Path(name).suffix.lower().lstrip(".") or "(none)"
        extension_counts[ext] = extension_counts.get(ext, 0) + 1
        info = zf.getinfo(name)
        items.append({"part_name": name, "extension": ext, "size": info.file_size})
    return {"parts": items, "part_count": len(items), "extension_counts": extension_counts}


def _styles_inventory(root: ET.Element | None) -> dict[str, Any]:
    if root is None:
        return {"present": False, "style_count": 0, "styles": [], "default_styles": {}}
    styles: list[dict[str, Any]] = []
    default_styles: dict[str, str] = {}
    for style in root.findall("w:style", NS):
        style_id = _attr(style, "styleId")
        style_type = _attr(style, "type")
        if not style_id:
            continue
        if _attr(style, "default") in {"1", "true", "True"} and style_type:
            default_styles[style_type] = style_id
        p_pr = style.find("w:pPr", NS)
        r_pr = style.find("w:rPr", NS)
        styles.append(
            {
                "style_id": style_id,
                "type": style_type,
                "name": _child_val(style, "name"),
                "based_on": _child_val(style, "basedOn"),
                "next": _child_val(style, "next"),
                "outline_level": _outline_level(p_pr),
                "paragraph": _paragraph_property_summary(p_pr),
                "run": _run_property_summary(r_pr),
            }
        )
    type_counts: dict[str, int] = {}
    for item in styles:
        style_type = item.get("type") or "unknown"
        type_counts[style_type] = type_counts.get(style_type, 0) + 1
    return {
        "present": True,
        "style_count": len(styles),
        "type_counts": type_counts,
        "default_styles": default_styles,
        "styles": styles,
    }


def _numbering_inventory(root: ET.Element | None) -> dict[str, Any]:
    if root is None:
        return {"present": False, "abstract_num_count": 0, "num_count": 0}
    abstract_nums = []
    for abstract in root.findall("w:abstractNum", NS):
        levels = []
        for lvl in abstract.findall("w:lvl", NS):
            levels.append(
                {
                    "ilvl": _attr(lvl, "ilvl"),
                    "start": _child_val(lvl, "start"),
                    "num_format": _child_val(lvl, "numFmt"),
                    "level_text": _child_val(lvl, "lvlText"),
                    "paragraph_style": _child_val(lvl, "pStyle"),
                }
            )
        abstract_nums.append({"abstract_num_id": _attr(abstract, "abstractNumId"), "level_count": len(levels), "levels": levels})
    nums = []
    for num in root.findall("w:num", NS):
        nums.append({"num_id": _attr(num, "numId"), "abstract_num_id": _child_val(num, "abstractNumId")})
    return {"present": True, "abstract_num_count": len(abstract_nums), "num_count": len(nums), "abstract_nums": abstract_nums, "nums": nums}


def _settings_inventory(root: ET.Element | None) -> dict[str, Any]:
    if root is None:
        return {"present": False}
    interesting = [
        "defaultTabStop",
        "evenAndOddHeaders",
        "trackRevisions",
        "doNotTrackMoves",
        "updateFields",
        "displayBackgroundShape",
        "compat",
        "themeFontLang",
    ]
    values: dict[str, Any] = {}
    for key in interesting:
        elem = root.find(f"w:{key}", NS)
        if elem is None:
            continue
        values[key] = _attr(elem, "val") if _attr(elem, "val") is not None else True
    return {"present": True, "values": values, "top_level_count": len(list(root))}


def _coverage_summary(**items: Any) -> dict[str, Any]:
    body = items["body"]
    sections = items["sections"]
    styles = items["styles"]
    rels = items["relationships"]
    headers_footers = items["headers_footers"]
    notes_comments = items["notes_comments"]
    media = items["media"]
    return {
        "scanner": "OpenXmlInventoryScanner",
        "schema_version": OPENXML_INVENTORY_SCHEMA_VERSION,
        "no_raw_ooxml": True,
        "text_policy": "preview_and_hash_only",
        "body_child_count": body.get("summary", {}).get("body_child_count", 0),
        "paragraph_count": body.get("summary", {}).get("paragraph_count", 0),
        "table_count": body.get("summary", {}).get("table_count", 0),
        "section_count": len(sections),
        "style_count": styles.get("style_count", 0),
        "relationship_count": rels.get("relationship_count", 0),
        "header_footer_part_count": headers_footers.get("part_count", 0),
        "media_part_count": media.get("part_count", 0),
        "notes_comments_present": {
            key: value.get("present", False)
            for key, value in notes_comments.items()
            if isinstance(value, dict)
        },
        "numbering_present": items["numbering"].get("present", False),
        "settings_present": items["settings"].get("present", False),
    }


def _paragraph_style(p: ET.Element) -> str | None:
    return _attr(p.find("w:pPr/w:pStyle", NS), "val")


def _paragraph_outline_level(p: ET.Element) -> int | None:
    return _outline_level(p.find("w:pPr", NS))


def _outline_level(p_pr: ET.Element | None) -> int | None:
    value = _child_val(p_pr, "outlineLvl")
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _paragraph_properties(p: ET.Element) -> dict[str, Any]:
    return _paragraph_property_summary(p.find("w:pPr", NS))


def _paragraph_property_summary(p_pr: ET.Element | None) -> dict[str, Any]:
    if p_pr is None:
        return {}
    spacing = p_pr.find("w:spacing", NS)
    ind = p_pr.find("w:ind", NS)
    num_pr = p_pr.find("w:numPr", NS)
    return {
        "alignment": _child_val(p_pr, "jc"),
        "spacing": {
            "before": _int_attr(spacing, "before"),
            "after": _int_attr(spacing, "after"),
            "line": _attr(spacing, "line"),
            "line_rule": _attr(spacing, "lineRule"),
        },
        "indent": {
            "first_line": _int_attr(ind, "firstLine"),
            "hanging": _int_attr(ind, "hanging"),
            "left": _int_attr(ind, "left"),
            "right": _int_attr(ind, "right"),
        },
        "numbering": {
            "num_id": _child_val(num_pr, "numId"),
            "ilvl": _child_val(num_pr, "ilvl"),
        }
        if num_pr is not None
        else None,
        "page_break_before": p_pr.find("w:pageBreakBefore", NS) is not None,
        "keep_next": p_pr.find("w:keepNext", NS) is not None,
        "keep_lines": p_pr.find("w:keepLines", NS) is not None,
    }


def _run_summary(elem: ET.Element) -> dict[str, Any]:
    runs = elem.findall(".//w:r", NS)
    texts = elem.findall(".//w:t", NS)
    direct_breaks = elem.findall(".//w:br", NS)
    return {
        "run_count": len(runs),
        "text_node_count": len(texts),
        "break_count": len(direct_breaks),
        "tab_count": len(elem.findall(".//w:tab", NS)),
        "has_direct_run_properties": any(run.find("w:rPr", NS) is not None for run in runs),
        "run_property_examples": [
            _run_property_summary(run.find("w:rPr", NS))
            for run in runs[:3]
            if run.find("w:rPr", NS) is not None
        ],
    }


def _run_property_summary(r_pr: ET.Element | None) -> dict[str, Any]:
    if r_pr is None:
        return {}
    fonts = r_pr.find("w:rFonts", NS)
    sz = r_pr.find("w:sz", NS)
    color = r_pr.find("w:color", NS)
    return {
        "font_ascii": _attr(fonts, "ascii"),
        "font_east_asia": _attr(fonts, "eastAsia"),
        "font_hint": _attr(fonts, "hint"),
        "size_half_points": _int_attr(sz, "val"),
        "bold": _flag(r_pr, "b"),
        "italic": _flag(r_pr, "i"),
        "underline": _child_val(r_pr, "u"),
        "color": _attr(color, "val"),
    }


def _table_properties(tbl: ET.Element) -> dict[str, Any]:
    tbl_pr = tbl.find("w:tblPr", NS)
    if tbl_pr is None:
        return {}
    width = tbl_pr.find("w:tblW", NS)
    look = tbl_pr.find("w:tblLook", NS)
    return {
        "style_id": _child_val(tbl_pr, "tblStyle"),
        "alignment": _child_val(tbl_pr, "jc"),
        "width": {"type": _attr(width, "type"), "value": _attr(width, "w")},
        "look": dict(look.attrib) if look is not None else {},
    }


def _object_summary(elem: ET.Element) -> dict[str, Any]:
    return {
        "drawing_count": len(elem.findall(".//w:drawing", NS)),
        "pict_count": len(elem.findall(".//w:pict", NS)),
        "object_count": len(elem.findall(".//w:object", NS)),
        "math_count": len(elem.findall(f".//{{{M_NS}}}oMath")) + len(elem.findall(f".//{{{M_NS}}}oMathPara")),
        "footnote_ref_count": len(elem.findall(".//w:footnoteReference", NS)),
        "endnote_ref_count": len(elem.findall(".//w:endnoteReference", NS)),
        "comment_ref_count": len(elem.findall(".//w:commentReference", NS)),
        "hyperlink_count": len(elem.findall(".//w:hyperlink", NS)),
        "bookmark_start_count": len(elem.findall(".//w:bookmarkStart", NS)),
        "sdt_count": len(elem.findall(".//w:sdt", NS)),
    }


def _anchor_summary(elem: ET.Element) -> dict[str, Any]:
    relationship_hyperlinks = [
        node.attrib.get(_qn(R_NS, "id"))
        for node in elem.findall(".//w:hyperlink", NS)
        if node.attrib.get(_qn(R_NS, "id"))
    ]
    anchor_hyperlinks = [
        node.attrib.get(_w("anchor"))
        for node in elem.findall(".//w:hyperlink", NS)
        if node.attrib.get(_w("anchor"))
    ]
    bookmark_starts = elem.findall(".//w:bookmarkStart", NS)
    bookmark_ends = elem.findall(".//w:bookmarkEnd", NS)
    field_instr = _field_instructions(elem)
    ref_fields = [value for value in field_instr if re.search(r"\b(?:REF|PAGEREF|NOTEREF|HYPERLINK)\b", value, re.I)]
    seq_fields = [value for value in field_instr if re.search(r"\bSEQ\b", value, re.I)]
    return {
        "relationship_hyperlink_count": len(relationship_hyperlinks),
        "anchor_hyperlink_count": len(anchor_hyperlinks),
        "hyperlink_relationship_ids": relationship_hyperlinks[:20],
        "hyperlink_anchors": anchor_hyperlinks[:20],
        "bookmark_start_count": len(bookmark_starts),
        "bookmark_end_count": len(bookmark_ends),
        "bookmark_names": [node.attrib.get(_w("name")) for node in bookmark_starts if node.attrib.get(_w("name"))][:20],
        "field_reference_count": len(ref_fields),
        "field_reference_instructions": ref_fields[:20],
        "field_sequence_count": len(seq_fields),
        "field_sequence_instructions": seq_fields[:20],
    }


def _field_instructions(elem: ET.Element) -> list[str]:
    instructions = []
    for instr in elem.findall(".//w:instrText", NS):
        if instr.text:
            instructions.append(_preview(instr.text, limit=160))
    fld_simple = elem.findall(".//w:fldSimple", NS)
    for field in fld_simple:
        value = _attr(field, "instr")
        if value:
            instructions.append(_preview(value, limit=160))
    return instructions


def _relationship_ids(elem: ET.Element) -> list[str]:
    rel_attrs = {
        _qn(R_NS, "id"),
        _qn(R_NS, "embed"),
        _qn(R_NS, "link"),
        _qn(R_NS, "dm"),
        _qn(R_NS, "lo"),
        _qn(R_NS, "qs"),
        _qn(R_NS, "cs"),
    }
    ids: list[str] = []
    for node in elem.iter():
        for attr_name, value in node.attrib.items():
            if attr_name in rel_attrs and value and value not in ids:
                ids.append(value)
    return ids


def _relationship_targets(rel_ids: list[str], document_rels: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [document_rels[rel_id] for rel_id in rel_ids if rel_id in document_rels]


def _element_text(elem: ET.Element) -> str:
    parts: list[str] = []
    for node in elem.iter():
        if node.tag in {_w("t"), _qn(M_NS, "t")} and node.text:
            parts.append(node.text)
        elif node.tag == _w("tab"):
            parts.append("\t")
        elif node.tag == _w("br"):
            parts.append("\n")
    return "".join(parts).strip()


def _preview(text: str | None, limit: int = 120) -> str:
    compact = re.sub(r"\s+", " ", text or "").strip()
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


def _text_hash(text: str | None) -> str:
    return "sha256:" + hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _count_by(items: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        value = str(item.get(key) or "unknown")
        counts[value] = counts.get(value, 0) + 1
    return counts
