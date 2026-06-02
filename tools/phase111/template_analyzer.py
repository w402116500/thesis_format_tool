"""Phase111 template analyzer.

The analyzer turns a reference DOCX into a compact, deterministic template
profile for later AI Markdown generation and DOCX rendering.  It intentionally
does not rewrite user content.  Package-level donor artifacts are kept as DOCX
part snapshots so the future renderer can preserve front matter and body
section/page/header/footer behavior.
"""

from __future__ import annotations

import json
import re
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from .schemas import (
    PHASE111_BODY_SECTION_DONOR_SCHEMA_VERSION,
    PHASE111_FRONT_SLOT_PROFILE_SCHEMA_VERSION,
    PHASE111_TEMPLATE_ANALYSIS_SCHEMA_VERSION,
    Phase111TemplateProfile,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

NS = {
    "w": W_NS,
    "r": R_NS,
    "m": M_NS,
    "rel": REL_NS,
}


@dataclass(frozen=True)
class Phase111TemplateAnalyzerOptions:
    document_id: str = "template"
    front_anchor: str = "cn_abstract"
    body_anchor: str = "first_chapter"


class Phase111TemplateAnalyzer:
    """Extract Phase111 template profile and donor artifacts from a DOCX."""

    def analyze(
        self,
        template_docx: str | Path,
        output_dir: str | Path,
        *,
        document_id: str = "template",
    ) -> Phase111TemplateProfile:
        source = Path(template_docx)
        if not source.is_file():
            raise FileNotFoundError(f"template DOCX not found: {source}")
        if source.suffix.lower() != ".docx":
            raise ValueError("Phase111TemplateAnalyzer only supports .docx input")

        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        document_xml = self._read_zip_bytes(source, "word/document.xml")
        root = etree.fromstring(document_xml)
        body = root.find(".//w:body", namespaces=NS)
        body_children = list(body) if body is not None else []
        styles = self._read_styles(source)
        relationships = self._read_relationships(source)

        blocks = self._scan_blocks(body_children, styles)
        cn_abstract = self._first_block(blocks, lambda item: item["role_hint"] == "cn_abstract_title")
        en_abstract = self._first_block(blocks, lambda item: item["role_hint"] == "en_abstract_title")
        toc_anchor = self._first_block(blocks, lambda item: item["role_hint"] == "toc_title" or item.get("contains_toc_field"))
        first_chapter = self._first_block(blocks, lambda item: item["role_hint"] == "chapter_heading_candidate")
        references = self._first_block(blocks, lambda item: item["role_hint"] == "references_title")

        front_end_body_index = int(cn_abstract["body_index"]) - 1 if cn_abstract else -1
        front_template_path = out / "front_matter_template.docx"
        self._write_docx_subset(source, body_children, front_template_path, end_body_index=front_end_body_index)

        body_donor = self._body_section_donor(body_children, first_chapter, relationships, source)
        body_donor_path = out / "body_section_donor.json"
        self._write_json(body_donor_path, body_donor)
        front_slot_profile = self._front_slot_profile(
            blocks,
            cn_abstract=cn_abstract,
            en_abstract=en_abstract,
            toc_anchor=toc_anchor,
            first_chapter=first_chapter,
        )

        profile = Phase111TemplateProfile(
            source_template_docx=str(source),
            front_template={
                "mode": "before_cn_abstract",
                "path": str(front_template_path),
                "anchor": cn_abstract or {},
                "body_child_range": [0, front_end_body_index] if front_end_body_index >= 0 else [],
                "preserve": True,
            },
            front_slot_profile=front_slot_profile,
            section_profiles={
                "body": {
                    "donor": "template_first_chapter_section",
                    "donor_path": str(body_donor_path),
                    "start_anchor": first_chapter or {},
                    "has_header": body_donor["summary"].get("has_header", False),
                    "has_footer": body_donor["summary"].get("has_footer", False),
                    "start_break": "section_break_next_page",
                },
                "anchors": {
                    "cn_abstract": cn_abstract,
                    "en_abstract": en_abstract,
                    "toc": toc_anchor,
                    "first_chapter": first_chapter,
                    "references": references,
                },
                "front_slots": front_slot_profile,
                "page": self._page_profile(body_children),
                "header_footer": self._header_footer_profile(source, relationships),
                "analysis": {
                    "schema_version": PHASE111_TEMPLATE_ANALYSIS_SCHEMA_VERSION,
                    "document_id": document_id,
                    "body_child_count": len(body_children),
                    "block_role_counts": dict(Counter(item["role_hint"] for item in blocks)),
                    "front_slot_summary": front_slot_profile.get("summary", {}),
                    "first_blocks": blocks[:20],
                },
            },
            heading_style_profile=self._heading_profile(blocks, styles),
            abstract_style_profile=self._abstract_profile(blocks, styles),
            keyword_style_profile=self._keyword_profile(blocks, styles),
            body_style_profile=self._body_profile(blocks, styles),
            toc_style_profile=self._toc_profile(blocks, styles),
            table_style_profile=self._table_profile(blocks, styles),
            figure_style_profile=self._figure_profile(blocks, styles),
            reference_style_profile=self._reference_profile(blocks, styles),
            equation_style_profile=self._equation_profile(blocks, styles),
        )
        profile_path = out / "template_profile.json"
        profile.write_json(profile_path)
        analysis_path = out / "template_analysis.json"
        self._write_json(
            analysis_path,
            {
                "schema_version": PHASE111_TEMPLATE_ANALYSIS_SCHEMA_VERSION,
                "document_id": document_id,
                "source_template_docx": str(source),
                "template_profile": str(profile_path),
                "front_matter_template": str(front_template_path),
                "body_section_donor": str(body_donor_path),
                "summary": {
                    "block_count": len(blocks),
                    "cn_abstract_found": cn_abstract is not None,
                    "en_abstract_found": en_abstract is not None,
                    "toc_found": toc_anchor is not None,
                    "first_chapter_found": first_chapter is not None,
                    "reference_found": references is not None,
                    "front_block_count": max(front_end_body_index + 1, 0),
                    "front_slot_summary": front_slot_profile.get("summary", {}),
                },
                "blocks": blocks,
            },
        )
        return profile

    def _front_slot_profile(
        self,
        blocks: list[dict[str, Any]],
        *,
        cn_abstract: dict[str, Any] | None,
        en_abstract: dict[str, Any] | None,
        toc_anchor: dict[str, Any] | None,
        first_chapter: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Return deterministic evidence for template front-matter slots.

        This profile is intentionally descriptive.  The current renderer still
        uses the stable `front_template + append sections` path, while this
        slot map records where a future slot-aware renderer or repair pass can
        safely source cover, abstract, TOC, and body boundary behavior.
        """

        slots: list[dict[str, Any]] = []
        if cn_abstract is not None and int(cn_abstract.get("body_index", 0)) > 0:
            cover_end = int(cn_abstract["body_index"]) - 1
            slots.append(
                {
                    "slot_id": "cover",
                    "role": "cover",
                    "body_child_range": [0, cover_end],
                    "start_body_index": 0,
                    "end_body_index": cover_end,
                    "start_anchor": {},
                    "end_anchor": self._anchor_ref(cn_abstract),
                    "source_policy": "reference_cover_ai_mapped",
                    "header_footer": "none",
                    "page_number": "none",
                    "preserve_template_layout": True,
                }
            )

        front_sequence: list[tuple[str, str, dict[str, Any] | None, str, dict[str, Any]]] = [
            (
                "abstract_cn",
                "abstract_cn",
                cn_abstract,
                "generated_from_source_markdown",
                {"header_footer": "template_best_effort", "page_number": "template_or_roman", "start_break": "page_break"},
            ),
            (
                "abstract_en",
                "abstract_en",
                en_abstract,
                "generated_from_source_markdown",
                {"header_footer": "template_best_effort", "page_number": "template_or_roman", "start_break": "page_break"},
            ),
            (
                "toc",
                "toc",
                toc_anchor,
                "word_toc_field_with_static_fallback",
                {"header_footer": "template_best_effort", "page_number": "template_or_roman", "start_break": "page_break"},
            ),
            (
                "body",
                "body",
                first_chapter,
                "template_first_chapter_section",
                {
                    "header_footer_donor": "template_first_chapter_section",
                    "page_number": "template_body",
                    "start_break": "section_break_next_page",
                },
            ),
        ]
        anchor_items = [(slot_id, role, anchor, source_policy, defaults) for slot_id, role, anchor, source_policy, defaults in front_sequence if anchor is not None]
        for index, (slot_id, role, anchor, source_policy, defaults) in enumerate(anchor_items):
            start_index = int(anchor["body_index"])
            if index + 1 < len(anchor_items):
                end_index = int(anchor_items[index + 1][2]["body_index"]) - 1
            else:
                end_index = start_index
            slot: dict[str, Any] = {
                "slot_id": slot_id,
                "role": role,
                "body_child_range": [start_index, end_index] if end_index >= start_index else [start_index, start_index],
                "start_body_index": start_index,
                "end_body_index": end_index if end_index >= start_index else start_index,
                "start_anchor": self._anchor_ref(anchor),
                "end_anchor": self._anchor_ref(anchor_items[index + 1][2]) if index + 1 < len(anchor_items) else {},
                "source_policy": source_policy,
                "preserve_template_layout": role in {"toc", "body"},
            }
            slot.update(defaults)
            if role == "toc":
                slot["render_mode"] = "word_toc_field_with_static_fallback"
            slots.append(slot)

        role_set = {slot["role"] for slot in slots}
        return {
            "schema_version": PHASE111_FRONT_SLOT_PROFILE_SCHEMA_VERSION,
            "slots": slots,
            "summary": {
                "slot_count": len(slots),
                "cover_detected": "cover" in role_set,
                "abstract_cn_detected": "abstract_cn" in role_set,
                "abstract_en_detected": "abstract_en" in role_set,
                "toc_detected": "toc" in role_set,
                "body_detected": "body" in role_set,
                "detected_roles": [slot["role"] for slot in slots],
            },
        }

    def _anchor_ref(self, block: dict[str, Any] | None) -> dict[str, Any]:
        if not block:
            return {}
        return {
            "body_index": block.get("body_index"),
            "type": block.get("type"),
            "role_hint": block.get("role_hint"),
            "text_preview": block.get("text_preview"),
            "style_id": block.get("style_id"),
        }

    def _scan_blocks(self, body_children: list[Any], styles: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        paragraph_index = 0
        table_index = 0
        for body_index, child in enumerate(body_children):
            local = etree.QName(child).localname
            if local == "p":
                text = self._text_content(child)
                style_id = self._first_xpath(child, "./w:pPr/w:pStyle/@w:val")
                style = styles.get(style_id or "", {})
                xml = etree.tostring(child, encoding="utf-8")
                role_hint = self._role_hint(text, style_id, style, child)
                blocks.append(
                    {
                        "type": "paragraph",
                        "body_index": body_index,
                        "paragraph_index": paragraph_index,
                        "text": text,
                        "text_preview": self._preview(text),
                        "style_id": style_id,
                        "style_name": style.get("name"),
                        "outline_level": style.get("outline_level"),
                        "role_hint": role_hint,
                        "contains_toc_field": bool(child.xpath(".//w:instrText[contains(., 'TOC')]", namespaces=NS)),
                        "contains_math": bool(child.xpath(".//m:oMath | .//m:oMathPara", namespaces=NS)),
                        "contains_drawing": bool(child.xpath(".//w:drawing | .//w:pict", namespaces=NS)),
                        "has_page_break": bool(child.xpath('.//w:br[@w:type="page"] | .//w:lastRenderedPageBreak', namespaces=NS)),
                        "has_section_properties": bool(child.xpath(".//w:sectPr", namespaces=NS)),
                        "paragraph_format": self._paragraph_format(child),
                        "run_format": self._dominant_run_format(child, fallback=style.get("run", {})),
                        "xml_size_bytes": len(xml),
                    }
                )
                paragraph_index += 1
            elif local == "tbl":
                text = self._text_content(child)
                blocks.append(
                    {
                        "type": "table",
                        "body_index": body_index,
                        "table_index": table_index,
                        "text": text,
                        "text_preview": self._preview(text),
                        "role_hint": "template_table",
                        "row_count": len(child.xpath("./w:tr", namespaces=NS)),
                        "column_count": max(
                            [len(row.xpath("./w:tc", namespaces=NS)) for row in child.xpath("./w:tr", namespaces=NS)]
                            or [0]
                        ),
                        "table_format": self._table_format(child, styles),
                    }
                )
                table_index += 1
            elif local == "sdt":
                text = self._text_content(child)
                xml = etree.tostring(child, encoding="utf-8")
                role_hint = self._role_hint(text, None, {}, child)
                contains_toc_field = bool(child.xpath(".//w:instrText[contains(., 'TOC')]", namespaces=NS))
                blocks.append(
                    {
                        "type": "structured_document_tag",
                        "body_index": body_index,
                        "text": text,
                        "text_preview": self._preview(text),
                        "style_id": None,
                        "style_name": None,
                        "outline_level": None,
                        "role_hint": role_hint,
                        "contains_toc_field": contains_toc_field,
                        "contains_math": bool(child.xpath(".//m:oMath | .//m:oMathPara", namespaces=NS)),
                        "contains_drawing": bool(child.xpath(".//w:drawing | .//w:pict", namespaces=NS)),
                        "has_page_break": bool(child.xpath('.//w:br[@w:type="page"] | .//w:lastRenderedPageBreak', namespaces=NS)),
                        "has_section_properties": bool(child.xpath(".//w:sectPr", namespaces=NS)),
                        "paragraph_count": len(child.xpath(".//w:p", namespaces=NS)),
                        "table_count": len(child.xpath(".//w:tbl", namespaces=NS)),
                        "toc_inner_blocks": self._toc_inner_blocks(child, styles) if contains_toc_field else [],
                        "xml_size_bytes": len(xml),
                    }
                )
            elif local == "sectPr":
                blocks.append(
                    {
                        "type": "section_properties",
                        "body_index": body_index,
                        "role_hint": "section_properties",
                        "section_format": self._section_format(child),
                    }
                )
        return blocks

    def _heading_profile(self, blocks: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for role, level in [
            ("heading_1", "chapter_heading_candidate"),
            ("heading_2", "heading_2_candidate"),
            ("heading_3", "heading_3_candidate"),
        ]:
            selected = [block for block in blocks if block.get("role_hint") == level]
            if role in {"heading_2", "heading_3"} and not selected:
                selected = [
                    block
                    for block in blocks
                    if block.get("role_hint") == "subheading_candidate"
                    and self._heading_level_from_text(str(block.get("text") or "")) == int(role[-1])
                ]
            if not selected:
                continue
            style_id = self._dominant([block.get("style_id") for block in selected if block.get("style_id")])
            result[role] = {
                "style_id": style_id,
                "style": styles.get(style_id or "", {}),
                "sample_count": len(selected),
                "examples": [block["text_preview"] for block in selected[:8]],
                "run": self._dominant_format(selected, "run_format"),
                "paragraph": self._dominant_format(selected, "paragraph_format"),
                "text_policy": self._heading_text_policy(selected, role),
            }
        return result

    def _body_profile(self, blocks: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        content_blocks = self._body_content_blocks(blocks)
        selected = [
            block
            for block in content_blocks
            if block.get("type") == "paragraph"
            and block.get("role_hint") == "body_text"
            and len(str(block.get("text") or "")) >= 15
        ]
        style_id = self._dominant([block.get("style_id") for block in selected if block.get("style_id")])
        style = styles.get(style_id or "", {})
        return {
            "style_id": style_id,
            "style": style,
            "sample_count": len(selected),
            "examples": [block["text_preview"] for block in selected[:5]],
            "run": self._dominant_format(selected, "run_format"),
            "paragraph": self._body_paragraph_format(selected, style),
        }

    def _body_content_blocks(self, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        start_index: int | None = None
        end_index: int | None = None
        for index, block in enumerate(blocks):
            if self._is_real_chapter_heading_block(block):
                start_index = index + 1
                break
        if start_index is None:
            return [
                block
                for block in blocks
                if block.get("type") == "paragraph"
                and block.get("role_hint") == "body_text"
                and not self._is_front_matter_block(block)
            ]
        for index in range(start_index, len(blocks)):
            if blocks[index].get("role_hint") == "references_title":
                end_index = index
                break
        return blocks[start_index:end_index]

    def _is_front_matter_block(self, block: dict[str, Any]) -> bool:
        role = str(block.get("role_hint") or "")
        if role in {"cn_abstract_title", "en_abstract_title", "toc_title", "toc_field", "keywords"}:
            return True
        text = str(block.get("text") or block.get("text_preview") or "")
        compact = re.sub(r"\s+", "", text)
        return bool(
            re.search(r"(声明|签字|签名|授权|毕业设计（论文）|本科毕业设计|目录)", compact)
            or compact.lower() == "abstract"
        )

    def _is_real_chapter_heading_block(self, block: dict[str, Any]) -> bool:
        if block.get("type") != "paragraph" or block.get("role_hint") != "chapter_heading_candidate":
            return False
        text = str(block.get("text") or "")
        style_id = block.get("style_id")
        style = {"name": block.get("style_name"), "outline_level": block.get("outline_level")}
        return self._looks_like_chapter_heading(text, style_id if style_id else None, style)

    def _body_paragraph_format(self, selected: list[dict[str, Any]], style: dict[str, Any]) -> dict[str, Any]:
        paragraph = self._dominant_format(selected, "paragraph_format")
        style_paragraph = style.get("paragraph") if isinstance(style.get("paragraph"), dict) else {}
        style_indent = style_paragraph.get("indent") if isinstance(style_paragraph.get("indent"), dict) else {}
        clean_style_indent = {key: value for key, value in style_indent.items() if value is not None}
        if clean_style_indent.get("first_line") is None:
            return paragraph
        result = dict(paragraph)
        result["indent"] = clean_style_indent
        return result

    def _abstract_profile(self, blocks: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        selected = self._front_body_blocks(
            blocks,
            start_roles={"cn_abstract_title", "en_abstract_title"},
            end_roles={"toc_title", "toc_field", "chapter_heading_candidate", "references_title"},
        )
        selected = [
            block
            for block in selected
            if block.get("role_hint") == "body_text"
            and len(str(block.get("text") or "").strip()) >= 5
        ]
        return self._format_profile(selected, styles)

    def _keyword_profile(self, blocks: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        selected = [block for block in blocks if block.get("role_hint") == "keywords"]
        return self._format_profile(selected, styles)

    def _format_profile(self, selected: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        style_id = self._dominant([block.get("style_id") for block in selected if block.get("style_id")])
        return {
            "style_id": style_id,
            "style": styles.get(style_id or "", {}),
            "sample_count": len(selected),
            "examples": [block.get("text_preview") for block in selected[:5]],
            "run": self._dominant_format(selected, "run_format"),
            "paragraph": self._dominant_format(selected, "paragraph_format"),
        }

    def _front_body_blocks(
        self,
        blocks: list[dict[str, Any]],
        *,
        start_roles: set[str],
        end_roles: set[str],
    ) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        in_range = False
        for block in blocks:
            role = str(block.get("role_hint") or "")
            if role in start_roles:
                in_range = True
                continue
            if in_range and role in end_roles:
                in_range = False
            if in_range and block.get("type") == "paragraph":
                result.append(block)
        return result

    def _toc_profile(self, blocks: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        selected = [block for block in blocks if block.get("role_hint") == "toc_title" or block.get("contains_toc_field")]
        inner_blocks = self._toc_profile_blocks(selected)
        title_blocks = [
            block
            for block in inner_blocks
            if block.get("role_hint") == "toc_title"
            or re.sub(r"\s+", "", str(block.get("text") or "")) == "目录"
        ]
        entry_blocks = [block for block in inner_blocks if block.get("toc_level")]
        style_id = self._dominant([block.get("style_id") for block in selected if block.get("style_id")])
        title_profile = self._format_profile(title_blocks, styles)
        entry_profiles = {
            str(level): self._format_profile([block for block in entry_blocks if int(block.get("toc_level") or 0) == level], styles)
            for level in (1, 2, 3)
        }
        return {
            "render_mode": "word_toc_field",
            "style_id": style_id,
            "style": styles.get(style_id or "", {}),
            "sample_count": len(selected),
            "examples": [block.get("text_preview") for block in selected[:8]],
            "title": self._dominant(
                [block.get("text") for block in title_blocks if block.get("text")],
                self._dominant([block.get("text") for block in selected if block.get("role_hint") == "toc_title"], "目  录"),
            ),
            "levels": "1-3",
            "title_profile": title_profile,
            "entry_profiles": entry_profiles,
            "entry_sample_count": len(entry_blocks),
            "run": title_profile.get("run") or self._dominant_format(selected, "run_format"),
            "paragraph": title_profile.get("paragraph") or self._dominant_format(selected, "paragraph_format"),
        }

    def _toc_profile_blocks(self, selected: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for block in selected:
            inner = block.get("toc_inner_blocks")
            if isinstance(inner, list) and inner:
                result.extend([item for item in inner if isinstance(item, dict)])
                continue
            if block.get("type") == "paragraph":
                result.append(block)
        return result

    def _toc_inner_blocks(self, sdt: Any, styles: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for paragraph_index, paragraph in enumerate(sdt.xpath(".//w:p", namespaces=NS)):
            text = self._text_content(paragraph)
            style_id = self._first_xpath(paragraph, "./w:pPr/w:pStyle/@w:val")
            style = styles.get(style_id or "", {})
            role_hint = self._role_hint(text, style_id, style, paragraph)
            toc_level = self._toc_entry_level(style_id, style, text)
            if toc_level and role_hint != "toc_title":
                role_hint = "toc_entry"
            result.append(
                {
                    "type": "paragraph",
                    "paragraph_index": paragraph_index,
                    "text": text,
                    "text_preview": self._preview(text),
                    "style_id": style_id,
                    "style_name": style.get("name"),
                    "outline_level": style.get("outline_level"),
                    "role_hint": role_hint,
                    "toc_level": toc_level,
                    "contains_toc_field": bool(paragraph.xpath(".//w:instrText[contains(., 'TOC')]", namespaces=NS)),
                    "paragraph_format": self._paragraph_format(paragraph),
                    # TOC result paragraphs already carry TOC1/TOC2/TOC3 styles.
                    # Capture only direct run formatting here; otherwise style
                    # defaults such as TOC2 bold/smallCaps become explicit run
                    # overrides and flatten the visible TOC hierarchy.
                    "run_format": self._dominant_run_format(paragraph, fallback={}),
                }
            )
        return result

    def _toc_entry_level(self, style_id: str | None, style: dict[str, Any], text: str) -> int | None:
        style_token = f"{style_id or ''} {style.get('name') or ''}".lower()
        match = re.search(r"\btoc\s*([1-3])\b", style_token)
        if match:
            return int(match.group(1))
        compact = re.sub(r"\s+", "", text or "")
        if not compact or compact == "目录":
            return None
        if re.match(r"^第[一二三四五六七八九十百零〇\d]+章", compact):
            return 1
        numeric = re.match(r"^\d+(?:\.\d+)*", compact)
        if not numeric:
            return None
        return min(numeric.group(0).count(".") + 1, 3)

    def _table_profile(self, blocks: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        selected = [block for block in blocks if block.get("type") == "table"]
        captions = [block for block in blocks if block.get("role_hint") == "table_caption"]
        caption_profile = self._format_profile(captions, styles)
        header_profiles = [
            (block.get("table_format") or {}).get("header_cell_profile") or {}
            for block in selected
            if isinstance(block.get("table_format"), dict)
        ]
        body_profiles = [
            (block.get("table_format") or {}).get("body_cell_profile") or {}
            for block in selected
            if isinstance(block.get("table_format"), dict)
        ]
        return {
            "default_border_model": "three_line_table",
            "style_source": "template_table_style_profile",
            "sample_count": len(selected),
            "examples": [block.get("text_preview") for block in selected[:5]],
            "formats": [block.get("table_format") for block in selected[:5]],
            "caption_profile": caption_profile,
            "caption_sample_count": len(captions),
            "caption_position": "above",
            "keep_with_caption": True,
            "table": self._dominant_table_format(selected),
            "header_cell_profile": self._dominant_nested_profile(header_profiles),
            "body_cell_profile": self._dominant_nested_profile(body_profiles),
        }

    def _figure_profile(self, blocks: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        captions = [block for block in blocks if block.get("role_hint") == "figure_caption"]
        style_id = self._dominant([block.get("style_id") for block in captions if block.get("style_id")])
        return {
            "style_id": style_id,
            "style": styles.get(style_id or "", {}),
            "sample_count": len(captions),
            "examples": [block.get("text_preview") for block in captions[:8]],
            "caption_position": "below",
            "keep_with_caption": True,
            "run": self._dominant_format(captions, "run_format"),
            "paragraph": self._dominant_format(captions, "paragraph_format"),
        }

    def _reference_profile(self, blocks: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        refs_title = [block for block in blocks if block.get("role_hint") == "references_title"]
        entries = self._reference_entry_blocks(blocks)
        title_profile = self._format_profile(refs_title, styles)
        entry_profile = self._format_profile(entries, styles)
        title_style_id = title_profile.get("style_id")
        return {
            "content_edit": "forbidden",
            "title": refs_title[0]["text"] if refs_title else "参考文献",
            "style_id": title_style_id,
            "style": styles.get(title_style_id or "", {}),
            "title_sample_count": len(refs_title),
            "title_profile": title_profile,
            "entry_sample_count": len(entries),
            "examples": [block.get("text_preview") for block in entries[:8]],
            "entry_profile": entry_profile,
            "run": title_profile.get("run", {}),
            "paragraph": title_profile.get("paragraph", {}),
        }

    def _reference_entry_blocks(self, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        explicit_entries = [block for block in blocks if block.get("role_hint") == "reference_entry_candidate"]
        if explicit_entries:
            return explicit_entries
        start_index: int | None = None
        for index, block in enumerate(blocks):
            if block.get("role_hint") == "references_title":
                start_index = index + 1
                break
        if start_index is None:
            return []
        entries: list[dict[str, Any]] = []
        for block in blocks[start_index:]:
            if block.get("type") != "paragraph":
                if entries:
                    break
                continue
            role = str(block.get("role_hint") or "")
            if role in {"section_properties", "chapter_heading_candidate", "heading_2_candidate", "heading_3_candidate"}:
                break
            text = str(block.get("text") or "").strip()
            if not text:
                continue
            if role in {"body_text", "reference_entry_candidate"}:
                entries.append(block)
        return entries

    def _equation_profile(self, blocks: list[dict[str, Any]], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        equations = [block for block in blocks if block.get("contains_math")]
        style_id = self._dominant([block.get("style_id") for block in equations if block.get("style_id")])
        return {
            "mode": "weak_preserve",
            "block_equation_render": "image_or_placeholder",
            "inline_equation_render": "plain_text",
            "content_edit": "forbidden",
            "style_id": style_id,
            "style": styles.get(style_id or "", {}),
            "sample_count": len(equations),
            "examples": [block.get("text_preview") for block in equations[:5]],
        }

    def _body_section_donor(
        self,
        body_children: list[Any],
        first_chapter: dict[str, Any] | None,
        relationships: dict[str, dict[str, Any]],
        source: Path,
    ) -> dict[str, Any]:
        start_index = int(first_chapter["body_index"]) if first_chapter else 0
        donor_node = None
        for child in body_children[start_index:]:
            sect_pr = child.find(".//w:sectPr", namespaces=NS)
            if sect_pr is not None:
                donor_node = sect_pr
                break
        if donor_node is None:
            for child in reversed(body_children):
                if etree.QName(child).localname == "sectPr":
                    donor_node = child
                    break
        section_xml = (
            etree.tostring(donor_node, encoding="unicode", pretty_print=True) if donor_node is not None else ""
        )
        header_ids = re.findall(r'r:id="([^"]+)"', section_xml)
        header_targets = [relationships.get(rel_id, {}) for rel_id in header_ids]
        return {
            "schema_version": PHASE111_BODY_SECTION_DONOR_SCHEMA_VERSION,
            "source_template_docx": str(source),
            "start_anchor": first_chapter or {},
            "section_xml": section_xml,
            "relationships": header_targets,
            "summary": {
                "has_section_xml": bool(section_xml),
                "has_header": any("header" in str(item.get("type", "")) for item in header_targets),
                "has_footer": any("footer" in str(item.get("type", "")) for item in header_targets),
                "relationship_count": len(header_targets),
            },
        }

    def _write_docx_subset(self, source: Path, body_children: list[Any], out_docx: Path, *, end_body_index: int) -> None:
        out_docx.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(source, "r") as zf:
            entries = {name: zf.read(name) for name in zf.namelist()}
        document_xml = entries.get("word/document.xml")
        if document_xml is None:
            raise FileNotFoundError("DOCX is missing word/document.xml")
        root = etree.fromstring(document_xml)
        body = root.find(".//w:body", namespaces=NS)
        if body is not None:
            for child in list(body):
                body.remove(child)
            selected = body_children[: end_body_index + 1] if end_body_index >= 0 else []
            for child in selected:
                body.append(etree.fromstring(etree.tostring(child)))
            tail_sect = self._tail_section(body_children)
            if tail_sect is not None:
                body.append(etree.fromstring(etree.tostring(tail_sect)))
        entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
        with zipfile.ZipFile(out_docx, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries.items():
                zf.writestr(name, data)

    def _tail_section(self, body_children: list[Any]) -> Any | None:
        for child in reversed(body_children):
            if etree.QName(child).localname == "sectPr":
                return child
            sect_pr = child.find(".//w:sectPr", namespaces=NS)
            if sect_pr is not None:
                return sect_pr
        return None

    def _page_profile(self, body_children: list[Any]) -> dict[str, Any]:
        sections = []
        for body_index, child in enumerate(body_children):
            local = etree.QName(child).localname
            candidates = [child] if local == "sectPr" else child.xpath(".//w:sectPr", namespaces=NS)
            for section in candidates:
                profile = self._section_format(section)
                profile["body_index"] = body_index
                sections.append(profile)
        return {
            "section_count": len(sections),
            "sections": sections,
            "first_section": sections[0] if sections else {},
            "body_section": sections[-1] if sections else {},
        }

    def _header_footer_profile(self, source: Path, relationships: dict[str, dict[str, Any]]) -> dict[str, Any]:
        parts: list[dict[str, Any]] = []
        with zipfile.ZipFile(source, "r") as zf:
            for name in sorted(zf.namelist()):
                if not re.match(r"word/(header|footer)\d*\.xml$", name):
                    continue
                root = etree.fromstring(zf.read(name))
                parts.append(
                    {
                        "part_name": name,
                        "kind": "header" if "/header" in name else "footer",
                        "text_preview": self._preview(self._text_content(root)),
                        "paragraph_count": len(root.xpath(".//w:p", namespaces=NS)),
                        "table_count": len(root.xpath(".//w:tbl", namespaces=NS)),
                    }
                )
        return {
            "part_count": len(parts),
            "parts": parts,
            "document_relationships": [
                item
                for item in relationships.values()
                if "header" in str(item.get("type", "")) or "footer" in str(item.get("type", ""))
            ],
        }

    def _read_styles(self, source: Path) -> dict[str, dict[str, Any]]:
        try:
            raw = self._read_zip_bytes(source, "word/styles.xml")
        except KeyError:
            return {}
        root = etree.fromstring(raw)
        styles: dict[str, dict[str, Any]] = {}
        for style in root.xpath(".//w:style", namespaces=NS):
            style_id = str(style.get(f"{{{W_NS}}}styleId") or "")
            if not style_id:
                continue
            p_pr = style.find("w:pPr", namespaces=NS)
            r_pr = style.find("w:rPr", namespaces=NS)
            outline = self._first_xpath(style, "./w:pPr/w:outlineLvl/@w:val")
            styles[style_id] = {
                "style_id": style_id,
                "type": style.get(f"{{{W_NS}}}type"),
                "default": str(style.get(f"{{{W_NS}}}default") or "").lower() in {"1", "true"},
                "name": self._first_xpath(style, "./w:name/@w:val"),
                "based_on": self._first_xpath(style, "./w:basedOn/@w:val"),
                "next": self._first_xpath(style, "./w:next/@w:val"),
                "outline_level": int(outline) if outline and outline.isdigit() else None,
                "paragraph": self._paragraph_format_from_pr(p_pr),
                "run": self._run_format_from_pr(r_pr),
            }
        return styles

    def _read_relationships(self, source: Path) -> dict[str, dict[str, Any]]:
        try:
            raw = self._read_zip_bytes(source, "word/_rels/document.xml.rels")
        except KeyError:
            return {}
        root = etree.fromstring(raw)
        rels: dict[str, dict[str, Any]] = {}
        for rel in root.xpath(".//rel:Relationship", namespaces=NS):
            rel_id = str(rel.get("Id") or "")
            target = str(rel.get("Target") or "")
            rels[rel_id] = {
                "id": rel_id,
                "type": rel.get("Type"),
                "target": target,
                "target_part": f"word/{target}" if not target.startswith("word/") and not target.startswith("/") else target.lstrip("/"),
                "target_mode": rel.get("TargetMode"),
            }
        return rels

    def _section_format(self, sect_pr: Any) -> dict[str, Any]:
        pg_sz = sect_pr.find("w:pgSz", namespaces=NS)
        pg_mar = sect_pr.find("w:pgMar", namespaces=NS)
        pg_num = sect_pr.find("w:pgNumType", namespaces=NS)
        return {
            "type": self._first_xpath(sect_pr, "./w:type/@w:val"),
            "page_size": {
                "width_dxa": self._int_attr(pg_sz, "w"),
                "height_dxa": self._int_attr(pg_sz, "h"),
                "orientation": self._attr(pg_sz, "orient"),
            },
            "page_margin": {
                "top": self._int_attr(pg_mar, "top"),
                "right": self._int_attr(pg_mar, "right"),
                "bottom": self._int_attr(pg_mar, "bottom"),
                "left": self._int_attr(pg_mar, "left"),
                "header": self._int_attr(pg_mar, "header"),
                "footer": self._int_attr(pg_mar, "footer"),
                "gutter": self._int_attr(pg_mar, "gutter"),
            },
            "page_numbering": {
                "format": self._attr(pg_num, "fmt"),
                "start": self._int_attr(pg_num, "start"),
            },
            "header_references": [
                {"type": ref.get(f"{{{W_NS}}}type"), "r_id": ref.get(f"{{{R_NS}}}id")}
                for ref in sect_pr.xpath("./w:headerReference", namespaces=NS)
            ],
            "footer_references": [
                {"type": ref.get(f"{{{W_NS}}}type"), "r_id": ref.get(f"{{{R_NS}}}id")}
                for ref in sect_pr.xpath("./w:footerReference", namespaces=NS)
            ],
            "title_page": bool(sect_pr.xpath("./w:titlePg", namespaces=NS)),
        }

    def _paragraph_format(self, paragraph: Any) -> dict[str, Any]:
        return self._paragraph_format_from_pr(paragraph.find("w:pPr", namespaces=NS))

    def _paragraph_format_from_pr(self, p_pr: Any | None) -> dict[str, Any]:
        if p_pr is None:
            return {}
        spacing = p_pr.find("w:spacing", namespaces=NS)
        ind = p_pr.find("w:ind", namespaces=NS)
        return {
            "alignment": self._first_xpath(p_pr, "./w:jc/@w:val"),
            "spacing": {
                "before": self._int_attr(spacing, "before"),
                "beforeAutospacing": self._int_attr(spacing, "beforeAutospacing"),
                "after": self._int_attr(spacing, "after"),
                "afterAutospacing": self._int_attr(spacing, "afterAutospacing"),
                "line": self._attr(spacing, "line"),
                "line_rule": self._attr(spacing, "lineRule"),
            },
            "indent": {
                "first_line": self._int_attr(ind, "firstLine"),
                "left": self._int_attr(ind, "left"),
                "right": self._int_attr(ind, "right"),
                "hanging": self._int_attr(ind, "hanging"),
            },
            "page_break_before": bool(p_pr.xpath("./w:pageBreakBefore", namespaces=NS)),
            "keep_next": bool(p_pr.xpath("./w:keepNext", namespaces=NS)),
            "keep_lines": bool(p_pr.xpath("./w:keepLines", namespaces=NS)),
            "tabs": self._tabs_format(p_pr),
        }

    def _tabs_format(self, p_pr: Any) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for tab in p_pr.xpath("./w:tabs/w:tab", namespaces=NS):
            item = {
                "val": self._attr(tab, "val"),
                "leader": self._attr(tab, "leader"),
                "pos": self._int_attr(tab, "pos"),
            }
            if any(value is not None for value in item.values()):
                result.append(item)
        return result

    def _dominant_run_format(self, paragraph: Any, *, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
        runs = paragraph.xpath(".//w:r[.//w:t or .//w:delText]", namespaces=NS)
        if not runs:
            runs = paragraph.xpath(".//w:r", namespaces=NS)
        samples = [self._run_format_from_pr(run.find("w:rPr", namespaces=NS)) for run in runs]
        result: dict[str, Any] = {}
        fallback = fallback or {}
        for key in ["font_ascii", "font_east_asia", "font_hint", "size_half_points", "bold", "italic", "underline", "color"]:
            if key in {"bold", "italic"} and samples:
                inherited = fallback.get(key)
                base = inherited if inherited is not None else False
                result[key] = self._dominant([sample.get(key) if sample.get(key) is not None else base for sample in samples], base)
            else:
                result[key] = self._dominant([sample.get(key) for sample in samples if sample.get(key) is not None], fallback.get(key))
        return result

    def _run_format_from_pr(self, r_pr: Any | None) -> dict[str, Any]:
        if r_pr is None:
            return {}
        fonts = r_pr.find("w:rFonts", namespaces=NS)
        sz = r_pr.find("w:sz", namespaces=NS)
        color = r_pr.find("w:color", namespaces=NS)
        return {
            "font_ascii": self._attr(fonts, "ascii"),
            "font_east_asia": self._attr(fonts, "eastAsia"),
            "font_hint": self._attr(fonts, "hint"),
            "size_half_points": self._int_attr(sz, "val"),
            "bold": self._toggle_value(r_pr, "b"),
            "italic": self._toggle_value(r_pr, "i"),
            "caps": self._toggle_value(r_pr, "caps"),
            "small_caps": self._toggle_value(r_pr, "smallCaps"),
            "underline": self._first_xpath(r_pr, "./w:u/@w:val"),
            "color": self._attr(color, "val"),
        }

    def _toggle_value(self, r_pr: Any, local_name: str) -> bool | None:
        toggle = r_pr.find(f"w:{local_name}", namespaces=NS)
        if toggle is None:
            return None
        value = str(self._attr(toggle, "val") or "").strip().lower()
        if value in {"0", "false", "off", "none"}:
            return False
        return True

    def _table_format(self, table: Any, styles: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
        tbl_pr = table.find("w:tblPr", namespaces=NS)
        styles = styles or {}
        width = tbl_pr.find("w:tblW", namespaces=NS) if tbl_pr is not None else None
        rows = table.xpath("./w:tr", namespaces=NS)
        header_cells = rows[0].xpath("./w:tc", namespaces=NS) if rows else []
        body_cells = [cell for row in rows[1:] for cell in row.xpath("./w:tc", namespaces=NS)]
        return {
            "style_id": self._first_xpath(tbl_pr, "./w:tblStyle/@w:val") if tbl_pr is not None else None,
            "alignment": self._first_xpath(tbl_pr, "./w:jc/@w:val") if tbl_pr is not None else None,
            "width": {
                "type": self._attr(width, "type"),
                "value": self._attr(width, "w"),
            },
            "borders": self._borders_format(tbl_pr.find("w:tblBorders", namespaces=NS) if tbl_pr is not None else None),
            "column_widths": self._table_column_widths(table),
            "row_height": self._row_height_format(rows[0] if rows else None),
            "cell_margin": self._cell_margin_format(table),
            "header_cell_profile": self._cell_profile(header_cells, styles),
            "body_cell_profile": self._cell_profile(body_cells or header_cells, styles),
        }

    def _table_column_widths(self, table: Any) -> list[int]:
        grid_widths = [
            self._int_attr(col, "w")
            for col in table.xpath("./w:tblGrid/w:gridCol", namespaces=NS)
            if self._int_attr(col, "w") is not None
        ]
        if grid_widths:
            return grid_widths
        first_row = table.find("./w:tr", namespaces=NS)
        if first_row is None:
            return []
        return [
            self._int_attr(width, "w")
            for width in first_row.xpath("./w:tc/w:tcPr/w:tcW", namespaces=NS)
            if self._int_attr(width, "w") is not None
        ]

    def _dominant_table_format(self, selected: list[dict[str, Any]]) -> dict[str, Any]:
        formats = [block.get("table_format") or {} for block in selected]
        return {
            "style_id": self._dominant([item.get("style_id") for item in formats if item.get("style_id")]),
            "alignment": self._dominant([item.get("alignment") for item in formats if item.get("alignment")], "center"),
            "width": self._dominant([item.get("width") for item in formats if item.get("width")]),
            "borders": self._dominant([item.get("borders") for item in formats if item.get("borders")]),
            "column_widths": self._dominant([item.get("column_widths") for item in formats if item.get("column_widths")]),
            "row_height": self._dominant([item.get("row_height") for item in formats if item.get("row_height")]),
            "cell_margin": self._dominant([item.get("cell_margin") for item in formats if item.get("cell_margin")]),
        }

    def _dominant_nested_profile(self, profiles: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "sample_count": sum(int(item.get("sample_count") or 0) for item in profiles if isinstance(item, dict)),
            "paragraph": self._dominant([item.get("paragraph") for item in profiles if isinstance(item, dict) and item.get("paragraph")], {}),
            "run": self._dominant([item.get("run") for item in profiles if isinstance(item, dict) and item.get("run")], {}),
        }

    def _borders_format(self, borders: Any | None) -> dict[str, dict[str, str | None]]:
        if borders is None:
            return {}
        result: dict[str, dict[str, str | None]] = {}
        for name in ("top", "left", "bottom", "right", "insideH", "insideV"):
            edge = borders.find(f"w:{name}", namespaces=NS)
            if edge is not None:
                result[name] = {
                    "val": self._attr(edge, "val"),
                    "sz": self._attr(edge, "sz"),
                    "space": self._attr(edge, "space"),
                    "color": self._attr(edge, "color"),
                }
        return result

    def _row_height_format(self, row: Any | None) -> dict[str, str | None]:
        if row is None:
            return {}
        height = row.find("./w:trPr/w:trHeight", namespaces=NS)
        return {
            "val": self._attr(height, "val"),
            "hRule": self._attr(height, "hRule"),
        }

    def _cell_margin_format(self, table: Any) -> dict[str, dict[str, str | None]]:
        first_margin = table.find(".//w:tc/w:tcPr/w:tcMar", namespaces=NS)
        if first_margin is None:
            tbl_margin = table.find("./w:tblPr/w:tblCellMar", namespaces=NS)
            first_margin = tbl_margin
        if first_margin is None:
            return {}
        result: dict[str, dict[str, str | None]] = {}
        for name in ("top", "left", "bottom", "right"):
            edge = first_margin.find(f"w:{name}", namespaces=NS)
            if edge is not None:
                result[name] = {
                    "w": self._attr(edge, "w"),
                    "type": self._attr(edge, "type"),
                }
        return result

    def _cell_profile(self, cells: list[Any], styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        paragraphs: list[dict[str, Any]] = []
        fallback = self._default_paragraph_run_style(styles)
        for cell in cells:
            for paragraph in cell.xpath(".//w:p", namespaces=NS):
                text = self._text_content(paragraph).strip()
                if not text:
                    continue
                paragraphs.append(
                    {
                        "paragraph_format": self._paragraph_format(paragraph),
                        "run_format": self._dominant_run_format(paragraph, fallback=fallback),
                    }
                )
        return {
            "sample_count": len(paragraphs),
            "paragraph": self._dominant_format(paragraphs, "paragraph_format"),
            "run": self._dominant_format(paragraphs, "run_format"),
        }

    def _default_paragraph_run_style(self, styles: dict[str, dict[str, Any]]) -> dict[str, Any]:
        for style in styles.values():
            if style.get("type") == "paragraph" and style.get("default"):
                return dict(style.get("run") or {})
        for style in styles.values():
            if style.get("type") == "paragraph" and str(style.get("name") or "").lower() == "normal":
                return dict(style.get("run") or {})
        return dict((styles.get("Normal") or styles.get("a") or {}).get("run") or {})

    def _role_hint(self, text: str, style_id: str | None, style: dict[str, Any], paragraph: Any) -> str:
        compact = re.sub(r"\s+", "", text or "")
        style_token = f"{style_id or ''} {style.get('name') or ''}".lower()
        outline = style.get("outline_level")
        if compact in {"摘要", "中文摘要"}:
            return "cn_abstract_title"
        if compact.lower() == "abstract":
            return "en_abstract_title"
        if compact in {"目录"}:
            return "toc_title"
        if compact == "参考文献":
            return "references_title"
        if re.match(r"^(关键词|关键字|Key\s*words?|Keywords?)[:：]", text or "", re.I):
            return "keywords"
        if paragraph.xpath(".//w:instrText[contains(., 'TOC')]", namespaces=NS):
            return "toc_field"
        if self._looks_like_chapter_heading(text, style_id, style):
            return "chapter_heading_candidate"
        numeric_heading = self._heading_level_from_text(text)
        if numeric_heading in {2, 3} or outline in {1, 2}:
            return f"heading_{numeric_heading if numeric_heading in {2, 3} else int(outline) + 1}_candidate"
        if re.match(r"^(图|Figure)\s*\d+", text or "", re.I):
            return "figure_caption"
        if re.match(r"^(表|Table)\s*\d+", text or "", re.I):
            return "table_caption"
        if re.match(r"^\[\d+\]", compact):
            return "reference_entry_candidate"
        if paragraph.xpath(".//m:oMath | .//m:oMathPara", namespaces=NS):
            return "equation_object"
        if paragraph.xpath(".//w:drawing | .//w:pict", namespaces=NS):
            return "figure_object"
        if re.search(r"\bheading\s*1\b", style_token) or re.search(r"(^|[^0-9])标题\s*1([^0-9]|$)", style_token):
            return "chapter_heading_candidate"
        if re.search(r"\bheading\s*2\b", style_token) or re.search(r"(^|[^0-9])标题\s*2([^0-9]|$)", style_token):
            return "heading_2_candidate"
        if re.search(r"\bheading\s*3\b", style_token) or re.search(r"(^|[^0-9])标题\s*3([^0-9]|$)", style_token):
            return "heading_3_candidate"
        return "body_text"

    def _looks_like_chapter_heading(self, text: str, style_id: str | None, style: dict[str, Any]) -> bool:
        value = str(text or "").strip()
        compact = re.sub(r"\s+", "", value)
        if not compact:
            return False
        outline = style.get("outline_level")
        if outline == 0:
            return True
        style_token = f"{style_id or ''} {style.get('name') or ''}".lower()
        if re.search(r"\bheading\s*1\b", style_token) or re.search(r"(^|[^0-9])标题\s*1([^0-9]|$)", style_token):
            return True
        if not re.match(r"^第[一二三四五六七八九十百零〇\d]+章", compact):
            return False
        if len(compact) > 40 or re.search(r"[。！？!?；;：:]", value):
            return False
        return True

    def _heading_level_from_text(self, text: str) -> int | None:
        compact = re.sub(r"\s+", "", text or "")
        match = re.match(r"^\d+(?:\.\d+)+", compact)
        if not match:
            return None
        return min(match.group(0).count(".") + 1, 6)

    def _heading_text_policy(self, selected: list[dict[str, Any]], role: str) -> dict[str, Any]:
        examples = [str(block.get("text") or "") for block in selected if block.get("text")]
        if role == "heading_1":
            return {
                "visible_prefix": "preserve_or_generate_chapter_prefix",
                "examples": examples[:5],
                "uses_chapter_prefix": any(re.match(r"^\s*第.+章", item) for item in examples),
            }
        separators = []
        for item in examples:
            match = re.match(r"^\s*\d+(?:\.\d+)+(\s*)\S+", item)
            if match:
                separators.append("space" if match.group(1) else "none")
        return {
            "number_title_separator": self._dominant(separators, "preserve"),
            "examples": examples[:5],
        }

    def _dominant_format(self, blocks: list[dict[str, Any]], key: str) -> dict[str, Any]:
        samples = [block.get(key) or {} for block in blocks]
        keys = sorted({sample_key for sample in samples for sample_key in sample.keys()})
        result: dict[str, Any] = {}
        for sample_key in keys:
            if sample_key in {"bold", "italic"}:
                values = [sample.get(sample_key) if sample.get(sample_key) is not None else False for sample in samples]
            else:
                values = [sample.get(sample_key) for sample in samples if sample.get(sample_key) is not None]
            if any(isinstance(value, dict) for value in values):
                nested_keys = sorted(
                    {
                        nested_key
                        for value in values
                        if isinstance(value, dict)
                        for nested_key in value.keys()
                    }
                )
                result[sample_key] = {
                    nested_key: self._dominant(
                        [
                            value.get(nested_key)
                            for value in values
                            if isinstance(value, dict) and value.get(nested_key) is not None
                        ]
                    )
                    for nested_key in nested_keys
                }
            else:
                result[sample_key] = self._dominant(values)
        return result

    def _read_zip_bytes(self, source: Path, part_name: str) -> bytes:
        with zipfile.ZipFile(source) as zf:
            return zf.read(part_name)

    def _text_content(self, node: Any) -> str:
        return "".join(str(item) for item in node.xpath(".//w:t/text() | .//m:t/text()", namespaces=NS))

    def _first_block(self, blocks: list[dict[str, Any]], predicate: Any) -> dict[str, Any] | None:
        for block in blocks:
            if predicate(block):
                return {
                    "body_index": block.get("body_index"),
                    "type": block.get("type"),
                    "role_hint": block.get("role_hint"),
                    "text": block.get("text"),
                    "text_preview": block.get("text_preview"),
                    "style_id": block.get("style_id"),
                }
        return None

    def _first_xpath(self, node: Any, expression: str) -> str | None:
        values = node.xpath(expression, namespaces=NS)
        if not values:
            return None
        return str(values[0])

    def _attr(self, node: Any | None, local: str, namespace: str = W_NS) -> str | None:
        if node is None:
            return None
        return node.get(f"{{{namespace}}}{local}")

    def _int_attr(self, node: Any | None, local: str, namespace: str = W_NS) -> int | None:
        value = self._attr(node, local, namespace)
        try:
            return int(value) if value is not None else None
        except ValueError:
            return None

    def _dominant(self, values: list[Any], fallback: Any = None) -> Any:
        clean = [value for value in values if value is not None]
        if not clean:
            return fallback
        if any(isinstance(value, (dict, list)) for value in clean):
            serialized = [json.dumps(value, ensure_ascii=False, sort_keys=True) for value in clean]
            selected = self._dominant(serialized, None)
            return json.loads(selected) if selected else fallback
        counts = Counter(clean)
        return sorted(counts.items(), key=lambda item: (-item[1], str(item[0])))[0][0]

    def _preview(self, text: str | None, limit: int = 120) -> str:
        compact = re.sub(r"\s+", " ", text or "").strip()
        return compact if len(compact) <= limit else compact[: limit - 1] + "…"

    def _write_json(self, path: Path, payload: dict[str, Any]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
