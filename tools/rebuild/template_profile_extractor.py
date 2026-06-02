"""Phase 110 template profile and style-atlas extraction.

The extractor consumes the read-only OpenXML inventory and turns a reference
DOCX into deterministic template evidence for later skeleton generation.  It
does not mutate DOCX packages and keeps only previews, hashes, counters, and
style/page-rule metadata.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .openxml_inventory import OpenXmlInventory

PHASE110_TEMPLATE_PROFILE_SCHEMA_VERSION = "phase110_template_profile.v1"
STYLE_ATLAS_SCHEMA_VERSION = "style_atlas.v1"
PHASE110_TEMPLATE_SLOTS_SCHEMA_VERSION = "phase110_template_slots.v1"


@dataclass(frozen=True)
class StyleAtlas:
    schema_version: str
    template_document_id: str
    template_path: str
    template_hash: str | None
    styles: dict[str, dict[str, Any]] = field(default_factory=dict)
    role_styles: dict[str, str | None] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StyleAtlas":
        if data.get("schema_version") != STYLE_ATLAS_SCHEMA_VERSION:
            raise ValueError("unsupported style atlas schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "StyleAtlas":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass(frozen=True)
class Phase110TemplateProfile:
    schema_version: str
    template_document_id: str
    template_path: str
    template_hash: str | None
    page: dict[str, Any] = field(default_factory=dict)
    sections: list[dict[str, Any]] = field(default_factory=list)
    header_footer: dict[str, Any] = field(default_factory=dict)
    slots: list[dict[str, Any]] = field(default_factory=list)
    style_roles: dict[str, str | None] = field(default_factory=dict)
    observed_structure: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Phase110TemplateProfile":
        if data.get("schema_version") != PHASE110_TEMPLATE_PROFILE_SCHEMA_VERSION:
            raise ValueError("unsupported phase110 template profile schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "Phase110TemplateProfile":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class TemplateProfileExtractor:
    """Extract Phase110 template profile, style atlas, and slot candidates."""

    def extract(
        self,
        inventory: OpenXmlInventory | dict[str, Any] | str | Path,
        *,
        template_document_id: str | None = None,
        profile_out: str | Path | None = None,
        style_atlas_out: str | Path | None = None,
        slots_out: str | Path | None = None,
    ) -> tuple[Phase110TemplateProfile, StyleAtlas, dict[str, Any]]:
        inv = _coerce_inventory(inventory)
        document_id = template_document_id or inv.document_id
        styles = _styles_by_id(inv)
        usage = _style_usage(inv)
        role_styles = _infer_role_styles(styles, usage)
        block_roles = [_block_role(child, role_styles) for child in inv.body.get("children", [])]
        effective_formats = _effective_format_profile(inv, block_roles, role_styles, styles)
        heading_numbering = _heading_numbering_profile(inv, block_roles, role_styles)
        heading_text_patterns = _heading_text_pattern_profile(inv, block_roles, role_styles)
        slots = _slot_candidates(inv, block_roles, role_styles)
        style_atlas = StyleAtlas(
            schema_version=STYLE_ATLAS_SCHEMA_VERSION,
            template_document_id=document_id,
            template_path=inv.docx_path,
            template_hash=inv.docx_hash,
            styles=styles,
            role_styles=role_styles,
            usage=usage,
            summary={
                "style_count": len(styles),
                "used_style_count": len(usage.get("used_styles", {})),
                "role_style_count": sum(1 for value in role_styles.values() if value),
            },
        )
        profile = Phase110TemplateProfile(
            schema_version=PHASE110_TEMPLATE_PROFILE_SCHEMA_VERSION,
            template_document_id=document_id,
            template_path=inv.docx_path,
            template_hash=inv.docx_hash,
            page=_page_profile(inv),
            sections=_section_profiles(inv),
            header_footer=_header_footer_profile(inv),
            slots=slots,
            style_roles=role_styles,
            observed_structure={
                **_observed_structure(inv, block_roles, usage),
                "effective_formats": effective_formats,
                "heading_numbering": heading_numbering,
                "heading_text_patterns": heading_text_patterns,
            },
            summary={
                "slot_count": len(slots),
                "section_count": len(inv.sections),
                "style_count": len(styles),
                "header_footer_part_count": inv.headers_footers.get("part_count", 0),
                "body_child_count": inv.coverage.get("body_child_count", 0),
                "template_inventory_schema": inv.schema_version,
                "effective_format_role_count": len(effective_formats),
                "heading_numbering_role_count": len(heading_numbering),
                "heading_text_pattern_role_count": len(heading_text_patterns),
            },
        )
        slots_artifact = _slots_artifact(inv, document_id, slots)
        if profile_out:
            profile.write_json(profile_out)
        if style_atlas_out:
            style_atlas.write_json(style_atlas_out)
        if slots_out:
            output = Path(slots_out)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(slots_artifact, ensure_ascii=False, indent=2), encoding="utf-8")
        return profile, style_atlas, slots_artifact


def _coerce_inventory(value: OpenXmlInventory | dict[str, Any] | str | Path) -> OpenXmlInventory:
    if isinstance(value, OpenXmlInventory):
        return value
    if isinstance(value, (str, Path)):
        return OpenXmlInventory.read_json(value)
    return OpenXmlInventory.from_dict(dict(value))


def _styles_by_id(inv: OpenXmlInventory) -> dict[str, dict[str, Any]]:
    styles: dict[str, dict[str, Any]] = {}
    for style in inv.styles.get("styles", []):
        style_id = style.get("style_id")
        if not style_id:
            continue
        styles[str(style_id)] = {
            "style_id": style_id,
            "type": style.get("type"),
            "name": style.get("name"),
            "based_on": style.get("based_on"),
            "next": style.get("next"),
            "outline_level": style.get("outline_level"),
            "paragraph": style.get("paragraph") or {},
            "run": style.get("run") or {},
            "effective": _effective_style_summary(style),
        }
    return styles


def _effective_style_summary(style: dict[str, Any]) -> dict[str, Any]:
    run = dict(style.get("run") or {})
    paragraph = dict(style.get("paragraph") or {})
    return {
        "font_ascii": run.get("font_ascii"),
        "font_east_asia": run.get("font_east_asia"),
        "size_half_points": run.get("size_half_points"),
        "bold": run.get("bold"),
        "italic": run.get("italic"),
        "alignment": paragraph.get("alignment"),
        "spacing": paragraph.get("spacing") or {},
        "indent": paragraph.get("indent") or {},
        "outline_level": style.get("outline_level"),
    }


def _style_usage(inv: OpenXmlInventory) -> dict[str, Any]:
    used_styles: dict[str, int] = {}
    examples: dict[str, list[dict[str, Any]]] = {}
    direct_format_counts = {
        "paragraph_alignment": 0,
        "paragraph_spacing": 0,
        "paragraph_indent": 0,
        "direct_run_properties": 0,
    }
    for child in inv.body.get("children", []):
        style_id = child.get("style_id")
        if style_id:
            used_styles[style_id] = used_styles.get(style_id, 0) + 1
            examples.setdefault(style_id, [])
            if len(examples[style_id]) < 3:
                examples[style_id].append(
                    {
                        "block_ref": child.get("block_ref"),
                        "body_child_index": child.get("body_child_index"),
                        "text_preview": child.get("text_preview"),
                    }
                )
        props = child.get("paragraph_properties") or {}
        if props.get("alignment"):
            direct_format_counts["paragraph_alignment"] += 1
        spacing = props.get("spacing") or {}
        if any(value is not None for value in spacing.values()):
            direct_format_counts["paragraph_spacing"] += 1
        indent = props.get("indent") or {}
        if any(value is not None for value in indent.values()):
            direct_format_counts["paragraph_indent"] += 1
        if (child.get("run_summary") or {}).get("has_direct_run_properties"):
            direct_format_counts["direct_run_properties"] += 1
    return {
        "used_styles": used_styles,
        "examples": examples,
        "direct_format_counts": direct_format_counts,
        "unstyled_paragraph_count": sum(
            1 for child in inv.body.get("children", []) if child.get("kind") == "paragraph" and not child.get("style_id")
        ),
    }


def _effective_format_profile(
    inv: OpenXmlInventory,
    block_roles: list[dict[str, Any]],
    role_styles: dict[str, str | None],
    styles: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Infer role-level effective run/paragraph formats from real template use.

    Style definitions alone are often insufficient for Word templates because
    samples may carry direct run formatting.  This profile samples actual body
    blocks and records the dominant font/size/bold/spacing values for each role.
    """

    children = list(inv.body.get("children", []))
    roles: dict[str, dict[str, Any]] = {}
    role_to_style = {
        "body": role_styles.get("body"),
        "heading_1": role_styles.get("heading_1"),
        "heading_2": role_styles.get("heading_2"),
        "heading_3": role_styles.get("heading_3"),
        "toc": role_styles.get("toc"),
        "figure_caption": role_styles.get("figure_caption"),
        "table_caption": role_styles.get("table_caption"),
        "references": role_styles.get("references"),
    }
    for role, style_id in role_to_style.items():
        selected: list[dict[str, Any]] = []
        for idx, child in enumerate(children):
            block_role = block_roles[idx].get("role") if idx < len(block_roles) else None
            text = str(child.get("text_preview") or "").strip()
            if not text or child.get("kind") != "paragraph":
                continue
            if role == "body":
                if _is_body_format_candidate(child, block_role, style_id):
                    selected.append(child)
            elif role.startswith("heading_") and style_id:
                if child.get("style_id") == style_id:
                    selected.append(child)
            elif block_role == role or (style_id and child.get("style_id") == style_id):
                selected.append(child)
        if role == "body" and not selected:
            selected = [
                child
                for child in children
                if child.get("kind") == "paragraph"
                and str(child.get("text_preview") or "").strip()
                and child.get("style_id") == style_id
            ]
        roles[role] = _format_summary_for_blocks(selected[:120], styles.get(style_id or "", {}), style_id)
    return roles


