"""Read-only global DOCX format scanner.

The scanner records *where formatting comes from* in a WordprocessingML package
without mutating the document and without persisting full text or raw OOXML.
It is intentionally broader than ``TemplateProfiler``: it inventories style
definitions, defaults, used styles, direct formatting, table formatting,
numbering definitions, section properties, and header/footer style usage.
"""

from __future__ import annotations

import json
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from tools.db.repositories import sha256_file

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = {"w": W_NS, "r": R_NS, "rel": REL_NS}

GLOBAL_FORMAT_SCAN_SCHEMA_VERSION = "global_format_scan.v1"
_SCAN_PARTS = (
    "word/document.xml",
    "word/header",
    "word/footer",
    "word/footnotes.xml",
    "word/endnotes.xml",
    "word/comments.xml",
)


@dataclass(frozen=True)
class GlobalFormatScan:
    schema_version: str
    docx_path: str
    docx_hash: str | None
    package_parts: dict[str, Any] = field(default_factory=dict)
    style_definitions: dict[str, Any] = field(default_factory=dict)
    styles_with_effects: dict[str, Any] = field(default_factory=dict)
    document_defaults: dict[str, Any] = field(default_factory=dict)
    latent_styles: dict[str, Any] = field(default_factory=dict)
    used_styles: dict[str, Any] = field(default_factory=dict)
    direct_formatting: dict[str, Any] = field(default_factory=dict)
    table_formatting: dict[str, Any] = field(default_factory=dict)
    numbering_definitions: dict[str, Any] = field(default_factory=dict)
    section_properties: dict[str, Any] = field(default_factory=dict)
    header_footer: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return output

    @classmethod
    def read_json(cls, path: str | Path) -> "GlobalFormatScan":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("schema_version") != GLOBAL_FORMAT_SCAN_SCHEMA_VERSION:
            raise ValueError("unsupported global format scan schema_version")
        return cls(**data)


class GlobalFormatScanner:
    """Scan a DOCX package for global formatting telemetry."""

    def scan(self, docx_path: str | Path, out_json: str | Path | None = None) -> GlobalFormatScan:
        path = Path(docx_path)
        if not path.is_file():
            raise FileNotFoundError(f"DOCX not found: {path}")
        if path.suffix.lower() != ".docx":
            raise ValueError("Global format scan input must be a .docx file")

        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            styles_xml = _read_xml(zf, "word/styles.xml", required=False)
            styles_effects_xml = _read_xml(zf, "word/stylesWithEffects.xml", required=False)
            numbering_xml = _read_xml(zf, "word/numbering.xml", required=False)
            rels_summary = _relationship_summary(_read_xml(zf, "word/_rels/document.xml.rels", required=False))
            content_parts = _content_parts(names)

            style_definitions, document_defaults, latent_styles = _scan_styles_part(styles_xml)
            styles_with_effects, _, _ = _scan_styles_part(styles_effects_xml)
            used_styles, direct_formatting, table_formatting, section_properties, header_footer = _scan_content_parts(
                zf,
                content_parts,
                style_definitions=style_definitions,
            )
            numbering_definitions = _scan_numbering(numbering_xml)

        package_parts = {
            "has_styles": styles_xml is not None,
            "has_styles_with_effects": styles_effects_xml is not None,
            "has_numbering": numbering_xml is not None,
            "content_part_count": len(content_parts),
            "content_parts": content_parts,
            "document_relationships": rels_summary,
        }
        coverage = _coverage(
            style_definitions=style_definitions,
            styles_with_effects=styles_with_effects,
            used_styles=used_styles,
            direct_formatting=direct_formatting,
            table_formatting=table_formatting,
            numbering_definitions=numbering_definitions,
            section_properties=section_properties,
            header_footer=header_footer,
        )
        result = GlobalFormatScan(
            schema_version=GLOBAL_FORMAT_SCAN_SCHEMA_VERSION,
            docx_path=str(path),
            docx_hash=sha256_file(path),
            package_parts=package_parts,
            style_definitions=style_definitions,
            styles_with_effects=styles_with_effects,
            document_defaults=document_defaults,
            latent_styles=latent_styles,
            used_styles=used_styles,
            direct_formatting=direct_formatting,
            table_formatting=table_formatting,
            numbering_definitions=numbering_definitions,
            section_properties=section_properties,
            header_footer=header_footer,
            coverage=coverage,
        )
        if out_json:
            result.write_json(out_json)
        return result


