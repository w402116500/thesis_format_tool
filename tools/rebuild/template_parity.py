"""Deterministic Phase 110 template parity report."""

from __future__ import annotations

import json
import re
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from tools.db.repositories import sha256_file

from .openxml_inventory import OpenXmlInventoryScanner

TEMPLATE_PARITY_REPORT_SCHEMA_VERSION = "template_parity_report.v1"

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


@dataclass(frozen=True)
class TemplateParityReport:
    schema_version: str
    status: str
    checks: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    def write_html(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        rows = "\n".join(
            f"<tr><td>{item['check_id']}</td><td>{item['status']}</td><td>{item['message']}</td></tr>"
            for item in self.checks
        )
        html = f"""<!doctype html>
<meta charset="utf-8">
<title>Phase110 Template Parity Report</title>
<h1>Phase110 Template Parity Report - {self.status}</h1>
<pre>{json.dumps(self.summary, ensure_ascii=False, indent=2)}</pre>
<table border="1" cellspacing="0" cellpadding="4">
<thead><tr><th>Check</th><th>Status</th><th>Message</th></tr></thead>
<tbody>{rows}</tbody>
</table>
"""
        output.write_text(html, encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TemplateParityReport":
        if data.get("schema_version") != TEMPLATE_PARITY_REPORT_SCHEMA_VERSION:
            raise ValueError("unsupported template parity report schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "TemplateParityReport":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class TemplateParityChecker:
    def check(
        self,
        *,
        template_inventory: dict[str, Any] | str | Path,
        source_semantic_model: dict[str, Any] | str | Path,
        formatted_docx: str | Path,
        rebuild_result: dict[str, Any] | str | Path | None = None,
        template_profile: dict[str, Any] | str | Path | None = None,
        report_json: str | Path | None = None,
        report_html: str | Path | None = None,
    ) -> TemplateParityReport:
        template_inv = _read_json(template_inventory)
        model = _read_json(source_semantic_model)
        result = _read_json(rebuild_result) if rebuild_result else {}
        profile = _read_json(template_profile) if template_profile else {}
        formatted_path = Path(formatted_docx)
        formatted_inv = OpenXmlInventoryScanner().scan(formatted_path, document_id="formatted")
        text = _docx_main_text(formatted_path)
        checks = [
            _check(
                "formatted_docx_exists",
                "PASS" if formatted_path.is_file() and zipfile.is_zipfile(formatted_path) else "BLOCKING",
                f"formatted_docx={formatted_path}",
            ),
            _check(
                "template_header_footer_preserved",
                "PASS"
                if formatted_inv.coverage.get("header_footer_part_count", 0)
                >= min(1, int(template_inv.get("coverage", {}).get("header_footer_part_count", 0)))
                else "BLOCKING",
                f"formatted header/footer parts={formatted_inv.coverage.get('header_footer_part_count', 0)}; template={template_inv.get('coverage', {}).get('header_footer_part_count', 0)}",
            ),
            _check(
                "template_style_presence",
                "PASS"
                if formatted_inv.coverage.get("style_count", 0) >= max(1, int(template_inv.get("coverage", {}).get("style_count", 0)) // 2)
                else "BLOCKING",
                f"formatted styles={formatted_inv.coverage.get('style_count', 0)}; template styles={template_inv.get('coverage', {}).get('style_count', 0)}",
            ),
            _check(
                "source_chapter_completeness",
                "PASS" if _chapters_present(model, text) else "BLOCKING",
                f"chapters checked={len((model.get('body') or {}).get('chapters', []))}",
            ),
            _heading_tree_check(model, text),
            _heading_numbering_check(profile, formatted_path),
            _section_content_coverage_check(model, text),
            _section_content_assignment_check(model, text),
            _check(
                "skeleton_placeholder_removed",
                "PASS" if "【正文内容由 source_semantic_model 填充】" not in text else "BLOCKING",
                "skeleton body placeholder is absent" if "【正文内容由 source_semantic_model 填充】" not in text else "skeleton body placeholder remains",
            ),
            _cover_source_check(model, formatted_inv, text),
            _effective_format_check(profile, formatted_path),
            _object_count_check(model, result, formatted_inv),
            _risky_object_policy_check(model, result),
            _list_numbering_policy_check(model, result, formatted_path),
            _caption_reference_policy_check(model, result, formatted_path, text),
            _check(
                "validation_result",
                "PASS"
                if not result or (result.get("summary", {}).get("validation") or {}).get("ok") is True
                else "WARNING",
                str((result.get("summary", {}).get("validation") or {}).get("message") or "no validation artifact"),
            ),
        ]
        blocking = sum(1 for item in checks if item["status"] == "BLOCKING")
        warnings = sum(1 for item in checks if item["status"] == "WARNING")
        status = "BLOCKING" if blocking else ("WARNING" if warnings else "PASS")
        report = TemplateParityReport(
            schema_version=TEMPLATE_PARITY_REPORT_SCHEMA_VERSION,
            status=status,
            checks=checks,
            summary={
                "status": status,
                "blocking_count": blocking,
                "warning_count": warnings,
                "check_count": len(checks),
                "formatted_body_child_count": formatted_inv.coverage.get("body_child_count", 0),
                "formatted_table_count": formatted_inv.coverage.get("table_count", 0),
                "formatted_media_part_count": formatted_inv.coverage.get("media_part_count", 0),
                "source_chapter_count": model.get("summary", {}).get("chapter_count", 0),
                "template_profile_schema": profile.get("schema_version"),
                "effective_format_roles": sorted(((profile.get("observed_structure") or {}).get("effective_formats") or {}).keys()),
            },
            artifacts={
                "formatted_docx": str(formatted_path),
                "formatted_hash": sha256_file(formatted_path),
            },
        )
        if report_json:
            report.write_json(report_json)
        if report_html:
            report.write_html(report_html)
        return report


def _effective_format_check(profile: dict[str, Any], formatted_path: Path) -> dict[str, Any]:
    effective_formats = (profile.get("observed_structure") or {}).get("effective_formats") or {}
    style_roles = profile.get("style_roles") or {}
    if not effective_formats:
        return _check("template_effective_format_parity", "WARNING", "template effective format profile is absent")
    observed = _observed_formatted_effective_formats(formatted_path, style_roles)
    required_roles = ["body", "heading_1", "heading_2", "heading_3"]
    mismatches: list[str] = []
    checked = 0
    for role in required_roles:
        expected = effective_formats.get(role) or {}
        actual = observed.get(role) or {}
        if not actual.get("sample_count"):
            mismatches.append(f"{role}: no formatted sample")
            continue
        checked += 1
        expected_size = (expected.get("run") or {}).get("size_half_points")
        actual_size = (actual.get("run") or {}).get("size_half_points")
        if expected_size is not None and actual_size is not None and abs(int(actual_size) - int(expected_size)) > 1:
            mismatches.append(f"{role}: size {actual_size}!={expected_size}")
        expected_font = _normalized_font((expected.get("run") or {}).get("font_east_asia") or (expected.get("run") or {}).get("font_ascii"))
        actual_font = _normalized_font((actual.get("run") or {}).get("font_east_asia") or (actual.get("run") or {}).get("font_ascii"))
        if expected_font and actual_font and expected_font != actual_font:
            mismatches.append(f"{role}: font {actual_font}!={expected_font}")
        expected_bold = (expected.get("run") or {}).get("bold")
        actual_bold = (actual.get("run") or {}).get("bold")
        if expected_bold is True and actual_bold is not True:
            mismatches.append(f"{role}: bold {actual_bold}!={expected_bold}")
    status = "PASS" if checked and not mismatches else "WARNING"
    message = (
        f"roles checked={checked}; observed={_format_observed_effective_message(observed)}"
        if not mismatches
        else f"roles checked={checked}; mismatches={'; '.join(mismatches[:8])}; observed={_format_observed_effective_message(observed)}"
    )
    return _check("template_effective_format_parity", status, message)


def _observed_formatted_effective_formats(formatted_path: Path, style_roles: dict[str, Any]) -> dict[str, dict[str, Any]]:
    with zipfile.ZipFile(formatted_path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    body = root.find("w:body", NS)
    if body is None:
        return {}
    samples: dict[str, list[dict[str, Any]]] = {role: [] for role in ["body", "heading_1", "heading_2", "heading_3"]}
    for child in body:
        if child.tag != f"{{{W_NS}}}p":
            continue
        text = "".join(node.text or "" for node in child.findall(".//w:t", NS)).strip()
        if not text:
            continue
        if _is_outline_suppressed_front_heading(child, text):
            continue
        role = _paragraph_role(child, text, style_roles)
        if role not in samples:
            continue
        samples[role].append(
            {
                "run": _dominant_run_format(child),
                "paragraph": _paragraph_format(child),
                "text_preview": text[:80],
            }
        )
    return {role: _summarize_format_samples(values[:160]) for role, values in samples.items()}


def _paragraph_role(paragraph: ET.Element, text: str, style_roles: dict[str, Any]) -> str:
    style_id = _paragraph_style(paragraph)
    if _is_toc_placeholder_paragraph(style_id, text):
        return ""
    if re.match(r"^\d+\.\d+\.\d+\s+\S+", text):
        return "heading_3"
    if re.match(r"^\d+\.\d+\s+\S+", text):
        return "heading_2"
    if style_id == style_roles.get("heading_1") or re.match(r"^(第\s*\d+\s*章|\d+\s+\S+)", text):
        return "heading_1"
    if style_id == style_roles.get("heading_3"):
        return "heading_3"
    if style_id == style_roles.get("heading_2"):
        return "heading_2"
    if style_id == style_roles.get("body") and len(text) >= 8:
        return "body"
    return ""


def _is_outline_suppressed_front_heading(paragraph: ET.Element, text: str) -> bool:
    outline = paragraph.find("w:pPr/w:outlineLvl", NS)
    outline_value = _attr(outline, "val") if outline is not None else None
    return outline_value == "9" and bool(re.fullmatch(r"摘\s*要|Abstract|ABSTRACT", text or ""))


def _is_toc_placeholder_paragraph(style_id: str | None, text: str) -> bool:
    return bool(
        style_id
        and style_id.lower().startswith("heading")
        and re.search(r"目\s*录|目录将在打开文档|Table of Contents", text or "", re.I)
    )


def _paragraph_style(paragraph: ET.Element) -> str | None:
    style = paragraph.find("w:pPr/w:pStyle", NS)
    return style.attrib.get(f"{{{W_NS}}}val") if style is not None else None


def _dominant_run_format(paragraph: ET.Element) -> dict[str, Any]:
    runs = [_run_format(run) for run in paragraph.findall(".//w:r", NS)]
    runs = [item for item in runs if item]
    return _dominant_format(runs)


def _run_format(run: ET.Element) -> dict[str, Any]:
    r_pr = run.find("w:rPr", NS)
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
        "bold": r_pr.find("w:b", NS) is not None,
        "italic": r_pr.find("w:i", NS) is not None,
        "underline": _attr(r_pr.find("w:u", NS), "val"),
        "color": _attr(color, "val"),
    }


def _paragraph_format(paragraph: ET.Element) -> dict[str, Any]:
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        return {}
    spacing = p_pr.find("w:spacing", NS)
    ind = p_pr.find("w:ind", NS)
    return {
        "alignment": _attr(p_pr.find("w:jc", NS), "val"),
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
    }


def _summarize_format_samples(samples: list[dict[str, Any]]) -> dict[str, Any]:
    run_samples = [sample.get("run") or {} for sample in samples if sample.get("run")]
    paragraph_samples = [sample.get("paragraph") or {} for sample in samples if sample.get("paragraph")]
    return {
        "sample_count": len(samples),
        "run": _dominant_format(run_samples),
        "paragraph": {
            "alignment": _counter_value([sample.get("alignment") for sample in paragraph_samples]),
            "spacing": {
                key: _counter_value([(sample.get("spacing") or {}).get(key) for sample in paragraph_samples])
                for key in ["before", "after", "line", "line_rule"]
            },
            "indent": {
                key: _counter_value([(sample.get("indent") or {}).get(key) for sample in paragraph_samples])
                for key in ["first_line", "hanging", "left", "right"]
            },
        },
        "examples": [sample.get("text_preview") for sample in samples[:3]],
    }


def _dominant_format(samples: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        key: _counter_value([sample.get(key) for sample in samples])
        for key in ["font_ascii", "font_east_asia", "font_hint", "size_half_points", "bold", "italic", "underline", "color"]
    }


def _counter_value(values: list[Any]) -> Any:
    filtered = [value for value in values if value is not None]
    if not filtered:
        return None
    return Counter(filtered).most_common(1)[0][0]


def _normalized_font(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "")


def _format_observed_effective_message(observed: dict[str, dict[str, Any]]) -> str:
    parts = []
    for role in ["body", "heading_1", "heading_2", "heading_3"]:
        run = (observed.get(role) or {}).get("run") or {}
        parts.append(f"{role}:n={(observed.get(role) or {}).get('sample_count', 0)},sz={run.get('size_half_points')},font={run.get('font_east_asia') or run.get('font_ascii')},bold={run.get('bold')}")
    return " | ".join(parts)


def _attr(elem: ET.Element | None, local_name: str) -> str | None:
    if elem is None:
        return None
    return elem.attrib.get(f"{{{W_NS}}}{local_name}")


def _int_attr(elem: ET.Element | None, local_name: str) -> int | None:
    value = _attr(elem, local_name)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _object_count_check(model: dict[str, Any], result: dict[str, Any], formatted_inv: Any) -> dict[str, Any]:
    all_objects = list(model.get("objects") or [])
    body_objects = [item for item in all_objects if item.get("chapter")]
    excluded_front_objects = len(all_objects) - len(body_objects)
    source_tables = sum(1 for item in body_objects if item.get("role") == "table_object")
    source_figures = sum(1 for item in body_objects if item.get("role") == "figure_object")
    source_equations = sum(1 for item in body_objects if item.get("role") == "equation_object")
    migrated = (result.get("summary") or {}).get("objects_migrated") or {}
    placeholders = (result.get("summary") or {}).get("object_placeholders") or {}
    formatted_tables = formatted_inv.coverage.get("table_count", 0)
    formatted_math = _formatted_math_count(formatted_inv)
    if source_tables and formatted_tables < source_tables:
        status = "WARNING"
        msg = f"body source tables={source_tables}; formatted tables={formatted_tables}; front/non-body objects excluded={excluded_front_objects}; migrated={migrated}; placeholders={placeholders}"
    elif placeholders:
        status = "WARNING"
        msg = f"object placeholders remain: {placeholders}"
    elif source_equations and formatted_math < source_equations:
        status = "WARNING"
        msg = f"body source equations={source_equations}; formatted math={formatted_math}; front/non-body objects excluded={excluded_front_objects}; migrated={migrated}"
    elif source_figures and not migrated.get("figure") and formatted_inv.coverage.get("media_part_count", 0) == 0:
        status = "WARNING"
        msg = f"body source figures={source_figures}; front/non-body objects excluded={excluded_front_objects}; no migrated figure/media evidence"
    else:
        status = "PASS"
        msg = f"body source tables={source_tables}; formatted tables={formatted_tables}; body source figures={source_figures}; body source equations={source_equations}; formatted math={formatted_math}; front/non-body objects excluded={excluded_front_objects}; migrated={migrated}"
    return _check("source_object_coverage", status, msg)


def _risky_object_policy_check(model: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    risky = list(model.get("risky_objects") or [])
    policy = ((model.get("metadata") or {}).get("risky_object_policy") or {}) if isinstance(model.get("metadata"), dict) else {}
    skipped = (result.get("summary") or {}).get("skipped_risky_objects") or {}
    merged = (result.get("summary") or {}).get("note_comment_parts_merged") or {}
    anchors = (result.get("summary") or {}).get("reference_anchor_policy") or {}
    if not risky:
        return _check("source_risky_object_policy", "PASS", "no risky objects detected")
    part_risks = [item for item in risky if item.get("role") in {"footnotes", "endnotes", "comments"}]
    note_comment_reference_risks = [
        item
        for item in risky
        if item.get("role") not in {"footnotes", "endnotes", "comments"}
        and any("note reference" in str(reason) or "comment reference" in str(reason) for reason in (item.get("reasons") or []))
    ]
    other_reference_risks = [
        item
        for item in risky
        if item.get("role") not in {"footnotes", "endnotes", "comments"}
        and not any("note reference" in str(reason) or "comment reference" in str(reason) for reason in (item.get("reasons") or []))
    ]
    merged_total = sum(int(value or 0) for value in merged.values()) if isinstance(merged, dict) else 0
    anchor_total = sum(int(value or 0) for key, value in anchors.items() if key != "paragraphs_preserved") if isinstance(anchors, dict) else 0
    if note_comment_reference_risks and merged_total == 0:
        status = "WARNING"
    elif other_reference_risks and anchor_total == 0:
        status = "WARNING"
    elif skipped:
        status = "WARNING"
    elif part_risks and not note_comment_reference_risks and not other_reference_risks and merged_total == 0:
        status = "WARNING"
    else:
        status = "PASS"
    message = (
        "risky_objects={count}; action={action}; counts={counts}; reason_counts={reasons}; merged={merged}; anchors={anchors}; skipped={skipped}"
    ).format(
        count=len(risky),
        action=policy.get("action") or "conservative_visible_anchor_only_requires_manual_or_future_part_merge",
        counts=policy.get("counts") or _risky_counts(risky),
        reasons=policy.get("reason_counts") or {},
        merged=merged,
        anchors=anchors,
        skipped=skipped,
    )
    return _check("source_risky_object_policy", status, message)


def _risky_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        role = str(item.get("role") or "unknown")
        counts[role] = counts.get(role, 0) + 1
    return counts


def _list_numbering_policy_check(model: dict[str, Any], result: dict[str, Any], formatted_path: Path) -> dict[str, Any]:
    policy = ((model.get("metadata") or {}).get("list_numbering_policy") or {}) if isinstance(model.get("metadata"), dict) else {}
    expected = int(policy.get("paragraph_count") or model.get("summary", {}).get("list_numbering_paragraph_count") or 0)
    rebuild_policy = (result.get("summary") or {}).get("list_numbering_policy") or {}
    if expected <= 0:
        return _check("source_list_numbering_policy", "PASS", "no source list numbering paragraphs detected")
    preserved = int(rebuild_policy.get("paragraphs_preserved") or 0)
    part_merged = int(rebuild_policy.get("numbering_part_merged") or 0)
    skipped = (result.get("summary") or {}).get("skipped_risky_objects") or {}
    formatted_numbered = _formatted_numbered_paragraph_count(formatted_path)
    status = "PASS" if preserved >= expected and part_merged and formatted_numbered >= expected and not _numbering_skip_counts(skipped) else "WARNING"
    message = (
        "source_numbered_paragraphs={expected}; preserved={preserved}; formatted_numbered={formatted}; "
        "policy={policy}; skipped={skipped}"
    ).format(
        expected=expected,
        preserved=preserved,
        formatted=formatted_numbered,
        policy=rebuild_policy,
        skipped={key: value for key, value in skipped.items() if "number" in str(key)},
    )
    return _check("source_list_numbering_policy", status, message)


def _formatted_numbered_paragraph_count(formatted_path: Path) -> int:
    with zipfile.ZipFile(formatted_path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    return len(root.findall(".//w:pPr/w:numPr/w:numId", NS))


def _numbering_skip_counts(skipped: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in skipped.items() if "number" in str(key)}


def _caption_reference_policy_check(
    model: dict[str, Any],
    result: dict[str, Any],
    formatted_path: Path,
    text: str,
) -> dict[str, Any]:
    policy = ((model.get("metadata") or {}).get("caption_reference_policy") or {}) if isinstance(model.get("metadata"), dict) else {}
    if not policy:
        return _check("source_caption_reference_policy", "PASS", "no caption/reference profile detected")
    compact_text = _compact(text)
    figure_caption_labels = [str(item) for item in policy.get("figure_caption_labels") or []]
    table_caption_labels = [str(item) for item in policy.get("table_caption_labels") or []]
    body_figure_labels = [str(item) for item in policy.get("body_figure_reference_labels") or []]
    body_table_labels = [str(item) for item in policy.get("body_table_reference_labels") or []]
    required_labels = sorted(set(figure_caption_labels + table_caption_labels + body_figure_labels + body_table_labels))
    missing_labels = [label for label in required_labels if _compact(label) not in compact_text]
    unresolved = list(policy.get("unresolved_figure_reference_labels") or []) + list(policy.get("unresolved_table_reference_labels") or [])
    expected_seq = int(policy.get("caption_sequence_field_count") or 0)
    caption_field_policy = (result.get("summary") or {}).get("caption_field_policy") or {}
    preserved_seq = int(caption_field_policy.get("sequence_fields") or 0)
    formatted_seq = _formatted_sequence_field_count(formatted_path)
    skipped = (result.get("summary") or {}).get("skipped_risky_objects") or {}
    caption_skips = _caption_field_skip_counts(skipped)
    status = "PASS"
    reasons: list[str] = []
    if missing_labels:
        status = "WARNING"
        reasons.append(f"missing_labels={missing_labels[:8]}")
    if unresolved:
        status = "WARNING"
        reasons.append(f"unresolved_source_refs={unresolved[:8]}")
    if expected_seq and (preserved_seq < expected_seq or formatted_seq < expected_seq or caption_skips):
        status = "WARNING"
        reasons.append(
            f"sequence_fields source={expected_seq}, preserved={preserved_seq}, formatted={formatted_seq}, skipped={caption_skips}"
        )
    message = (
        "figure_captions={fig_caps}; table_captions={tbl_caps}; body_figure_refs={fig_refs}; "
        "body_table_refs={tbl_refs}; seq_source={seq_source}; seq_preserved={seq_preserved}; "
        "seq_formatted={seq_formatted}; unresolved={unresolved}; missing={missing}"
    ).format(
        fig_caps=len(figure_caption_labels),
        tbl_caps=len(table_caption_labels),
        fig_refs=len(body_figure_labels),
        tbl_refs=len(body_table_labels),
        seq_source=expected_seq,
        seq_preserved=preserved_seq,
        seq_formatted=formatted_seq,
        unresolved=len(unresolved),
        missing=len(missing_labels),
    )
    if reasons:
        message += "; " + "; ".join(reasons)
    return _check("source_caption_reference_policy", status, message)


def _formatted_sequence_field_count(formatted_path: Path) -> int:
    with zipfile.ZipFile(formatted_path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    count = 0
    for instr in root.findall(".//w:instrText", NS):
        if re.search(r"\bSEQ\b", instr.text or "", re.I):
            count += 1
    for field in root.findall(".//w:fldSimple", NS):
        if re.search(r"\bSEQ\b", field.attrib.get(f"{{{W_NS}}}instr") or field.attrib.get("instr") or "", re.I):
            count += 1
    return count


def _caption_field_skip_counts(skipped: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in skipped.items() if "caption" in str(key) or "sequence" in str(key)}


def _cover_source_check(model: dict[str, Any], formatted_inv: Any, text: str) -> dict[str, Any]:
    front = model.get("front_matter") or {}
    cover_refs = list(front.get("cover_candidates") or [])
    cover_tables = [ref for ref in cover_refs if ref.get("role") == "table_object" or ref.get("block_kind") == "table"]
    if not cover_tables:
        return _check("cover_source_transfer", "PASS", "no source cover table candidate detected")
    first_table_index = next(
        (
            index
            for index, child in enumerate(formatted_inv.body.get("children", []))
            if child.get("kind") == "table"
        ),
        None,
    )
    if first_table_index is None:
        return _check("cover_source_transfer", "BLOCKING", f"source cover tables={len(cover_tables)}; no formatted table present")
    sample_tokens = _cover_sample_tokens(cover_tables)
    matched = [token for token in sample_tokens if token in text]
    status = "PASS" if matched else "WARNING"
    message = (
        f"source cover tables={len(cover_tables)}; first formatted table index={first_table_index}; matched_tokens={matched[:5]}"
        if matched
        else f"source cover tables={len(cover_tables)}; first formatted table index={first_table_index}; no sample token matched"
    )
    return _check("cover_source_transfer", status, message)


def _cover_sample_tokens(cover_refs: list[dict[str, Any]]) -> list[str]:
    tokens: list[str] = []
    for ref in cover_refs:
        text = str(ref.get("text_preview") or "")
        for pattern in [r"\d{10,}", r"[\u4e00-\u9fff]{2,}(?:学院|工程|班|系统|设计)", r"[A-Z][A-Za-z ]{5,}"]:
            for match in re.findall(pattern, text):
                token = str(match).strip()
                if len(token) >= 4 and token not in tokens:
                    tokens.append(token)
        if len(tokens) >= 8:
            break
    return tokens[:8]


def _formatted_math_count(formatted_inv: Any) -> int:
    return sum(
        int((child.get("object_summary") or {}).get("math_count") or 0)
        for child in formatted_inv.body.get("children", [])
    )


def _chapters_present(model: dict[str, Any], text: str) -> bool:
    chapters = (model.get("body") or {}).get("chapters", [])
    if not chapters:
        return False
    for chapter in chapters:
        title = str(chapter.get("title") or "").strip()
        if title and not _heading_title_present(title, text):
            return False
    return True


def _heading_tree_check(model: dict[str, Any], text: str) -> dict[str, Any]:
    headings = [
        {"level": int(node.get("level") or 1), "title": str(node.get("title") or "").strip()}
        for node in _iter_heading_nodes((model.get("body") or {}).get("chapters", []))
        if str(node.get("title") or "").strip()
    ]
    missing = [item for item in headings if not _heading_title_present(item["title"], text)]
    status = "PASS" if headings and not missing else "BLOCKING"
    message = f"headings checked={len(headings)}; missing={len(missing)}"
    if missing:
        message += "; first_missing=" + ", ".join(item["title"] for item in missing[:5])
    return _check("source_heading_tree_completeness", status, message)


def _heading_title_present(title: str, text: str) -> bool:
    if not title:
        return True
    if title in text:
        return True
    normalized_title = _normalized_heading_text(title)
    normalized_text = _compact(text)
    if normalized_title and normalized_title in normalized_text:
        return True
    stripped = _normalized_heading_text(_strip_heading_number(title))
    return bool(stripped and stripped in normalized_text)


def _normalized_heading_text(value: str) -> str:
    return _compact(value).replace("第", "").replace("章", "", 1) if value else ""


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value or "")


def _strip_heading_number(value: str) -> str:
    text = str(value or "").strip()
    match = re.match(r"^第\s*[一二三四五六七八九十百千万0-9]+\s*[章节]\s*(.+)$", text)
    if match:
        return match.group(1).strip()
    match = re.match(r"^\d+(?:\.\d+)*\s+(.+)$", text)
    if match:
        return match.group(1).strip()
    return text


def _heading_numbering_check(profile: dict[str, Any], formatted_path: Path) -> dict[str, Any]:
    heading_numbering = (profile.get("observed_structure") or {}).get("heading_numbering") or {}
    required = {
        role: config
        for role, config in heading_numbering.items()
        if role in {"heading_1", "heading_2", "heading_3"}
        and ((config or {}).get("num_id") or (config or {}).get("suppress_generated_num_pr"))
    }
    if not required:
        return _check("template_heading_numbering_parity", "PASS", "template heading numbering profile is absent or not required")
    observed = _observed_heading_numbering(formatted_path)
    missing: list[str] = []
    checked = 0
    for role, expected in required.items():
        actual = observed.get(role) or {}
        if not actual.get("sample_count"):
            missing.append(f"{role}: no heading sample")
            continue
        checked += 1
        actual_numbered = actual.get("numbered") or {}
        if expected.get("suppress_generated_num_pr"):
            if actual_numbered.get("num_id") is not None:
                missing.append(f"{role}: expected no generated numPr, found num_id {actual_numbered.get('num_id')}")
            continue
        if str(actual_numbered.get("num_id")) != str(expected.get("num_id")):
            missing.append(f"{role}: num_id {actual_numbered.get('num_id')}!={expected.get('num_id')}")
        if expected.get("ilvl") is not None and str(actual_numbered.get("ilvl")) != str(expected.get("ilvl")):
            missing.append(f"{role}: ilvl {actual_numbered.get('ilvl')}!={expected.get('ilvl')}")
    status = "PASS" if checked and not missing else "WARNING"
    message = f"roles checked={checked}; required={sorted(required)}; observed={observed}"
    if missing:
        message += "; mismatches=" + "; ".join(missing[:8])
    return _check("template_heading_numbering_parity", status, message)


def _observed_heading_numbering(formatted_path: Path) -> dict[str, dict[str, Any]]:
    with zipfile.ZipFile(formatted_path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    body = root.find("w:body", NS)
    if body is None:
        return {}
    samples: dict[str, list[dict[str, Any]]] = {role: [] for role in ["heading_1", "heading_2", "heading_3"]}
    for child in body:
        if child.tag != f"{{{W_NS}}}p":
            continue
        text = "".join(node.text or "" for node in child.findall(".//w:t", NS)).strip()
        if not text:
            continue
        role = _numbered_heading_role(child)
        if role:
            samples[role].append(
                {
                    "num_id": _paragraph_num_id(child),
                    "ilvl": _paragraph_ilvl(child),
                    "text_preview": text[:80],
                }
            )
    return {role: _summarize_numbering_samples(values) for role, values in samples.items() if values}


def _numbered_heading_role(paragraph: ET.Element) -> str | None:
    style_id = _paragraph_style(paragraph)
    if style_id == "1":
        return "heading_1"
    if style_id == "2":
        return "heading_2"
    if style_id == "3":
        return "heading_3"
    return None


def _paragraph_num_id(paragraph: ET.Element) -> str | None:
    node = paragraph.find("w:pPr/w:numPr/w:numId", NS)
    return _attr(node, "val")


def _paragraph_ilvl(paragraph: ET.Element) -> str | None:
    node = paragraph.find("w:pPr/w:numPr/w:ilvl", NS)
    return _attr(node, "val")


def _summarize_numbering_samples(samples: list[dict[str, Any]]) -> dict[str, Any]:
    numbered = [sample for sample in samples if sample.get("num_id") is not None]
    return {
        "sample_count": len(samples),
        "numbered_sample_count": len(numbered),
        "num_id": _counter_value([sample.get("num_id") for sample in samples]),
        "ilvl": _counter_value([sample.get("ilvl") for sample in samples]),
        "numbered": {
            "num_id": _counter_value([sample.get("num_id") for sample in numbered]),
            "ilvl": _counter_value([sample.get("ilvl") for sample in numbered]),
        },
        "examples": [sample.get("text_preview") for sample in samples[:3]],
    }


def _section_content_coverage_check(model: dict[str, Any], text: str) -> dict[str, Any]:
    coverage = (model.get("body") or {}).get("section_content_coverage") or {}
    nodes = list(coverage.get("nodes") or [])
    if not nodes:
        return _check("source_section_content_coverage", "WARNING", "section content coverage profile is absent")
    content_nodes = [
        node
        for node in nodes
        if int(node.get("direct_content_count") or 0) > 0
        or int(node.get("descendant_content_count") or 0) > 0
    ]
    missing_samples: list[str] = []
    checked_samples = 0
    for node in nodes:
        for preview in node.get("first_text_previews") or []:
            sample = str(preview or "").strip()
            if not sample:
                continue
            checked_samples += 1
            if not _text_sample_present(sample, text):
                missing_samples.append(sample)
                break
    summary = coverage.get("summary") or {}
    status = "PASS" if content_nodes and not missing_samples else "WARNING"
    message = (
        "nodes={nodes}; content_nodes={content_nodes}; empty_nodes={empty_nodes}; "
        "checked_text_samples={checked}; missing_samples={missing}"
    ).format(
        nodes=len(nodes),
        content_nodes=len(content_nodes),
        empty_nodes=summary.get("empty_section_node_count", 0),
        checked=checked_samples,
        missing=len(missing_samples),
    )
    if missing_samples:
        message += "; first_missing=" + ", ".join(missing_samples[:5])
    return _check("source_section_content_coverage", status, message)


def _text_sample_present(sample: str, text: str) -> bool:
    if sample in text:
        return True
    compact_sample = _compact(sample)
    compact_text = _compact(text)
    if compact_sample and compact_sample in compact_text:
        return True
    prefix = compact_sample.split("…", 1)[0].strip()
    if prefix and prefix in compact_text:
        return True
    if len(compact_sample) > 120:
        window = compact_sample[:120]
        return bool(window and window in compact_text)
    return False


def _section_content_assignment_check(model: dict[str, Any], text: str) -> dict[str, Any]:
    coverage = (model.get("body") or {}).get("section_content_coverage") or {}
    nodes = list(coverage.get("nodes") or [])
    if not nodes:
        return _check("source_section_content_assignment", "WARNING", "section content assignment profile is absent")
    empty_nodes = [
        node
        for node in nodes
        if str(node.get("content_scope") or "") == "empty"
        or str(node.get("judgment_status") or "") == "WARNING"
    ]
    rendered_missing: list[str] = []
    checked_headings = 0
    for node in nodes:
        title = str(node.get("title") or "").strip()
        if not title:
            continue
        checked_headings += 1
        if not _heading_title_present(title, text):
            rendered_missing.append(title)
            if len(rendered_missing) >= 5:
                break
    summary = coverage.get("summary") or {}
    scope_counts = _scope_counts(nodes)
    status = "PASS" if not empty_nodes and not rendered_missing else "WARNING"
    message = (
        "nodes={nodes}; checked_headings={checked}; empty_or_warning_nodes={empty}; "
        "scopes={scopes}; judgment_status_counts={judgments}"
    ).format(
        nodes=len(nodes),
        checked=checked_headings,
        empty=len(empty_nodes),
        scopes=scope_counts,
        judgments=summary.get("judgment_status_counts") or {},
    )
    if empty_nodes:
        message += "; first_empty=" + " | ".join(_node_path_label(node) for node in empty_nodes[:5])
    if rendered_missing:
        message += "; first_missing_heading=" + " | ".join(rendered_missing[:5])
    return _check("source_section_content_assignment", status, message)


def _scope_counts(nodes: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for node in nodes:
        scope = str(node.get("content_scope") or "unknown")
        counts[scope] = counts.get(scope, 0) + 1
    return counts


def _node_path_label(node: dict[str, Any]) -> str:
    path = [str(item).strip() for item in node.get("heading_path") or [] if str(item).strip()]
    return " > ".join(path) if path else str(node.get("title") or "")


def _iter_heading_nodes(nodes: list[dict[str, Any]]) -> Any:
    for node in nodes:
        yield node
        children = node.get("children")
        if children is None:
            children = node.get("sections") if int(node.get("level") or 1) == 1 else node.get("subsections")
        yield from _iter_heading_nodes(list(children or []))


def _check(check_id: str, status: str, message: str) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message}


def _docx_main_text(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    return "".join(node.text or "" for node in root.findall(".//w:t", NS))


def _read_json(value: dict[str, Any] | str | Path) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return json.loads(Path(value).read_text(encoding="utf-8"))