def _heading_numbering_profile(
    inv: OpenXmlInventory,
    block_roles: list[dict[str, Any]],
    role_styles: dict[str, str | None],
) -> dict[str, dict[str, Any]]:
    """Capture template heading numbering hints from real heading paragraphs."""

    result: dict[str, dict[str, Any]] = {}
    for role in ("heading_1", "heading_2", "heading_3"):
        style_id = role_styles.get(role)
        selected: list[dict[str, Any]] = []
        for idx, child in enumerate(inv.body.get("children", [])):
            block_role = block_roles[idx].get("role") if idx < len(block_roles) else None
            numbering = (child.get("paragraph_properties") or {}).get("numbering")
            if child.get("kind") != "paragraph" or not numbering:
                continue
            if block_role == role or (style_id and child.get("style_id") == style_id):
                selected.append(child)
        if not selected:
            continue
        numberings = [
            (child.get("paragraph_properties") or {}).get("numbering") or {}
            for child in selected
        ]
        texts = [str(child.get("text_preview") or "").strip() for child in selected if str(child.get("text_preview") or "").strip()]
        numbering_candidates = [
            _numbering_candidate(inv.numbering, item.get("num_id"), item.get("ilvl"))
            for item in numberings
            if item.get("num_id") is not None
        ]
        numbering_candidates = [item for item in numbering_candidates if item]
        canonical = _canonical_heading_numbering_candidate(
            texts,
            numbering_candidates,
            prefer_initial_start=role == "heading_1",
        )
        chapter_text_policy = _chapter_text_policy(texts) if role == "heading_1" else "preserve"
        if (
            role == "heading_1"
            and canonical
            and chapter_text_policy == "strip_chapter_number"
            and _safe_int(canonical.get("start")) not in {None, 1}
        ):
            canonical = dict(canonical)
            canonical["num_id"] = None
            canonical["ilvl"] = None
            canonical["suppress_generated_num_pr"] = True
            canonical["source"] = "non_initial_chapter_numbering_start"
        result[role] = {
            "sample_count": len(selected),
            "style_id": style_id,
            "num_id": (canonical or {}).get("num_id"),
            "ilvl": (canonical or {}).get("ilvl"),
            "start": (canonical or {}).get("start"),
            "num_format": (canonical or {}).get("num_format"),
            "level_text": (canonical or {}).get("level_text"),
            "suppress_generated_num_pr": bool((canonical or {}).get("suppress_generated_num_pr")),
            "source": (canonical or {}).get("source") or "direct_paragraph_numbering",
            "examples": texts[:5],
            "chapter_text_policy": chapter_text_policy,
        }
    return result