def _content_parts(names: set[str]) -> list[str]:
    parts: list[str] = []
    for name in sorted(names):
        if not name.endswith(".xml"):
            continue
        if name == "word/document.xml":
            parts.append(name)
            continue
        if any(name.startswith(prefix) for prefix in _SCAN_PARTS[1:]):
            parts.append(name)
    return parts


def _scan_styles_part(styles_xml: bytes | None) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    if styles_xml is None:
        return {}, {}, {}
    root = ET.fromstring(styles_xml)
    styles: dict[str, Any] = {}
    for style in root.findall("w:style", NS):
        style_id = _attr(style, "styleId")
        if not style_id:
            continue
        p_pr = style.find("w:pPr", NS)
        r_pr = style.find("w:rPr", NS)
        tbl_pr = style.find("w:tblPr", NS)
        styles[style_id] = {
            "style_id": style_id,
            "name": _child_val(style, "name"),
            "type": _attr(style, "type"),
            "default": _bool_attr(style, "default"),
            "custom_style": _bool_attr(style, "customStyle"),
            "based_on": _child_val(style, "basedOn"),
            "next_style": _child_val(style, "next"),
            "linked_style": _child_val(style, "link"),
            "aliases": _child_val(style, "aliases"),
            "ui_priority": _child_val(style, "uiPriority"),
            "semi_hidden": style.find("w:semiHidden", NS) is not None,
            "unhide_when_used": style.find("w:unhideWhenUsed", NS) is not None,
            "qformat": style.find("w:qFormat", NS) is not None,
            "has_pPr": p_pr is not None,
            "has_rPr": r_pr is not None,
            "has_tblPr": tbl_pr is not None,
            "pPr": _paragraph_properties_summary(p_pr),
            "rPr": _run_properties_summary(r_pr),
            "tblPr": _table_properties_summary(tbl_pr),
        }
    doc_defaults = _doc_defaults(root.find("w:docDefaults", NS))
    latent = _latent_styles(root.find("w:latentStyles", NS))
    return styles, doc_defaults, latent


def _doc_defaults(doc_defaults: ET.Element | None) -> dict[str, Any]:
    if doc_defaults is None:
        return {"present": False}
    p_pr = doc_defaults.find("w:pPrDefault/w:pPr", NS)
    r_pr = doc_defaults.find("w:rPrDefault/w:rPr", NS)
    return {
        "present": True,
        "pPr": _paragraph_properties_summary(p_pr),
        "rPr": _run_properties_summary(r_pr),
    }


def _latent_styles(latent: ET.Element | None) -> dict[str, Any]:
    if latent is None:
        return {"present": False, "count": 0}
    exceptions = latent.findall("w:lsdException", NS)
    return {
        "present": True,
        "count": len(exceptions),
        "default_locked_state": _attr(latent, "defLockedState"),
        "default_ui_priority": _attr(latent, "defUIPriority"),
        "default_semi_hidden": _attr(latent, "defSemiHidden"),
        "default_unhide_when_used": _attr(latent, "defUnhideWhenUsed"),
    }


