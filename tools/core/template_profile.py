"""Template DOCX format profiler.

This module extracts a deterministic, schema-versioned format profile from a
DOCX template. It uses direct OOXML parsing so Phase 4 remains runnable without
third-party DOCX dependencies.
"""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from tools.db.repositories import sha256_file

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}
DXA_PER_CM = 1440 / 2.54
HALF_POINTS = 2


@dataclass(frozen=True)
class PageProfile:
    width_dxa: int | None = None
    height_dxa: int | None = None
    orientation: str | None = None
    margin_top_cm: float | None = None
    margin_bottom_cm: float | None = None
    margin_left_cm: float | None = None
    margin_right_cm: float | None = None
    header_cm: float | None = None
    footer_cm: float | None = None


@dataclass(frozen=True)
class StyleProfile:
    style_id: str
    name: str | None
    type: str | None
    based_on: str | None = None
    next_style: str | None = None
    outline_level: int | None = None
    font_ascii: str | None = None
    font_east_asia: str | None = None
    font_size_pt: float | None = None
    bold: bool | None = None
    italic: bool | None = None
    alignment: str | None = None
    line_spacing: str | None = None
    spacing_before_pt: float | None = None
    spacing_after_pt: float | None = None
    first_line_indent_dxa: int | None = None
    left_indent_dxa: int | None = None
    right_indent_dxa: int | None = None