def _numbering_candidate(numbering: dict[str, Any], num_id: Any, ilvl: Any) -> dict[str, Any] | None:
    num_id_text = str(num_id) if num_id is not None else ""
    if not num_id_text:
        return None
    ilvl_text = str(ilvl if ilvl is not None else "0")
    abstract_id = None
    for item in numbering.get("nums") or []:
        if str(item.get("num_id")) == num_id_text:
            abstract_id = item.get("abstract_num_id")
            break
    level: dict[str, Any] = {}
    for abstract in numbering.get("abstract_nums") or []:
        if str(abstract.get("abstract_num_id")) != str(abstract_id):
            continue
        for candidate_level in abstract.get("levels") or []:
            if str(candidate_level.get("ilvl")) == ilvl_text:
                level = dict(candidate_level)
                break
        break
    return {
        "num_id": num_id_text,
        "ilvl": ilvl_text,
        "abstract_num_id": abstract_id,
        "start": level.get("start"),
        "num_format": level.get("num_format"),
        "level_text": level.get("level_text"),
        "paragraph_style": level.get("paragraph_style"),
        "source": "direct_paragraph_numbering",
    }


def _canonical_heading_numbering_candidate(
    texts: list[str],
    candidates: list[dict[str, Any]],
    *,
    prefer_initial_start: bool = False,
) -> dict[str, Any] | None:
    if not candidates:
        return None
    filtered = [
        item
        for item in candidates
        if str(item.get("num_format") or "").lower() in {"decimal", "decimalzero"}
        and ("%1" in str(item.get("level_text") or "") or str(item.get("level_text") or "") in {"%1", ""})
    ]
    if not filtered:
        filtered = candidates
    first_start = _first_visible_chapter_number(texts)
    if first_start is not None:
        matching = [item for item in filtered if _safe_int(item.get("start")) == first_start]
        if matching:
            return _dominant_numbering_candidate(matching)
        if first_start == 1:
            # The real template may contain stale copied heading numbering
            # samples (for example numId whose abstractNum starts at 3) while
            # visible source/template headings start at chapter 1.  Reusing the
            # stale numPr makes Word/LibreOffice generate "第3章" in TOC and
            # PDF.  Keep the visible chapter text instead of applying that
            # incompatible paragraph numbering.
            dominant = _dominant_numbering_candidate(filtered)
            if dominant and _safe_int(dominant.get("start")) not in {None, 1}:
                dominant = dict(dominant)
                dominant["num_id"] = None
                dominant["ilvl"] = None
                dominant["suppress_generated_num_pr"] = True
                dominant["source"] = "visible_chapter_number_conflict"
                return dominant
    if prefer_initial_start:
        start_one = [item for item in filtered if _safe_int(item.get("start")) == 1]
        dominant = _dominant_numbering_candidate(filtered)
        if start_one and _safe_int((dominant or {}).get("start")) != 1:
            preferred = _dominant_numbering_candidate(start_one)
            if preferred:
                preferred = dict(preferred)
                preferred["source"] = "prefer_initial_chapter_numbering"
                return preferred
    return _dominant_numbering_candidate(filtered)