def _scan_content_parts(
    zf: zipfile.ZipFile,
    content_parts: list[str],
    *,
    style_definitions: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    p_style_counts: Counter[str] = Counter()
    r_style_counts: Counter[str] = Counter()
    tbl_style_counts: Counter[str] = Counter()
    num_style_counts: Counter[str] = Counter()
    missing_styles: set[str] = set()
    direct_p_counter: Counter[str] = Counter()
    direct_r_counter: Counter[str] = Counter()
    table_counter: Counter[str] = Counter()
    section_counter: Counter[str] = Counter()
    header_footer_parts: dict[str, Any] = {}
    paragraph_count = 0
    run_count = 0
    table_count = 0
    section_count = 0

    for part in content_parts:
        root = ET.fromstring(zf.read(part))
        part_p_styles: Counter[str] = Counter()
        part_r_styles: Counter[str] = Counter()
        part_tbl_styles: Counter[str] = Counter()
        for paragraph in root.iter(f"{{{W_NS}}}p"):
            paragraph_count += 1
            p_pr = paragraph.find("w:pPr", NS)
            p_style = _child_val(p_pr, "pStyle")
            if p_style:
                p_style_counts[p_style] += 1
                part_p_styles[p_style] += 1
                if p_style not in style_definitions:
                    missing_styles.add(p_style)
            for key in _paragraph_direct_keys(p_pr):
                direct_p_counter[key] += 1
            num_pr = p_pr.find("w:numPr", NS) if p_pr is not None else None
            if num_pr is not None:
                num_id = _child_val(num_pr, "numId") or "unknown"
                level = _child_val(num_pr, "ilvl") or "unknown"
                num_style_counts[f"numId:{num_id}:ilvl:{level}"] += 1
            sect_pr = p_pr.find("w:sectPr", NS) if p_pr is not None else None
            if sect_pr is not None:
                section_count += 1
                for key in _section_keys(sect_pr):
                    section_counter[key] += 1
            for run in paragraph.iter(f"{{{W_NS}}}r"):
                run_count += 1
                r_pr = run.find("w:rPr", NS)
                r_style = _child_val(r_pr, "rStyle")
                if r_style:
                    r_style_counts[r_style] += 1
                    part_r_styles[r_style] += 1
                    if r_style not in style_definitions:
                        missing_styles.add(r_style)
                for key in _run_direct_keys(r_pr):
                    direct_r_counter[key] += 1
        for table in root.iter(f"{{{W_NS}}}tbl"):
            table_count += 1
            tbl_pr = table.find("w:tblPr", NS)
            tbl_style = _child_val(tbl_pr, "tblStyle")
            if tbl_style:
                tbl_style_counts[tbl_style] += 1
                part_tbl_styles[tbl_style] += 1
                if tbl_style not in style_definitions:
                    missing_styles.add(tbl_style)
            for key in _table_direct_keys(tbl_pr):
                table_counter[key] += 1
            for cell_pr in table.findall(".//w:tcPr", NS):
                for key in _table_cell_direct_keys(cell_pr):
                    table_counter[f"tcPr.{key}"] += 1
        body_sect = root.find(".//w:body/w:sectPr", NS)
        if body_sect is not None:
            section_count += 1
            for key in _section_keys(body_sect):
                section_counter[key] += 1
        if part.startswith("word/header") or part.startswith("word/footer"):
            header_footer_parts[part] = {
                "paragraph_count": len(list(root.iter(f"{{{W_NS}}}p"))),
                "table_count": len(list(root.iter(f"{{{W_NS}}}tbl"))),
                "paragraph_styles": dict(sorted(part_p_styles.items())),
                "run_styles": dict(sorted(part_r_styles.items())),
                "table_styles": dict(sorted(part_tbl_styles.items())),
            }

    default_paragraph_style = _default_style(style_definitions, "paragraph")
    paragraphs_without_explicit_style = max(0, paragraph_count - sum(p_style_counts.values()))
    if default_paragraph_style and paragraphs_without_explicit_style:
        p_style_counts[default_paragraph_style] += paragraphs_without_explicit_style

    used_styles = {
        "paragraph": dict(sorted(p_style_counts.items())),
        "character": dict(sorted(r_style_counts.items())),
        "table": dict(sorted(tbl_style_counts.items())),
        "numbering": dict(sorted(num_style_counts.items())),
        "missing_style_references": sorted(missing_styles),
        "paragraphs_without_explicit_style": paragraphs_without_explicit_style,
        "default_paragraph_style": default_paragraph_style,
    }
    direct_formatting = {
        "paragraph_count": paragraph_count,
        "run_count": run_count,
        "paragraph_direct_format_counts": dict(sorted(direct_p_counter.items())),
        "run_direct_format_counts": dict(sorted(direct_r_counter.items())),
    }
    table_formatting = {
        "table_count": table_count,
        "direct_table_format_counts": dict(sorted(table_counter.items())),
        "used_table_styles": dict(sorted(tbl_style_counts.items())),
    }
    section_properties = {
        "section_property_counts": dict(sorted(section_counter.items())),
        "section_count": section_count,
    }
    header_footer = {
        "part_count": len(header_footer_parts),
        "parts": header_footer_parts,
    }
    return used_styles, direct_formatting, table_formatting, section_properties, header_footer


def _scan_numbering(numbering_xml: bytes | None) -> dict[str, Any]:
    if numbering_xml is None:
        return {"present": False, "abstract_num_count": 0, "num_count": 0}
    root = ET.fromstring(numbering_xml)
    abstract_nums = root.findall("w:abstractNum", NS)
    nums = root.findall("w:num", NS)
    level_count = 0
    paragraph_styles: Counter[str] = Counter()
    number_formats: Counter[str] = Counter()
    for abstract in abstract_nums:
        for lvl in abstract.findall("w:lvl", NS):
            level_count += 1
            p_style = _child_val(lvl, "pStyle")
            num_fmt = _child_val(lvl, "numFmt")
            if p_style:
                paragraph_styles[p_style] += 1
            if num_fmt:
                number_formats[num_fmt] += 1
    return {
        "present": True,
        "abstract_num_count": len(abstract_nums),
        "num_count": len(nums),
        "level_count": level_count,
        "paragraph_styles": dict(sorted(paragraph_styles.items())),
        "number_formats": dict(sorted(number_formats.items())),
    }


def _coverage(
    *,
    style_definitions: dict[str, Any],
    styles_with_effects: dict[str, Any],
    used_styles: dict[str, Any],
    direct_formatting: dict[str, Any],
    table_formatting: dict[str, Any],
    numbering_definitions: dict[str, Any],
    section_properties: dict[str, Any],
    header_footer: dict[str, Any],
) -> dict[str, Any]:
    defined_by_type = Counter(str(value.get("type") or "unknown") for value in style_definitions.values())
    used_style_ids = set()
    for group in ["paragraph", "character", "table"]:
        used_style_ids.update((used_styles.get(group) or {}).keys())
    return {
        "defined_style_count": len(style_definitions),
        "defined_style_type_counts": dict(sorted(defined_by_type.items())),
        "styles_with_effects_count": len(styles_with_effects),
        "used_style_count": len(used_style_ids),
        "used_style_ids": sorted(used_style_ids),
        "unused_defined_style_count": len(set(style_definitions) - used_style_ids),
        "missing_style_reference_count": len(used_styles.get("missing_style_references") or []),
        "paragraph_count": direct_formatting.get("paragraph_count", 0),
        "run_count": direct_formatting.get("run_count", 0),
        "direct_format_paragraph_property_kinds": len(direct_formatting.get("paragraph_direct_format_counts") or {}),
        "direct_format_run_property_kinds": len(direct_formatting.get("run_direct_format_counts") or {}),
        "table_count": table_formatting.get("table_count", 0),
        "numbering_present": bool(numbering_definitions.get("present")),
        "numbering_level_count": numbering_definitions.get("level_count", 0),
        "numbering_usage_count": sum((used_styles.get("numbering") or {}).values()),
        "numbering_usage_kinds": len(used_styles.get("numbering") or {}),
        "section_property_kinds": len(section_properties.get("section_property_counts") or {}),
        "header_footer_part_count": header_footer.get("part_count", 0),
    }


def _paragraph_properties_summary(p_pr: ET.Element | None) -> dict[str, Any]:
    if p_pr is None:
        return {}
    return {
        "style": _child_val(p_pr, "pStyle"),
        "alignment": _child_val(p_pr, "jc"),
        "outline_level": _child_val(p_pr, "outlineLvl"),
        "numbering": _numbering_summary(p_pr.find("w:numPr", NS)),
        "spacing": _attrs(p_pr.find("w:spacing", NS)),
        "indent": _attrs(p_pr.find("w:ind", NS)),
        "tabs_count": len(p_pr.findall("w:tabs/w:tab", NS)),
        "border_sides": _child_names(p_pr.find("w:pBdr", NS)),
        "shading": _attrs(p_pr.find("w:shd", NS)),
        "keep_next": p_pr.find("w:keepNext", NS) is not None,
        "keep_lines": p_pr.find("w:keepLines", NS) is not None,
        "page_break_before": p_pr.find("w:pageBreakBefore", NS) is not None,
    }


def _run_properties_summary(r_pr: ET.Element | None) -> dict[str, Any]:
    if r_pr is None:
        return {}
    fonts = r_pr.find("w:rFonts", NS)
    return {
        "style": _child_val(r_pr, "rStyle"),
        "fonts": _attrs(fonts),
        "font_size": _child_val(r_pr, "sz"),
        "font_size_complex_script": _child_val(r_pr, "szCs"),
        "bold": r_pr.find("w:b", NS) is not None,
        "bold_complex_script": r_pr.find("w:bCs", NS) is not None,
        "italic": r_pr.find("w:i", NS) is not None,
        "italic_complex_script": r_pr.find("w:iCs", NS) is not None,
        "color": _attrs(r_pr.find("w:color", NS)),
        "highlight": _child_val(r_pr, "highlight"),
        "underline": _attrs(r_pr.find("w:u", NS)),
        "vert_align": _child_val(r_pr, "vertAlign"),
        "spacing": _child_val(r_pr, "spacing"),
        "position": _child_val(r_pr, "position"),
        "east_asian_layout": _attrs(r_pr.find("w:eastAsianLayout", NS)),
    }


def _table_properties_summary(tbl_pr: ET.Element | None) -> dict[str, Any]:
    if tbl_pr is None:
        return {}
    return {
        "style": _child_val(tbl_pr, "tblStyle"),
        "width": _attrs(tbl_pr.find("w:tblW", NS)),
        "alignment": _child_val(tbl_pr, "jc"),
        "indent": _attrs(tbl_pr.find("w:tblInd", NS)),
        "look": _attrs(tbl_pr.find("w:tblLook", NS)),
        "border_sides": _child_names(tbl_pr.find("w:tblBorders", NS)),
        "shading": _attrs(tbl_pr.find("w:shd", NS)),
    }


def _paragraph_direct_keys(p_pr: ET.Element | None) -> list[str]:
    if p_pr is None:
        return []
    ignored = {"pStyle"}
    return [child.tag.rsplit("}", 1)[-1] for child in list(p_pr) if child.tag.rsplit("}", 1)[-1] not in ignored]


def _run_direct_keys(r_pr: ET.Element | None) -> list[str]:
    if r_pr is None:
        return []
    ignored = {"rStyle"}
    return [child.tag.rsplit("}", 1)[-1] for child in list(r_pr) if child.tag.rsplit("}", 1)[-1] not in ignored]


def _table_direct_keys(tbl_pr: ET.Element | None) -> list[str]:
    if tbl_pr is None:
        return []
    ignored = {"tblStyle"}
    return [child.tag.rsplit("}", 1)[-1] for child in list(tbl_pr) if child.tag.rsplit("}", 1)[-1] not in ignored]


def _table_cell_direct_keys(tc_pr: ET.Element | None) -> list[str]:
    if tc_pr is None:
        return []
    return [child.tag.rsplit("}", 1)[-1] for child in list(tc_pr)]


def _section_keys(sect_pr: ET.Element) -> list[str]:
    return [child.tag.rsplit("}", 1)[-1] for child in list(sect_pr)]


def _relationship_summary(rels_xml: bytes | None) -> dict[str, Any]:
    if rels_xml is None:
        return {"count": 0, "by_type": {}, "by_target_mode": {}, "target_extensions": {}}
    root = ET.fromstring(rels_xml)
    by_type: Counter[str] = Counter()
    by_target_mode: Counter[str] = Counter()
    target_extensions: Counter[str] = Counter()
    for rel in root.findall("rel:Relationship", NS):
        target = rel.attrib.get("Target")
        rel_type = rel.attrib.get("Type", "").rsplit("/", 1)[-1]
        mode = rel.attrib.get("TargetMode") or "Internal"
        if rel_type:
            by_type[rel_type] += 1
        by_target_mode[mode] += 1
        ext = _safe_target_extension(target)
        if ext:
            target_extensions[ext] += 1
    return {
        "count": sum(by_type.values()) or len(root.findall("rel:Relationship", NS)),
        "by_type": dict(sorted(by_type.items())),
        "by_target_mode": dict(sorted(by_target_mode.items())),
        "target_extensions": dict(sorted(target_extensions.items())),
    }


def _safe_target_extension(target: str | None) -> str | None:
    if not target:
        return None
    target = target.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    name = target.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." not in name:
        return "(none)"
    suffix = "." + name.rsplit(".", 1)[-1].lower()
    if len(suffix) > 12:
        return "(other)"
    return suffix


def _default_style(styles: dict[str, Any], style_type: str) -> str | None:
    for style_id, data in styles.items():
        if data.get("type") == style_type and data.get("default") is True:
            return style_id
    return None


def _numbering_summary(num_pr: ET.Element | None) -> dict[str, str | None]:
    if num_pr is None:
        return {}
    return {"num_id": _child_val(num_pr, "numId"), "level": _child_val(num_pr, "ilvl")}


def _attrs(elem: ET.Element | None) -> dict[str, str]:
    if elem is None:
        return {}
    return {key.rsplit("}", 1)[-1]: value for key, value in sorted(elem.attrib.items())}


def _child_names(elem: ET.Element | None) -> list[str]:
    if elem is None:
        return []
    return [child.tag.rsplit("}", 1)[-1] for child in list(elem)]


def _read_xml(zf: zipfile.ZipFile, name: str, required: bool = True) -> bytes | None:
    try:
        return zf.read(name)
    except KeyError:
        if required:
            raise FileNotFoundError(f"DOCX is missing required part: {name}")
        return None


def _attr(elem: ET.Element | None, local: str) -> str | None:
    if elem is None:
        return None
    return elem.attrib.get(f"{{{W_NS}}}{local}")


def _bool_attr(elem: ET.Element | None, local: str) -> bool | None:
    value = _attr(elem, local)
    if value is None:
        return None
    return value not in {"0", "false", "False", "off"}


def _child_val(elem: ET.Element | None, child: str) -> str | None:
    if elem is None:
        return None
    found = elem.find(f"w:{child}", NS)
    return _attr(found, "val") if found is not None else None