@dataclass(frozen=True)
class TemplateProfile:
    schema_version: int
    template_path: str
    template_hash: str | None
    page: PageProfile
    styles: dict[str, StyleProfile] = field(default_factory=dict)
    role_candidates: dict[str, str | None] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["styles"] = {key: asdict(value) for key, value in self.styles.items()}
        data["page"] = asdict(self.page)
        return data

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TemplateProfile":
        if data.get("schema_version") != 1:
            raise ValueError("unsupported template profile schema_version")
        styles = {
            style_id: StyleProfile(**dict(style_data))
            for style_id, style_data in dict(data.get("styles") or {}).items()
        }
        return cls(
            schema_version=int(data["schema_version"]),
            template_path=str(data["template_path"]),
            template_hash=data.get("template_hash"),
            page=PageProfile(**dict(data.get("page") or {})),
            styles=styles,
            role_candidates=dict(data.get("role_candidates") or {}),
            summary=dict(data.get("summary") or {}),
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "TemplateProfile":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class TemplateProfiler:
    def extract(self, template_docx: str | Path, out_json: str | Path | None = None) -> TemplateProfile:
        template_path = Path(template_docx)
        if not template_path.is_file():
            raise FileNotFoundError(f"Template DOCX not found: {template_path}")
        if template_path.suffix.lower() != ".docx":
            raise ValueError("Template file must be .docx")

        with zipfile.ZipFile(template_path) as zf:
            document_xml = _read_xml(zf, "word/document.xml")
            styles_xml = _read_xml(zf, "word/styles.xml", required=False)

        page = self._extract_page(document_xml)
        styles = self._extract_styles(styles_xml) if styles_xml is not None else {}
        role_candidates = self._infer_role_candidates(styles)
        summary = {
            "style_count": len(styles),
            "has_page_settings": page.width_dxa is not None or page.margin_top_cm is not None,
            "roles_detected": {key: value for key, value in role_candidates.items() if value},
        }
        profile = TemplateProfile(
            schema_version=1,
            template_path=str(template_path),
            template_hash=sha256_file(template_path),
            page=page,
            styles=styles,
            role_candidates=role_candidates,
            summary=summary,
        )
        if out_json:
            profile.write_json(out_json)
        return profile

    def _extract_page(self, document_xml: bytes) -> PageProfile:
        root = ET.fromstring(document_xml)
        sect_pr = root.find(".//w:sectPr", NS)
        if sect_pr is None:
            return PageProfile()
        pg_sz = sect_pr.find("w:pgSz", NS)
        pg_mar = sect_pr.find("w:pgMar", NS)
        width = _int_attr(pg_sz, "w") if pg_sz is not None else None
        height = _int_attr(pg_sz, "h") if pg_sz is not None else None
        orientation = _attr(pg_sz, "orient") if pg_sz is not None else None
        return PageProfile(
            width_dxa=width,
            height_dxa=height,
            orientation=orientation or "portrait" if width and height and height >= width else orientation,
            margin_top_cm=_dxa_attr_to_cm(pg_mar, "top"),
            margin_bottom_cm=_dxa_attr_to_cm(pg_mar, "bottom"),
            margin_left_cm=_dxa_attr_to_cm(pg_mar, "left"),
            margin_right_cm=_dxa_attr_to_cm(pg_mar, "right"),
            header_cm=_dxa_attr_to_cm(pg_mar, "header"),
            footer_cm=_dxa_attr_to_cm(pg_mar, "footer"),
        )

    def _extract_styles(self, styles_xml: bytes) -> dict[str, StyleProfile]:
        root = ET.fromstring(styles_xml)
        profiles: dict[str, StyleProfile] = {}
        for style in root.findall("w:style", NS):
            style_id = _attr(style, "styleId")
            if not style_id:
                continue
            style_type = _attr(style, "type")
            name = _child_val(style, "name")
            based_on = _child_val(style, "basedOn")
            next_style = _child_val(style, "next")
            p_pr = style.find("w:pPr", NS)
            r_pr = style.find("w:rPr", NS)
            profiles[style_id] = StyleProfile(
                style_id=style_id,
                name=name,
                type=style_type,
                based_on=based_on,
                next_style=next_style,
                outline_level=_outline_level(p_pr),
                font_ascii=_font_attr(r_pr, "ascii"),
                font_east_asia=_font_attr(r_pr, "eastAsia"),
                font_size_pt=_font_size_pt(r_pr),
                bold=_flag(r_pr, "b"),
                italic=_flag(r_pr, "i"),
                alignment=_child_val(p_pr, "jc"),
                line_spacing=_line_spacing(p_pr),
                spacing_before_pt=_spacing_pt(p_pr, "before"),
                spacing_after_pt=_spacing_pt(p_pr, "after"),
                first_line_indent_dxa=_ind_attr(p_pr, "firstLine"),
                left_indent_dxa=_ind_attr(p_pr, "left"),
                right_indent_dxa=_ind_attr(p_pr, "right"),
            )
        return profiles

    def _infer_role_candidates(self, styles: dict[str, StyleProfile]) -> dict[str, str | None]:
        candidates: dict[str, str | None] = {
            "body": None,
            "heading_1": None,
            "heading_2": None,
            "heading_3": None,
            "figure_caption": None,
            "table_caption": None,
            "reference": None,
        }
        for style_id, style in styles.items():
            token = f"{style_id} {style.name or ''}".lower().replace(" ", "")
            if candidates["body"] is None and ("normal" in token or "正文" in token):
                candidates["body"] = style_id
            if style.outline_level in {0, 1, 2}:
                candidates[f"heading_{style.outline_level + 1}"] = candidates.get(f"heading_{style.outline_level + 1}") or style_id
            if re.search(r"heading1|标题1|heading_?1", token):
                candidates["heading_1"] = candidates["heading_1"] or style_id
            if re.search(r"heading2|标题2|heading_?2", token):
                candidates["heading_2"] = candidates["heading_2"] or style_id
            if re.search(r"heading3|标题3|heading_?3", token):
                candidates["heading_3"] = candidates["heading_3"] or style_id
            if candidates["figure_caption"] is None and ("图题" in token or "figure" in token or "caption" in token):
                candidates["figure_caption"] = style_id
            if candidates["table_caption"] is None and ("表题" in token or "table" in token or "caption" in token):
                candidates["table_caption"] = style_id
            if candidates["reference"] is None and ("参考文献" in token or "reference" in token or "bibliography" in token):
                candidates["reference"] = style_id
        return candidates


def _read_xml(zf: zipfile.ZipFile, name: str, required: bool = True) -> bytes | None:
    try:
        return zf.read(name)
    except KeyError:
        if required:
            raise FileNotFoundError(f"DOCX is missing required part: {name}")
        return None


def _qn(local: str) -> str:
    return f"{{{W_NS}}}{local}"


def _attr(elem: ET.Element | None, local: str) -> str | None:
    if elem is None:
        return None
    return elem.attrib.get(_qn(local))


def _int_attr(elem: ET.Element | None, local: str) -> int | None:
    value = _attr(elem, local)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _dxa_attr_to_cm(elem: ET.Element | None, local: str) -> float | None:
    value = _int_attr(elem, local)
    return round(value / DXA_PER_CM, 3) if value is not None else None


def _child_val(elem: ET.Element | None, child: str) -> str | None:
    if elem is None:
        return None
    found = elem.find(f"w:{child}", NS)
    return _attr(found, "val") if found is not None else None


def _outline_level(p_pr: ET.Element | None) -> int | None:
    value = _child_val(p_pr, "outlineLvl")
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _font_attr(r_pr: ET.Element | None, local: str) -> str | None:
    if r_pr is None:
        return None
    fonts = r_pr.find("w:rFonts", NS)
    return _attr(fonts, local)


def _font_size_pt(r_pr: ET.Element | None) -> float | None:
    value = _child_val(r_pr, "sz")
    try:
        return int(value) / HALF_POINTS if value is not None else None
    except ValueError:
        return None


def _flag(r_pr: ET.Element | None, child: str) -> bool | None:
    if r_pr is None:
        return None
    found = r_pr.find(f"w:{child}", NS)
    if found is None:
        return None
    value = _attr(found, "val")
    return value not in {"0", "false", "False", "off"}


def _line_spacing(p_pr: ET.Element | None) -> str | None:
    if p_pr is None:
        return None
    spacing = p_pr.find("w:spacing", NS)
    if spacing is None:
        return None
    line = _attr(spacing, "line")
    rule = _attr(spacing, "lineRule")
    return "/".join(part for part in [line, rule] if part)


def _spacing_pt(p_pr: ET.Element | None, local: str) -> float | None:
    if p_pr is None:
        return None
    spacing = p_pr.find("w:spacing", NS)
    value = _int_attr(spacing, local)
    return round(value / 20, 2) if value is not None else None


def _ind_attr(p_pr: ET.Element | None, local: str) -> int | None:
    if p_pr is None:
        return None
    ind = p_pr.find("w:ind", NS)
    return _int_attr(ind, local)