def _dominant_numbering_candidate(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not candidates:
        return None
    key = _dominant(
        [
            "|".join(
                str(item.get(part) or "")
                for part in ("num_id", "ilvl", "start", "num_format", "level_text")
            )
            for item in candidates
        ]
    )
    for item in candidates:
        item_key = "|".join(
            str(item.get(part) or "")
            for part in ("num_id", "ilvl", "start", "num_format", "level_text")
        )
        if item_key == key:
            return dict(item)
    return dict(candidates[0])


def _first_visible_chapter_number(texts: list[str]) -> int | None:
    for text in texts:
        match = re.match(r"^第\s*([一二三四五六七八九十百千万0-9]+)\s*[章节]", text)
        if match:
            return _chapter_number_to_int(match.group(1))
        match = re.match(r"^(\d+)(?:\s+\S+|$)", text)
        if match:
            return _safe_int(match.group(1))
    return None


def _chapter_number_to_int(value: str) -> int | None:
    text = str(value or "").strip()
    if text.isdigit():
        return int(text)
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if text in digits:
        return digits[text]
    if "十" in text:
        left, _, right = text.partition("十")
        tens = digits.get(left, 1) if left else 1
        ones = digits.get(right, 0) if right else 0
        return tens * 10 + ones
    return None


def _safe_int(value: Any) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _chapter_text_policy(texts: list[str]) -> str:
    if not texts:
        return "preserve"
    without_prefix = sum(1 for text in texts if not re.match(r"^(第\s*[一二三四五六七八九十百千万0-9]+\s*章|\d+\s+)", text))
    return "strip_chapter_number" if without_prefix >= max(1, len(texts) // 2) else "preserve"


def _heading_text_pattern_profile(
    inv: OpenXmlInventory,
    block_roles: list[dict[str, Any]],
    role_styles: dict[str, str | None],
) -> dict[str, dict[str, Any]]:
    """Capture visible heading-number/text separator habits from the template."""

    result: dict[str, dict[str, Any]] = {}
    for role in ("heading_1", "heading_2", "heading_3"):
        style_id = role_styles.get(role)
        texts: list[str] = []
        for idx, child in enumerate(inv.body.get("children", [])):
            block_role = block_roles[idx].get("role") if idx < len(block_roles) else None
            if child.get("kind") != "paragraph":
                continue
            if block_role != role and not (style_id and child.get("style_id") == style_id):
                continue
            text = str(child.get("text_preview") or "").strip()
            if text:
                texts.append(text)
        if not texts:
            continue
        result[role] = {
            "sample_count": len(texts),
            "number_title_separator": _dominant_heading_separator(texts),
            "examples": texts[:8],
        }
    return result


def _dominant_heading_separator(texts: list[str]) -> str:
    values: list[str] = []
    for text in texts:
        match = re.match(r"^\d+(?:\.\d+)+(\s*)\S+", text)
        if match:
            values.append("space" if match.group(1) else "none")
    return _dominant(values, "preserve")


def _is_body_format_candidate(child: dict[str, Any], block_role: str | None, body_style_id: str | None) -> bool:
    text = str(child.get("text_preview") or "").strip()
    if not text or len(text) < 20:
        return False
    try:
        body_child_index = int(child.get("body_child_index"))
    except (TypeError, ValueError):
        body_child_index = -1
    if body_child_index >= 0 and body_child_index < 40:
        return False
    if block_role in {
        "heading_1",
        "heading_2",
        "heading_3",
        "heading_4",
        "abstract_heading",
        "keywords",
        "toc",
        "figure_caption",
        "table_caption",
        "references_heading",
        "section_properties",
        "figure_object",
    }:
        return False
    style_id = child.get("style_id")
    if body_style_id and style_id == body_style_id:
        return True
    if style_id in {None, "ad", "a6", "Normal", "BodyText", "BodyTextFirstIndent"}:
        return True
    token = str(style_id or "").lower()
    return "body" in token or "正文" in token


def _format_summary_for_blocks(blocks: list[dict[str, Any]], style: dict[str, Any], style_id: str | None) -> dict[str, Any]:
    run_samples: list[dict[str, Any]] = []
    paragraph_samples: list[dict[str, Any]] = []
    examples: list[dict[str, Any]] = []
    for child in blocks:
        run_summary = child.get("run_summary") or {}
        run_examples = list(run_summary.get("run_property_examples") or [])
        if run_examples:
            run_samples.extend(run_examples)
        paragraph_samples.append(child.get("paragraph_properties") or {})
        if len(examples) < 3:
            examples.append(
                {
                    "block_ref": child.get("block_ref"),
                    "body_child_index": child.get("body_child_index"),
                    "style_id": child.get("style_id"),
                    "text_preview": child.get("text_preview"),
                }
            )
    style_run = dict((style.get("run") or {}))
    style_paragraph = dict((style.get("paragraph") or {}))
    run = {
        key: _dominant_value(run_samples, key, fallback=style_run.get(key))
        for key in ["font_ascii", "font_east_asia", "font_hint", "size_half_points", "bold", "italic", "underline", "color"]
    }
    paragraph = {
        "alignment": _dominant_value(paragraph_samples, "alignment", fallback=style_paragraph.get("alignment")),
        "spacing": {
            key: _dominant_nested_value(paragraph_samples, "spacing", key, fallback=(style_paragraph.get("spacing") or {}).get(key))
            for key in ["before", "after", "line", "line_rule"]
        },
        "indent": {
            key: _dominant_nested_value(paragraph_samples, "indent", key, fallback=(style_paragraph.get("indent") or {}).get(key))
            for key in ["first_line", "hanging", "left", "right"]
        },
    }
    return {
        "style_id": style_id,
        "sample_count": len(blocks),
        "run": run,
        "paragraph": paragraph,
        "examples": examples,
    }


def _dominant_nested_value(samples: list[dict[str, Any]], parent: str, key: str, fallback: Any = None) -> Any:
    values = [(sample.get(parent) or {}).get(key) for sample in samples if (sample.get(parent) or {}).get(key) is not None]
    return _dominant(values, fallback)


def _dominant_value(samples: list[dict[str, Any]], key: str, fallback: Any = None) -> Any:
    values = [sample.get(key) for sample in samples if sample.get(key) is not None]
    return _dominant(values, fallback)


def _dominant(values: list[Any], fallback: Any = None) -> Any:
    if not values:
        return fallback
    counts: dict[Any, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], str(item[0])))[0][0]


def _infer_role_styles(styles: dict[str, dict[str, Any]], usage: dict[str, Any]) -> dict[str, str | None]:
    used_styles = usage.get("used_styles", {})
    roles: dict[str, str | None] = {
        "body": None,
        "heading_1": None,
        "heading_2": None,
        "heading_3": None,
        "abstract": None,
        "keywords": None,
        "toc": None,
        "figure_caption": None,
        "table_caption": None,
        "references": None,
    }
    for style_id, style in styles.items():
        token = _style_token(style_id, style)
        outline = style.get("outline_level")
        if roles["body"] is None and re.search(r"normal|正文|body|宋体", token):
            roles["body"] = style_id
        if outline in {0, 1, 2}:
            key = f"heading_{int(outline) + 1}"
            roles[key] = _prefer_used_style(roles.get(key), style_id, used_styles)
        if re.search(r"heading1|标题1|heading_?1|title1", token):
            roles["heading_1"] = _prefer_used_style(roles["heading_1"], style_id, used_styles)
        if re.search(r"heading2|标题2|heading_?2|title2", token):
            roles["heading_2"] = _prefer_used_style(roles["heading_2"], style_id, used_styles)
        if re.search(r"heading3|标题3|heading_?3|title3", token):
            roles["heading_3"] = _prefer_used_style(roles["heading_3"], style_id, used_styles)
        if roles["abstract"] is None and re.search(r"abstract|摘要", token):
            roles["abstract"] = style_id
        if roles["keywords"] is None and re.search(r"keyword|关键词", token):
            roles["keywords"] = style_id
        if roles["toc"] is None and re.search(r"toc|目录", token):
            roles["toc"] = style_id
        if roles["figure_caption"] is None and re.search(r"figure|图题|图注|caption", token):
            roles["figure_caption"] = style_id
        if roles["table_caption"] is None and re.search(r"table|表题|表注|caption", token):
            roles["table_caption"] = style_id
        if roles["references"] is None and re.search(r"reference|bibliography|参考文献", token):
            roles["references"] = style_id
    if roles["body"] is None and used_styles:
        roles["body"] = max(used_styles.items(), key=lambda item: item[1])[0]
    return roles


def _prefer_used_style(current: str | None, candidate: str, used_styles: dict[str, int]) -> str:
    if current is None:
        return candidate
    return candidate if used_styles.get(candidate, 0) > used_styles.get(current, 0) else current


def _style_token(style_id: str, style: dict[str, Any]) -> str:
    return f"{style_id} {style.get('name') or ''}".lower().replace(" ", "")


def _block_role(block: dict[str, Any], role_styles: dict[str, str | None]) -> dict[str, Any]:
    text = (block.get("text_preview") or "").strip()
    style_id = block.get("style_id")
    object_summary = block.get("object_summary") or {}
    field_instr = " ".join(block.get("field_instructions") or [])
    role = "template_paragraph" if block.get("kind") == "paragraph" else block.get("kind", "unknown")
    confidence = 0.55
    evidence: list[str] = []
    if block.get("kind") == "table":
        role, confidence = "template_table", 0.78
        evidence.append("body child is w:tbl")
    if field_instr and re.search(r"\bTOC\b", field_instr, re.I):
        role, confidence = "toc", 0.96
        evidence.append("field instruction contains TOC")
    elif style_id and style_id in {role_styles.get("heading_1"), role_styles.get("heading_2"), role_styles.get("heading_3")}:
        level = 1 + [role_styles.get("heading_1"), role_styles.get("heading_2"), role_styles.get("heading_3")].index(style_id)
        role, confidence = f"heading_{level}", 0.94
        evidence.append(f"style {style_id} mapped to heading_{level}")
    elif re.match(r"^(第\s*[一二三四五六七八九十百千万0-9]+\s*[章节]|Chapter\s+\d+)", text, re.I):
        role, confidence = "heading_1", 0.9
        evidence.append("text matches chapter heading")
    elif re.match(r"^\d+(\.\d+){1,3}\s+\S+", text):
        role, confidence = f"heading_{min(text.split()[0].count('.') + 1, 4)}", 0.86
        evidence.append("text matches numbered heading")
    elif re.match(r"^(图|Figure)\s*\d+([-.]\d+)*", text, re.I):
        role, confidence = "figure_caption", 0.9
        evidence.append("text matches figure caption")
    elif re.match(r"^(表|Table)\s*\d+([-.]\d+)*", text, re.I):
        role, confidence = "table_caption", 0.9
        evidence.append("text matches table caption")
    elif text in {"摘要", "中文摘要", "Abstract", "ABSTRACT"}:
        role, confidence = "abstract_heading", 0.88
        evidence.append("text matches abstract heading")
    elif re.match(r"^(关键词|关键字|Keywords?)[:：]", text, re.I):
        role, confidence = "keywords", 0.88
        evidence.append("text matches keywords")
    elif text in {"目录", "目 录", "Table of Contents"}:
        role, confidence = "toc", 0.88
        evidence.append("text matches TOC heading")
    elif text in {"参考文献", "References", "REFERENCES"}:
        role, confidence = "references_heading", 0.94
        evidence.append("text matches references heading")
    elif object_summary.get("drawing_count", 0) > 0:
        role, confidence = "figure_object", 0.75
        evidence.append("paragraph contains drawing")
    elif object_summary.get("math_count", 0) > 0:
        role, confidence = "equation_object", 0.75
        evidence.append("paragraph contains Office Math")
    return {
        "block_ref": block.get("block_ref"),
        "role": role,
        "confidence": confidence,
        "style_id": style_id,
        "body_child_index": block.get("body_child_index"),
        "section_index": block.get("section_index"),
        "text_preview": text,
        "evidence": evidence,
    }


def _slot_candidates(
    inv: OpenXmlInventory,
    block_roles: list[dict[str, Any]],
    role_styles: dict[str, str | None],
) -> list[dict[str, Any]]:
    slots: list[dict[str, Any]] = []
    roles = [item["role"] for item in block_roles]
    first_chapter = _first_index(roles, lambda role: role == "heading_1")
    first_front = _first_index(roles, lambda role: role in {"abstract_heading", "toc", "heading_1"})
    refs = _first_index(roles, lambda role: role == "references_heading")
    if first_front and first_front > 0:
        slots.append(_range_slot("slot-cover", "cover", block_roles, 0, first_front - 1, 0.66, ["blocks before first front-matter/body landmark"]))
    abstract_idx = _first_index(roles, lambda role: role == "abstract_heading")
    if abstract_idx is not None:
        abstract_end = _next_index(roles, abstract_idx + 1, lambda role: role in {"keywords", "toc", "heading_1", "abstract_heading"})
        slots.append(
            _range_slot(
                "slot-abstract",
                "abstract",
                block_roles,
                abstract_idx,
                (abstract_end - 1) if abstract_end is not None else abstract_idx,
                0.82,
                ["abstract landmark detected"],
            )
        )
    for idx, role in enumerate(roles):
        if role == "keywords":
            slots.append(_range_slot("slot-keywords", "keywords", block_roles, idx, idx, 0.85, ["keywords landmark detected"]))
            break
    toc_idx = _first_index(roles, lambda role: role == "toc")
    if toc_idx is not None:
        toc_end = _next_index(roles, toc_idx + 1, lambda role: role == "heading_1")
        slots.append(
            _range_slot(
                "slot-toc",
                "toc",
                block_roles,
                toc_idx,
                (toc_end - 1) if toc_end is not None else toc_idx,
                0.84,
                ["TOC landmark or field detected"],
            )
        )
    if first_chapter is not None:
        body_end = (refs - 1) if refs is not None and refs > first_chapter else len(block_roles) - 1
        slots.append(_range_slot("slot-body", "body", block_roles, first_chapter, body_end, 0.9, ["chapter heading starts body content"]))
    if refs is not None:
        slots.append(_range_slot("slot-references", "references", block_roles, refs, len(block_roles) - 1, 0.86, ["references heading detected"]))
    slots.append(
        {
            "slot_id": "slot-page-rules",
            "slot_type": "page_rules",
            "required": True,
            "source": "sections",
            "block_refs": [],
            "body_child_range": None,
            "style_ids": [],
            "section_indices": [section.get("section_index") for section in inv.sections],
            "confidence": 0.95 if inv.sections else 0.55,
            "preserves_template_structure": True,
            "evidence": [f"{len(inv.sections)} section property blocks captured"],
        }
    )
    slots.append(
        {
            "slot_id": "slot-header-footer",
            "slot_type": "header_footer",
            "required": True,
            "source": "headers_footers",
            "block_refs": [],
            "body_child_range": None,
            "style_ids": [],
            "section_indices": [section.get("section_index") for section in inv.sections],
            "confidence": 0.95 if inv.headers_footers.get("part_count", 0) else 0.5,
            "preserves_template_structure": True,
            "evidence": [f"{inv.headers_footers.get('part_count', 0)} header/footer parts captured"],
        }
    )
    for slot in slots:
        slot["role_style_hints"] = {key: value for key, value in role_styles.items() if value}
    return slots


def _range_slot(
    slot_id: str,
    slot_type: str,
    block_roles: list[dict[str, Any]],
    start: int,
    end: int,
    confidence: float,
    evidence: list[str],
) -> dict[str, Any]:
    selected = block_roles[start : end + 1] if block_roles else []
    style_ids = sorted({item.get("style_id") for item in selected if item.get("style_id")})
    sections = sorted({item.get("section_index") for item in selected if item.get("section_index") is not None})
    return {
        "slot_id": slot_id,
        "slot_type": slot_type,
        "required": slot_type in {"body", "page_rules", "header_footer"},
        "source": "body",
        "block_refs": [item.get("block_ref") for item in selected if item.get("block_ref")],
        "body_child_range": [selected[0]["body_child_index"], selected[-1]["body_child_index"]] if selected else None,
        "style_ids": style_ids,
        "section_indices": sections,
        "confidence": confidence,
        "preserves_template_structure": True,
        "evidence": evidence,
        "preview": _preview(" | ".join(item.get("text_preview") or "" for item in selected if item.get("text_preview"))),
    }


def _first_index(values: list[str], predicate: Any) -> int | None:
    for index, value in enumerate(values):
        if predicate(value):
            return index
    return None


def _next_index(values: list[str], start: int, predicate: Any) -> int | None:
    for index in range(start, len(values)):
        if predicate(values[index]):
            return index
    return None


def _page_profile(inv: OpenXmlInventory) -> dict[str, Any]:
    first = inv.sections[0] if inv.sections else {}
    return {
        "section_count": len(inv.sections),
        "first_section_page_size": first.get("page_size") or {},
        "first_section_page_margin": first.get("page_margin") or {},
        "page_numbering": [section.get("page_numbering") for section in inv.sections],
        "section_sources": [section.get("source") for section in inv.sections],
    }


def _section_profiles(inv: OpenXmlInventory) -> list[dict[str, Any]]:
    return [
        {
            "section_index": section.get("section_index"),
            "source": section.get("source"),
            "body_child_index": section.get("body_child_index"),
            "page_size": section.get("page_size") or {},
            "page_margin": section.get("page_margin") or {},
            "page_numbering": section.get("page_numbering") or {},
            "header_references": section.get("header_references") or [],
            "footer_references": section.get("footer_references") or [],
            "title_page": section.get("title_page"),
            "column_count": section.get("column_count"),
        }
        for section in inv.sections
    ]


def _header_footer_profile(inv: OpenXmlInventory) -> dict[str, Any]:
    return {
        "part_count": inv.headers_footers.get("part_count", 0),
        "kind_counts": inv.headers_footers.get("kind_counts") or {},
        "parts": [
            {
                "part_name": part.get("part_name"),
                "kind": part.get("kind"),
                "document_r_id": part.get("document_r_id"),
                "text_preview": part.get("text_preview"),
                "text_hash": part.get("text_hash"),
                "paragraph_count": part.get("paragraph_count"),
                "table_count": part.get("table_count"),
                "object_summary": part.get("object_summary") or {},
            }
            for part in inv.headers_footers.get("parts", [])
        ],
    }


def _observed_structure(inv: OpenXmlInventory, block_roles: list[dict[str, Any]], usage: dict[str, Any]) -> dict[str, Any]:
    role_counts: dict[str, int] = {}
    for item in block_roles:
        role_counts[item["role"]] = role_counts.get(item["role"], 0) + 1
    return {
        "role_counts": role_counts,
        "style_usage": usage,
        "landmarks": [
            {
                "role": item["role"],
                "block_ref": item["block_ref"],
                "body_child_index": item["body_child_index"],
                "text_preview": item["text_preview"],
            }
            for item in block_roles
            if item["role"] in {"abstract_heading", "keywords", "toc", "heading_1", "references_heading"}
        ],
        "first_blocks": block_roles[:20],
    }


def _slots_artifact(inv: OpenXmlInventory, document_id: str, slots: list[dict[str, Any]]) -> dict[str, Any]:
    type_counts: dict[str, int] = {}
    for slot in slots:
        slot_type = slot.get("slot_type") or "unknown"
        type_counts[slot_type] = type_counts.get(slot_type, 0) + 1
    return {
        "schema_version": PHASE110_TEMPLATE_SLOTS_SCHEMA_VERSION,
        "template_document_id": document_id,
        "template_path": inv.docx_path,
        "template_hash": inv.docx_hash,
        "slots": slots,
        "summary": {
            "slot_count": len(slots),
            "slot_type_counts": type_counts,
            "required_slot_count": sum(1 for slot in slots if slot.get("required")),
        },
    }


def _preview(text: str, limit: int = 160) -> str:
    compact = re.sub(r"\s+", " ", text or "").strip()
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


def _stable_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
