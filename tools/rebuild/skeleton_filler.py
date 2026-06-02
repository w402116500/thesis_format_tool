"""Phase 110 skeleton filler MVP."""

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

from tools.core.ooxml_package import OoxmlPackage
from tools.db.repositories import sha256_file

from .openxml_inventory import NS, W_NS
from .render_planner import RenderPlan
from .schemas import RebuildArtifact, RebuildResult, RebuildStepResult

REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
NOTE_COMMENT_PARTS = {
    "footnotes": {
        "part_name": "word/footnotes.xml",
        "root_local": "footnotes",
        "item_local": "footnote",
        "reference_local": "footnoteReference",
        "rel_type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes",
        "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
        "merged_count_key": "footnotes",
    },
    "endnotes": {
        "part_name": "word/endnotes.xml",
        "root_local": "endnotes",
        "item_local": "endnote",
        "reference_local": "endnoteReference",
        "rel_type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/endnotes",
        "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.endnotes+xml",
        "merged_count_key": "endnotes",
    },
    "comments": {
        "part_name": "word/comments.xml",
        "root_local": "comments",
        "item_local": "comment",
        "reference_local": "commentReference",
        "rel_type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments",
        "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml",
        "merged_count_key": "comments",
    },
}
NUMBERING_PART_NAME = "word/numbering.xml"
NUMBERING_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering"
NUMBERING_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"

ET.register_namespace("w", W_NS)
ET.register_namespace("r", R_NS)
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


class SkeletonFiller:
    """Fill a template skeleton from a render plan and source semantic model."""

    def fill(
        self,
        *,
        skeleton_docx: str | Path,
        output_docx: str | Path,
        render_plan: RenderPlan | dict[str, Any] | str | Path,
        source_semantic_model: dict[str, Any] | str | Path,
        template_profile: dict[str, Any] | str | Path | None = None,
        result_json: str | Path | None = None,
        validate_output: bool = True,
    ) -> RebuildResult:
        skeleton_path = Path(skeleton_docx)
        output_path = Path(output_docx)
        if not skeleton_path.is_file():
            raise FileNotFoundError(f"Skeleton DOCX not found: {skeleton_path}")
        if output_path.resolve() == skeleton_path.resolve():
            raise ValueError("output_docx must not overwrite skeleton_docx")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        plan = _coerce_plan(render_plan)
        model = _read_json(source_semantic_model)
        profile = _read_json(template_profile) if template_profile else {}
        style_roles = _style_roles_with_profile_formats(profile)
        candidates = _candidate_text_map(model)
        risky_policy = ((model.get("metadata") or {}).get("risky_object_policy") or {}) if isinstance(model.get("metadata"), dict) else {}
        with zipfile.ZipFile(skeleton_path, "r") as src:
            document_xml = src.read("word/document.xml")
            source_fragments = _SourceFragments.from_docx(model.get("source_path"))
            body_children = _build_body_children(
        model,
        candidates,
        style_roles,
        source_fragments,
        skeleton_document_xml=document_xml,
            )
            skeleton_rels_xml = _zip_read(src, "word/_rels/document.xml.rels")
            skeleton_content_types_xml = _zip_read(src, "[Content_Types].xml")
            skeleton_names = set(src.namelist())
            _prepare_source_relationships(source_fragments, body_children, skeleton_rels_xml, skeleton_names)
            source_fragments.prepare_note_comment_merges(
                skeleton_docx=skeleton_path,
                body_children=body_children,
                skeleton_rels_xml=skeleton_rels_xml,
                skeleton_content_types_xml=skeleton_content_types_xml,
            )
            source_fragments.prepare_numbering_merge(
                skeleton_docx=skeleton_path,
                body_children=body_children,
                skeleton_rels_xml=skeleton_rels_xml,
                skeleton_content_types_xml=skeleton_content_types_xml,
            )
            new_document_xml = _replace_skeleton_body(document_xml, body_children)
            with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
                source_parts = source_fragments.used_package_parts()
                merged_note_comment_parts = source_fragments.merged_note_comment_part_bytes()
                merged_numbering_part = source_fragments.merged_numbering_part_bytes()
                for info in src.infolist():
                    if info.filename in {"word/document.xml", "word/_rels/document.xml.rels", "[Content_Types].xml"}:
                        continue
                    if info.filename in source_parts or info.filename in merged_note_comment_parts or info.filename in merged_numbering_part:
                        continue
                    data = src.read(info.filename)
                    dst.writestr(info, data)
                dst.writestr("word/document.xml", new_document_xml)
                merged_rels = source_fragments.merged_document_rels_xml(skeleton_rels_xml)
                if merged_rels is not None:
                    dst.writestr("word/_rels/document.xml.rels", merged_rels)
                if skeleton_content_types_xml is not None:
                    dst.writestr("[Content_Types].xml", source_fragments.merged_content_types_xml(skeleton_content_types_xml))
                for part_name, data in source_fragments.used_package_part_bytes().items():
                    if part_name not in skeleton_names:
                        dst.writestr(part_name, data)
                for rels_name, data in source_fragments.used_sidecar_relationship_bytes().items():
                    if rels_name not in skeleton_names:
                        dst.writestr(rels_name, data)
                for part_name, data in merged_note_comment_parts.items():
                    dst.writestr(part_name, data)
                for part_name, data in merged_numbering_part.items():
                    dst.writestr(part_name, data)
        validation = {"requested": validate_output, "ok": None}
        if validate_output:
            validation_result = OoxmlPackage().validate(output_path, original_docx=skeleton_path)
            validation = {
                "requested": True,
                "ok": validation_result.ok,
                "returncode": validation_result.returncode,
                "message": validation_result.message[:500],
            }
        status = "PASS" if (not validate_output or validation.get("ok")) else "WARNING"
        steps = [
            RebuildStepResult(
                action_id=op["operation_id"],
                source_block_id=None,
                target_slot_id=op.get("target_slot_id"),
                status="applied",
                message=op.get("reason") or op.get("operation"),
                output_position_id=f"phase110:{index:04d}",
                metadata={"operation": op.get("operation"), "source_ref_count": len(op.get("source_refs") or [])},
            )
            for index, op in enumerate(plan.operations)
        ]
        result = RebuildResult.create(
            task_id=plan.task_id,
            status=status,
            deliverable=output_path.exists() and zipfile.is_zipfile(output_path),
            artifacts=[
                RebuildArtifact("formatted_docx", str(output_path), file_hash=sha256_file(output_path)),
            ],
            steps=steps,
            summary={
                "rebuilder": "SkeletonFiller",
                "body_child_count": len(body_children),
                "source_chapter_count": model.get("summary", {}).get("chapter_count", 0),
                "source_object_count": model.get("summary", {}).get("object_count", 0),
                "source_risky_object_count": model.get("summary", {}).get("risky_object_count", 0),
                "risky_object_policy": risky_policy,
                "skipped_risky_objects": source_fragments.skipped_risky_counts,
                "note_comment_parts_merged": source_fragments.note_comment_merge_counts,
                "reference_anchor_policy": source_fragments.reference_anchor_policy_counts,
                "list_numbering_policy": source_fragments.list_numbering_policy_counts,
                "caption_field_policy": source_fragments.caption_field_policy_counts,
                "objects_migrated": source_fragments.migration_counts,
                "object_placeholders": source_fragments.placeholder_counts,
                "source_package_parts_copied": len(source_fragments.used_package_parts()),
                "source_sidecar_relationships_copied": len(source_fragments.used_sidecar_relationship_bytes()),
                "source_package_part_remap": dict(source_fragments.package_part_remap),
                "source_package_part_relationship_remap": {
                    part_name: dict(remap)
                    for part_name, remap in source_fragments.package_part_relationship_remap.items()
                },
                "render_operation_count": len(plan.operations),
                "validation": validation,
                "skeleton_hash": sha256_file(skeleton_path),
                "output_hash": sha256_file(output_path),
            },
        )
        if result_json:
            result.write_json(result_json)
        return result


def _build_body_children(
    model: dict[str, Any],
    candidates: dict[str, dict[str, Any]],
    style_roles: dict[str, str | None],
    source_fragments: "_SourceFragments",
    skeleton_document_xml: bytes | None = None,
) -> list[ET.Element]:
    children: list[ET.Element] = []
    profile_formats = _profile_effective_formats(style_roles)
    front = model.get("front_matter") or {}
    cover_children = _cover_children(front, candidates, style_roles, source_fragments, skeleton_document_xml)
    children.extend(cover_children)
    if front.get("abstract_heading") or front.get("abstract_blocks"):
        abstract_heading_text = _ref_text(front.get("abstract_heading") or {}, candidates) or "摘 要"
        abstract_style = style_roles.get("abstract")
        children.append(
            _abstract_heading_paragraph(
                _normalize_template_abstract_heading(abstract_heading_text),
                style_id=abstract_style or style_roles.get("heading_1") or style_roles.get("body"),
                effective_format=(profile_formats.get("abstract") if abstract_style else profile_formats.get("heading_1")),
                omit_direct_run_size=bool(abstract_style),
            )
        )
        for ref in front.get("abstract_blocks") or []:
            _append_source_or_template_paragraph(
                children,
                ref,
                candidates,
                style_id=style_roles.get("body"),
                effective_format=profile_formats.get("body"),
                source_fragments=source_fragments,
            )
    for ref in front.get("keywords") or []:
        _append_source_or_template_paragraph(
            children,
            ref,
            candidates,
            style_id=style_roles.get("body"),
            effective_format=profile_formats.get("body"),
            source_fragments=source_fragments,
        )
    for abstract in front.get("additional_abstracts") or []:
        heading_text = _ref_text((abstract or {}).get("heading") or {}, candidates) or "Abstract"
        abstract_style = style_roles.get("abstract")
        children.append(
            _abstract_heading_paragraph(
                _normalize_template_abstract_heading(heading_text),
                style_id=abstract_style or style_roles.get("heading_1") or style_roles.get("body"),
                effective_format=(profile_formats.get("abstract") if abstract_style else profile_formats.get("heading_1")),
                omit_direct_run_size=bool(abstract_style),
            )
        )
        for ref in (abstract or {}).get("blocks") or []:
            _append_source_or_template_paragraph(
                children,
                ref,
                candidates,
                style_id=style_roles.get("body"),
                effective_format=profile_formats.get("body"),
                source_fragments=source_fragments,
            )
    children.extend(
        _toc_field_elements(
            style_id=style_roles.get("toc") or style_roles.get("heading_1"),
            effective_format=profile_formats.get("toc") or profile_formats.get("heading_1"),
        )
    )
    for chapter in (model.get("body") or {}).get("chapters", []):
        _append_heading_node(children, chapter, candidates, style_roles, source_fragments, profile_formats)
    refs = model.get("references") or {}
    if refs.get("heading") or refs.get("items"):
        children.append(_paragraph("参考文献", style_id=style_roles.get("heading_1") or style_roles.get("references"), effective_format=profile_formats.get("heading_1")))
        for ref in refs.get("items") or []:
            _append_source_or_template_paragraph(
                children,
                ref,
                candidates,
                style_id=style_roles.get("body"),
                effective_format=profile_formats.get("body"),
                source_fragments=source_fragments,
            )
    if not children:
        children.append(_paragraph("", style_id=style_roles.get("body"), effective_format=profile_formats.get("body")))
    return children


def _profile_effective_formats(style_roles: dict[str, str | None]) -> dict[str, dict[str, Any]]:
    # Backward-compatible placeholder.  The caller passes only style_roles in
    # early Phase110 APIs, so the richer profile is attached by
    # `_style_roles_with_profile_formats` before body construction.
    return dict(style_roles.get("__effective_formats__") or {})  # type: ignore[arg-type]


def _normalize_template_abstract_heading(value: str) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"摘\s*要", text):
        return "摘  要"
    return text


def _abstract_heading_paragraph(
    text: str,
    *,
    style_id: str | None,
    effective_format: dict[str, Any] | None,
    omit_direct_run_size: bool,
) -> ET.Element:
    paragraph = _paragraph(
        text,
        style_id=style_id,
        effective_format=effective_format,
        omit_direct_run_size=omit_direct_run_size,
    )
    if omit_direct_run_size:
        return paragraph
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    p_style = p_pr.find("w:pStyle", NS)
    if p_style is not None:
        p_pr.remove(p_style)
    if p_pr.find("w:outlineLvl", NS) is None:
        outline = ET.Element(_qn("outlineLvl"))
        outline.set(_qn("val"), "9")
        _insert_ppr_child_ordered(p_pr, outline)
    return paragraph


def _style_roles_with_profile_formats(profile: dict[str, Any]) -> dict[str, Any]:
    roles = dict(profile.get("style_roles") or {})
    formats = (profile.get("observed_structure") or {}).get("effective_formats") or {}
    if formats:
        roles["__effective_formats__"] = formats
    heading_numbering = (profile.get("observed_structure") or {}).get("heading_numbering") or {}
    if heading_numbering:
        roles["__heading_numbering__"] = heading_numbering
    heading_text_patterns = (profile.get("observed_structure") or {}).get("heading_text_patterns") or {}
    if heading_text_patterns:
        roles["__heading_text_patterns__"] = heading_text_patterns
    return roles


def _cover_children(
    front: dict[str, Any],
    candidates: dict[str, dict[str, Any]],
    style_roles: dict[str, str | None],
    source_fragments: "_SourceFragments",
    skeleton_document_xml: bytes | None,
) -> list[ET.Element]:
    refs = list(front.get("cover_candidates") or [])
    if not refs:
        return []
    filled_template_cover = _filled_template_cover_children(refs, candidates, skeleton_document_xml, style_roles)
    if filled_template_cover:
        return filled_template_cover
    children: list[ET.Element] = []
    copied_tables = 0
    for ref in refs:
        block = candidates.get(ref.get("candidate_id") or "", ref)
        if block.get("role") == "table_object" or block.get("block_kind") == "table":
            migrated = source_fragments.element_for_block(block, expected_tag=_qn("tbl"), object_type="cover_table")
            if migrated is not None:
                _normalize_table_controls(migrated)
                children.append(migrated)
                copied_tables += 1
    if copied_tables:
        return children
    # Fallback for synthetic/simple documents where the cover is represented by
    # paragraphs rather than a table.  Keep it template-styled and avoid copying
    # blank spacer paragraphs.
    profile_formats = _profile_effective_formats(style_roles)
    children.append(
        _paragraph(
            "【封面信息】",
            style_id=style_roles.get("heading_1") or style_roles.get("body"),
            effective_format=profile_formats.get("heading_1") or profile_formats.get("body"),
        )
    )
    for ref in refs[:12]:
        text = _ref_text(ref, candidates)
        if text:
            children.append(_paragraph(text, style_id=style_roles.get("body"), effective_format=profile_formats.get("body")))
    return children


def _filled_template_cover_children(
    refs: list[dict[str, Any]],
    candidates: dict[str, dict[str, Any]],
    skeleton_document_xml: bytes | None,
    style_roles: dict[str, str | None],
) -> list[ET.Element]:
    if not skeleton_document_xml:
        return []
    root = ET.fromstring(skeleton_document_xml)
    body = root.find("w:body", NS)
    if body is None:
        return []
    body_children = [child for child in list(body) if child.tag != _qn("sectPr")]
    cover_end = _first_cover_break_index(body_children)
    if cover_end <= 0:
        return []
    cover_children = [_clone(child) for child in body_children[:cover_end]]
    values = _cover_field_values(refs, candidates)
    if values:
        _fill_template_cover_tables(cover_children, values, style_roles)
    return cover_children


def _first_cover_break_index(children: list[ET.Element]) -> int:
    for index, child in enumerate(children):
        text = _element_text(child).strip()
        compact = re.sub(r"\s+", "", text)
        if compact in {"摘要", "中文摘要", "Abstract", "ABSTRACT"} or compact.startswith("目录") or re.match(r"^\d+\s+\S+", text):
            return index
    return 0


def _cover_field_values(refs: list[dict[str, Any]], candidates: dict[str, dict[str, Any]]) -> dict[str, str]:
    cover_texts = [_ref_text(ref, candidates) for ref in refs]
    values: dict[str, str] = {}
    for item in cover_texts:
        for key, value in _cover_values_from_labeled_text(item).items():
            value = _clean_cover_value(value)
            if _prefer_cover_value(key, values.get(key), value):
                values[key] = value
        if not values.get("题目"):
            title = _cover_title_from_text(item)
            if title:
                values["题目"] = title
        if not values.get("完成日期"):
            date = _cover_date_from_text(item)
            if date:
                values["完成日期"] = date
    # Fallback for unusual files where labels are split across candidates.  Do
    # not let later/truncated bilingual cover pages override complete values
    # already extracted from the first source cover table.
    combined_values = _cover_values_from_labeled_text("\n".join(cover_texts))
    for key, value in combined_values.items():
        value = _clean_cover_value(value)
        if _prefer_cover_value(key, values.get(key), value):
            values[key] = value
    if values.get("专业") and not values.get("班级"):
        split = _split_major_class(values["专业"])
        if split:
            values["专业"], values["班级"] = split
    for key, value in list(values.items()):
        values[key] = _clean_cover_value(value)
    return {key: value for key, value in values.items() if value}


def _prefer_cover_value(key: str, existing: str | None, candidate: str) -> bool:
    value = _clean_cover_value(candidate)
    if not value:
        return False
    if not existing:
        return True
    if _looks_contaminated_cover_value(value) and not _looks_contaminated_cover_value(existing):
        return False
    if _looks_contaminated_cover_value(existing) and not _looks_contaminated_cover_value(value):
        return True
    # The target template labels are Chinese.  Prefer a Chinese source-table
    # value over a later English/preview-truncated bilingual duplicate.
    if key in {"学院", "专业", "班级", "学生姓名", "指导教师", "完成日期"}:
        existing_cjk = _contains_cjk(existing)
        candidate_cjk = _contains_cjk(value)
        if existing_cjk and not candidate_cjk:
            return False
        if candidate_cjk and not existing_cjk:
            return True
    if "…" in existing and "…" not in value:
        return True
    if "…" in value and "…" not in existing:
        return False
    return False


def _contains_cjk(value: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", value or ""))


def _looks_contaminated_cover_value(value: str) -> bool:
    return bool(
        re.search(
            r"(原创性声明|版权使用授权声明|Graduation Thesis|Project\)|毕业设计[（(]论文[）)]|本人郑重声明|本人呈交)",
            value or "",
            flags=re.I,
        )
    )


def _cover_values_from_labeled_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    markers = [
        ("学院", r"学\s*院\s*[:：]+|School\s*[:：]+"),
        ("专业", r"专\s*业\s*班\s*级\s*[:：]+|Major and Class\s*[:：]+"),
        ("学号", r"学\s*号\s*[:：]+|Student ID No\.?\s*[:：]+"),
        ("学生姓名", r"学\s*生\s*姓\s*名\s*[:：]+|Name\s*[:：]+"),
        ("指导教师", r"指\s*导\s*教\s*师\s*[:：]+|Supervisor\s*[:：]+"),
    ]
    marker_pattern = "|".join(f"(?P<{key}>{pattern})" for key, pattern in markers)
    matches = list(re.finditer(marker_pattern, text, re.I))
    for index, match in enumerate(matches):
        key = next((name for name, value in match.groupdict().items() if value), "")
        if not key:
            continue
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        raw = text[start:end]
        value = _clean_labeled_cover_segment(raw)
        if value:
            values[key] = value
    title_match = re.search(r"(基于[^\n]{8,80}?设计与实现)", text)
    if title_match and "题目" not in values:
        values["题目"] = title_match.group(1)
    english_title = _english_cover_title_from_text(text)
    if english_title:
        values["英文题目"] = english_title
    return values


def _clean_labeled_cover_segment(value: str) -> str:
    value = re.sub(r"^[\s：:|]+", "", value or "")
    date = _cover_date_from_text(value)
    if date:
        value = value.replace(date, "")
    value = re.split(
        r"(?:学\s*院\s*[:：]+|专\s*业\s*班\s*级\s*[:：]+|学\s*号\s*[:：]+|学\s*生\s*姓\s*名\s*[:：]+|指\s*导\s*教\s*师\s*[:：]+|School\s*[:：]+|Major and Class\s*[:：]+|Student ID No\.?\s*[:：]+|Name\s*[:：]+|Supervisor\s*[:：]+)",
        value,
        maxsplit=1,
        flags=re.I,
    )[0]
    value = re.split(
        r"(?:原创性声明|版权使用授权声明|Graduation Thesis|Project\)|毕业设计[（(]论文[）)]|本人郑重声明|本人呈交)",
        value,
        maxsplit=1,
        flags=re.I,
    )[0]
    value = re.sub(r"\s+", " ", value).strip(" ：:，,|")
    value = re.sub(r"^：+", "", value).strip(" ：:，,|")
    return value


def _cover_title_from_text(value: str) -> str | None:
    text = str(value or "")
    match = re.search(r"(基于[^\n]{8,100}?设计与实现)", text)
    if match:
        return match.group(1)
    lines = [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]
    for line in lines:
        if 8 <= len(line) <= 100 and ("系统" in line or "设计" in line):
            return line
    return None


def _english_cover_title_from_text(value: str) -> str | None:
    text = str(value or "")
    normalized = re.sub(r"\s+", " ", text.replace("|", " ")).strip()
    # Limit extraction to the title area: cover metadata labels such as
    # School/Major/Student can contain long English text but are not titles.
    title_area = re.split(
        r"(?:School|Major and Class|Student ID No\.?|Name|Supervisor)\s*[:：]",
        normalized,
        maxsplit=1,
        flags=re.I,
    )[0]
    # Collect ASCII-only title candidates.  Keep the hyphen at the end of the
    # character class so Python does not interpret it as a range.
    english_runs = re.findall(r"[A-Za-z][A-Za-z0-9 ,;:()/+.\\-]{19,}", title_area)
    for run in english_runs:
        candidate = re.sub(r"\s+", " ", run).strip(" ：:，,|")
        candidate = re.sub(r"^Graduation Thesis\s*\(Project\)\s*", "", candidate, flags=re.I).strip()
        candidate = re.split(
            r"(?:School|Major and Class|Student ID No\.?|Name|Supervisor)\s*[:：]?",
            candidate,
            maxsplit=1,
            flags=re.I,
        )[0].strip(" ：:，,|")
        if not (20 <= len(candidate) <= 180):
            continue
        if _contains_cjk(candidate):
            continue
        if re.search(r"\b(System|Design|Implementation|Recognition|Management|Platform|Blockchain|Credit)\b", candidate, re.I):
            return candidate
    lines = [re.sub(r"\s+", " ", line).strip(" ：:，,|") for line in re.split(r"[\r\n|]+", text)]
    for line in lines:
        line = re.sub(r"^Graduation Thesis\s*\(Project\)\s*", "", line, flags=re.I).strip()
        if 20 <= len(line) <= 180 and re.search(r"[A-Za-z]", line) and not _contains_cjk(line):
            if re.search(r"\b(System|Design|Implementation|Recognition|Management|Platform|Blockchain|Credit)\b", line, re.I):
                return line
    return None


def _cover_date_from_text(value: str) -> str | None:
    matches = re.findall(
        r"((?:二〇|二零|\d{4})[^\n]{0,12}(?:月|April|May|June|July|August|September|October|November|December)[^\n]{0,8})",
        value or "",
        flags=re.I,
    )
    return matches[-1] if matches else None


def _split_major_class(value: str) -> tuple[str, str] | None:
    text = str(value or "").strip()
    match = re.match(r"^(\d{4}级)(.+?)(\d+班)$", text)
    if match:
        major = match.group(2).strip()
        klass = f"{match.group(1)}{major}{match.group(3)}"
        return major, klass
    match = re.search(r"(.+?)\s+Class\s*(\d+),\s*Grade\s*(\d{4})", text, re.I)
    if match:
        return match.group(1).strip(), f"{match.group(3)}级{match.group(1).strip()}{match.group(2)}班"
    return None


def _clean_cover_value(value: str) -> str:
    value = re.sub(r"\s+", " ", value or "").strip(" ：:，,|")
    value = value.replace("：：", "：").strip(" ：:，,|")
    return value[:120]


def _fill_template_cover_tables(children: list[ET.Element], values: dict[str, str], style_roles: dict[str, str | None]) -> None:
    title_replaced = False
    english_title_replaced = False
    for child in children:
        if child.tag == _qn("tbl"):
            for row in child.findall("w:tr", NS):
                cells = row.findall("w:tc", NS)
                if len(cells) < 2:
                    continue
                label = _element_text(cells[0]).strip().replace(" ", "")
                key = _cover_key_for_label(label)
                if key and values.get(key):
                    _replace_cell_text(cells[-1], values[key], style_roles.get("body"))
        elif child.tag == _qn("p") and values.get("题目") and not title_replaced:
            text = _element_text(child).strip()
            if _looks_like_template_cover_title(text):
                _replace_paragraph_text(child, values["题目"])
                title_replaced = True
        if child.tag == _qn("p") and values.get("英文题目") and not english_title_replaced:
            text = _element_text(child).strip()
            if _looks_like_template_english_cover_title(text):
                _replace_paragraph_text(child, values["英文题目"])
                english_title_replaced = True


def _looks_like_template_cover_title(text: str) -> bool:
    value = re.sub(r"\s+", "", text or "")
    if not (8 <= len(value) <= 120):
        return False
    if value.startswith(("广东", "本科")):
        return False
    if "毕业设计" in value or "毕业论文" in value or "声明" in value:
        return False
    return "基于" in value and ("设计" in value or "系统" in value)


def _looks_like_template_english_cover_title(text: str) -> bool:
    value = re.sub(r"\s+", " ", text or "").strip()
    if not (20 <= len(value) <= 220):
        return False
    if _contains_cjk(value):
        return False
    if re.search(r"\b(College|School|Graduation Thesis|Project|Declaration|Author|Supervisor|Student)\b", value, re.I):
        return False
    return bool(re.search(r"\b(Design|Implementation|Research|Analysis|System|Platform|Management)\b", value, re.I))


def _cover_key_for_label(label: str) -> str | None:
    for key in ("学院", "专业", "班级", "学号", "学生姓名", "指导教师", "导师职称", "完成日期"):
        if key in label:
            return key
    return None


def _replace_cell_text(cell: ET.Element, value: str, style_id: str | None) -> None:
    paragraphs = cell.findall("w:p", NS)
    if paragraphs:
        p = paragraphs[0]
        for extra in paragraphs[1:]:
            cell.remove(extra)
    else:
        p = ET.SubElement(cell, _qn("p"))
    _replace_paragraph_text(p, value, style_id=style_id)


def _replace_paragraph_text(paragraph: ET.Element, value: str, style_id: str | None = None) -> None:
    p_pr = paragraph.find("w:pPr", NS)
    for child in list(paragraph):
        if child is not p_pr:
            paragraph.remove(child)
    if style_id and p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    if style_id and p_pr is not None and p_pr.find("w:pStyle", NS) is None:
        p_style = ET.Element(_qn("pStyle"))
        p_style.set(_qn("val"), style_id)
        p_pr.insert(0, p_style)
    r = ET.SubElement(paragraph, _qn("r"))
    t = ET.SubElement(r, _qn("t"))
    t.text = value


def _apply_paragraph_style(paragraph: ET.Element, style_id: str | None) -> None:
    if not style_id:
        return
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    p_style = p_pr.find("w:pStyle", NS)
    if p_style is None:
        p_style = ET.Element(_qn("pStyle"))
        p_pr.insert(0, p_style)
    p_style.set(_qn("val"), style_id)


def _normalize_migrated_paragraph_direct_format(paragraph: ET.Element) -> None:
    """Let the target template style control migrated paragraph appearance."""

    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is not None:
        for child in list(p_pr):
            if _local_name(child.tag) in {"spacing", "ind", "jc"}:
                p_pr.remove(child)
    for r_pr in paragraph.findall(".//w:rPr", NS):
        for child in list(r_pr):
            if _local_name(child.tag) in {"rFonts", "sz", "szCs"}:
                r_pr.remove(child)


def _ensure_paragraph_run_effective_format(paragraph: ET.Element, effective_format: dict[str, Any] | None) -> None:
    for run in paragraph.findall(".//w:r", NS):
        _apply_run_effective_format(run, effective_format)


def _element_text(element: ET.Element) -> str:
    return "".join(node.text or "" for node in element.findall(".//w:t", NS))


def _append_heading_node(
    children: list[ET.Element],
    node: dict[str, Any],
    candidates: dict[str, dict[str, Any]],
    style_roles: dict[str, str | None],
    source_fragments: "_SourceFragments",
    profile_formats: dict[str, dict[str, Any]],
) -> None:
    level = max(1, int(node.get("level") or 1))
    role = _role_for_heading_level(level)
    title = _render_heading_title(node.get("title") or "", level, style_roles)
    numbering = _heading_numbering_for_level(level, style_roles)
    children.append(
        _paragraph(
            title,
            style_id=_style_for_heading_level(level, style_roles),
            effective_format=profile_formats.get(role),
            numbering=numbering,
            omit_direct_run_size=level <= 1 and bool(numbering),
        )
    )
    for block in node.get("content_blocks") or []:
        _append_content_block(children, block, candidates, style_roles, source_fragments, profile_formats)
    for child in _heading_children(node):
        _append_heading_node(children, child, candidates, style_roles, source_fragments, profile_formats)


def _heading_children(node: dict[str, Any]) -> list[dict[str, Any]]:
    if node.get("children") is not None:
        return list(node.get("children") or [])
    if int(node.get("level") or 1) == 1:
        return list(node.get("sections") or [])
    return list(node.get("subsections") or [])


def _style_for_heading_level(level: int, style_roles: dict[str, str | None]) -> str | None:
    if level <= 1:
        return style_roles.get("heading_1")
    if level == 2:
        return style_roles.get("heading_2") or style_roles.get("heading_1")
    if level == 3:
        return style_roles.get("heading_3") or style_roles.get("heading_2") or style_roles.get("heading_1")
    return style_roles.get("heading_3") or style_roles.get("heading_2") or style_roles.get("heading_1")


def _role_for_heading_level(level: int) -> str:
    if level <= 1:
        return "heading_1"
    if level == 2:
        return "heading_2"
    return "heading_3"


def _heading_numbering_profile(style_roles: dict[str, str | None]) -> dict[str, Any]:
    return dict(style_roles.get("__heading_numbering__") or {})  # type: ignore[arg-type]


def _heading_numbering_for_level(level: int, style_roles: dict[str, str | None]) -> dict[str, Any] | None:
    profile = _heading_numbering_profile(style_roles)
    numbering = dict(profile.get(_role_for_heading_level(level)) or {})
    if numbering.get("suppress_generated_num_pr"):
        return None
    if not numbering.get("num_id"):
        return None
    return numbering


def _render_heading_title(title: str, level: int, style_roles: dict[str, str | None]) -> str:
    text = str(title or "").strip()
    if level <= 1:
        policy = (_heading_numbering_profile(style_roles).get("heading_1") or {}).get("chapter_text_policy")
        numbering = _heading_numbering_for_level(level, style_roles)
        if policy == "strip_chapter_number" and numbering:
            text = _strip_chapter_number(text)
    else:
        text = _apply_heading_separator_policy(text, level, style_roles)
    return text


def _strip_chapter_number(value: str) -> str:
    text = str(value or "").strip()
    match = re.match(r"^第\s*[一二三四五六七八九十百千万0-9]+\s*[章节]\s*(.+)$", text)
    if match:
        return match.group(1).strip()
    match = re.match(r"^\d+\s+(.+)$", text)
    if match:
        return match.group(1).strip()
    return text


def _heading_text_patterns(style_roles: dict[str, str | None]) -> dict[str, Any]:
    return dict(style_roles.get("__heading_text_patterns__") or {})  # type: ignore[arg-type]


def _apply_heading_separator_policy(title: str, level: int, style_roles: dict[str, str | None]) -> str:
    patterns = _heading_text_patterns(style_roles)
    role = _role_for_heading_level(level)
    policy = (patterns.get(role) or {}).get("number_title_separator")
    if policy not in {"none", "space"}:
        return title
    match = re.match(r"^(\d+(?:\.\d+)+)(\s*)(\S.*)$", title)
    if not match:
        return title
    separator = "" if policy == "none" else " "
    return f"{match.group(1)}{separator}{match.group(3).strip()}"


def _append_content_block(
    children: list[ET.Element],
    block: dict[str, Any],
    candidates: dict[str, dict[str, Any]],
    style_roles: dict[str, str | None],
    source_fragments: "_SourceFragments",
    profile_formats: dict[str, dict[str, Any]],
) -> None:
    role = block.get("role")
    text = _ref_text(block, candidates)
    has_note_comment_reference = _has_unmerged_risky_reference(block)
    has_reference_anchor = _has_preservable_reference_anchor(block) and not _is_toc_like_anchor_block(block)
    has_list_numbering = _has_preservable_list_numbering(block)
    has_caption_sequence_field = _has_preservable_caption_sequence_field(block)
    xml_preserve_reason = has_note_comment_reference or has_reference_anchor or has_list_numbering or has_caption_sequence_field
    if role in {"body_paragraph", "figure_caption", "table_caption", "reference_item"} and xml_preserve_reason:
        format_role = "figure_caption" if role == "figure_caption" else ("table_caption" if role == "table_caption" else "body")
        style_id = style_roles.get(format_role) or style_roles.get("body")
        if has_note_comment_reference:
            object_type = "risky_reference"
        elif has_reference_anchor:
            object_type = "reference_anchor"
        elif has_caption_sequence_field:
            object_type = "caption_field"
        else:
            object_type = "numbered_paragraph"
        migrated = source_fragments.element_for_block(block, expected_tag=_qn("p"), object_type=object_type)
        if migrated is not None:
            if has_note_comment_reference:
                source_fragments.pending_note_comment_reference_count += 1
                source_fragments.skipped_risky_counts["note_or_comment_reference_pending"] = (
                    source_fragments.skipped_risky_counts.get("note_or_comment_reference_pending", 0) + 1
                )
            if has_reference_anchor:
                source_fragments.record_reference_anchor_preserved(block)
            if has_list_numbering:
                source_fragments.record_numbered_paragraph_preserved(block)
            if has_caption_sequence_field:
                source_fragments.record_caption_field_preserved(block)
            _apply_paragraph_style(migrated, style_id)
            _normalize_migrated_paragraph_direct_format(migrated)
            _ensure_paragraph_run_effective_format(migrated, profile_formats.get(format_role) or profile_formats.get("body"))
            children.append(migrated)
        elif text:
            if has_note_comment_reference:
                source_fragments.skipped_risky_counts["note_or_comment_reference_unmerged"] = (
                    source_fragments.skipped_risky_counts.get("note_or_comment_reference_unmerged", 0) + 1
                )
            if has_reference_anchor:
                source_fragments.skipped_risky_counts["reference_anchor_unpreserved"] = (
                    source_fragments.skipped_risky_counts.get("reference_anchor_unpreserved", 0) + 1
                )
            if has_list_numbering:
                source_fragments.skipped_risky_counts["numbered_paragraph_unpreserved"] = (
                    source_fragments.skipped_risky_counts.get("numbered_paragraph_unpreserved", 0) + 1
                )
            if has_caption_sequence_field:
                source_fragments.skipped_risky_counts["caption_sequence_field_unpreserved"] = (
                    source_fragments.skipped_risky_counts.get("caption_sequence_field_unpreserved", 0) + 1
                )
            children.append(_paragraph(text, style_id=style_roles.get("body"), effective_format=profile_formats.get("body")))
    elif role in {"body_paragraph", "figure_caption", "table_caption", "reference_item"} and text:
        format_role = "figure_caption" if role == "figure_caption" else ("table_caption" if role == "table_caption" else "body")
        style_id = style_roles.get(format_role) or style_roles.get("body")
        migrated = source_fragments.element_for_block(block, expected_tag=_qn("p"), object_type="text_paragraph")
        if migrated is not None:
            _apply_paragraph_style(migrated, style_id)
            _normalize_migrated_paragraph_direct_format(migrated)
            _ensure_paragraph_run_effective_format(migrated, profile_formats.get(format_role) or profile_formats.get("body"))
            children.append(migrated)
        else:
            children.append(_paragraph(text, style_id=style_id, effective_format=profile_formats.get(format_role) or profile_formats.get("body")))
    elif role == "table_object":
        migrated = source_fragments.element_for_block(block, expected_tag=_qn("tbl"), object_type="table")
        if migrated is not None:
            _normalize_table_controls(migrated)
            children.append(migrated)
        else:
            children.append(_object_placeholder("表格对象", text or block.get("candidate_id"), style_roles))
            source_fragments.placeholder_counts["table"] = source_fragments.placeholder_counts.get("table", 0) + 1
    elif role == "figure_object":
        migrated = source_fragments.element_for_block(block, expected_tag=_qn("p"), object_type="figure")
        if migrated is not None:
            children.append(migrated)
        else:
            children.append(_object_placeholder("图片对象", block.get("candidate_id"), style_roles))
            source_fragments.placeholder_counts["figure"] = source_fragments.placeholder_counts.get("figure", 0) + 1
    elif role == "equation_object":
        migrated = source_fragments.element_for_block(block, expected_tag=_qn("p"), object_type="equation")
        if migrated is not None:
            children.append(migrated)
        else:
            children.append(_object_placeholder("公式对象", text or block.get("candidate_id"), style_roles))
            source_fragments.placeholder_counts["equation"] = source_fragments.placeholder_counts.get("equation", 0) + 1


def _append_source_or_template_paragraph(
    children: list[ET.Element],
    ref: dict[str, Any],
    candidates: dict[str, dict[str, Any]],
    *,
    style_id: str | None,
    effective_format: dict[str, Any] | None,
    source_fragments: "_SourceFragments",
) -> None:
    cid = ref.get("candidate_id")
    block = candidates.get(cid, ref) if cid else ref
    text = _ref_text(ref, candidates)
    if not text:
        return
    migrated = source_fragments.element_for_block(block, expected_tag=_qn("p"), object_type="text_paragraph")
    if migrated is not None:
        _apply_paragraph_style(migrated, style_id)
        _normalize_migrated_paragraph_direct_format(migrated)
        _ensure_paragraph_run_effective_format(migrated, effective_format)
        children.append(migrated)
        return
    children.append(_paragraph(text, style_id=style_id, effective_format=effective_format))


def _has_unmerged_risky_reference(block: dict[str, Any]) -> bool:
    summary = block.get("object_summary") or {}
    return any(
        int(summary.get(key) or 0) > 0
        for key in ("footnote_ref_count", "endnote_ref_count", "comment_ref_count")
    )


def _has_preservable_reference_anchor(block: dict[str, Any]) -> bool:
    summary = block.get("anchor_summary") or {}
    return any(
        int(summary.get(key) or 0) > 0
        for key in (
            "relationship_hyperlink_count",
            "anchor_hyperlink_count",
            "bookmark_start_count",
            "bookmark_end_count",
            "field_reference_count",
        )
    )


def _has_preservable_list_numbering(block: dict[str, Any]) -> bool:
    role = block.get("role")
    if role in {"toc", "toc_entry", "section_properties"}:
        return False
    if role not in {"body_paragraph", "figure_caption", "table_caption", "reference_item"}:
        return False
    numbering = block.get("numbering_summary") or {}
    return numbering.get("num_id") is not None


def _has_preservable_caption_sequence_field(block: dict[str, Any]) -> bool:
    if block.get("role") not in {"figure_caption", "table_caption"}:
        return False
    summary = block.get("anchor_summary") or {}
    if int(summary.get("field_sequence_count") or 0) > 0:
        return True
    instructions = " ".join(str(value or "") for value in block.get("field_instructions") or [])
    return bool(re.search(r"\bSEQ\b", instructions, re.I))


def _is_toc_like_anchor_block(block: dict[str, Any]) -> bool:
    role = block.get("role")
    summary = block.get("anchor_summary") or {}
    bookmark_names = [str(value or "") for value in summary.get("bookmark_names") or []]
    if bookmark_names and all(value.startswith("_Toc") for value in bookmark_names):
        return True
    if role in {"toc", "toc_entry"}:
        return True
    field_instr = " ".join(str(value or "") for value in block.get("field_instructions") or [])
    if re.search(r"\bTOC\b", field_instr, re.I):
        return True
    if field_instr and _field_instructions_are_toc_links(field_instr):
        return True
    text = str(block.get("text_preview") or "").strip()
    return bool(re.match(r"^(\d+(\.\d+){0,4}|摘\s*要|Abstract|参考文献|致谢|附录)(?:\s+\S.*)?\s+\d+$", text, re.I))


def _field_instructions_are_toc_links(value: str) -> bool:
    instructions = re.findall(r"\b(?:HYPERLINK\s+\\l|PAGEREF)\s+\"?(_Toc[\w-]+)\"?", value or "", re.I)
    if not instructions:
        return False
    field_tokens = re.findall(r"\b(?:HYPERLINK|PAGEREF|REF|NOTEREF)\b", value or "", re.I)
    return len(instructions) == len(field_tokens)


def _object_placeholder(label: str, value: Any, style_roles: dict[str, str | None]) -> ET.Element:
    return _paragraph(
        f"【{label}：{value or ''}】",
        style_id=style_roles.get("body"),
        effective_format=_profile_effective_formats(style_roles).get("body"),
    )


def _normalize_table_controls(table: ET.Element) -> None:
    first_row = table.find("w:tr", NS)
    if first_row is not None:
        _ensure_tr_property(first_row, "tblHeader")
    for row in table.findall("w:tr", NS):
        _ensure_tr_property(row, "cantSplit")


def _ensure_tr_property(row: ET.Element, local_name: str) -> None:
    tr_pr = row.find("w:trPr", NS)
    if tr_pr is None:
        tr_pr = ET.Element(_qn("trPr"))
        insert_at = 0
        for index, child in enumerate(list(row)):
            if _local_name(child.tag) in {"tblPrEx"}:
                insert_at = index + 1
        row.insert(insert_at, tr_pr)
    if tr_pr.find(f"w:{local_name}", NS) is None:
        tr_pr.append(ET.Element(_qn(local_name)))


def _replace_skeleton_body(document_xml: bytes, body_children: list[ET.Element]) -> bytes:
    root = ET.fromstring(document_xml)
    body = root.find("w:body", NS)
    if body is None:
        raise ValueError("Skeleton document.xml does not contain w:body")
    sect_pr = None
    for child in list(body):
        if child.tag == _qn("sectPr"):
            sect_pr = _clone(child)
        body.remove(child)
    for child in body_children:
        body.append(child)
    if sect_pr is not None:
        body.append(sect_pr)
    _ensure_ignorable_namespace_declarations(root)
    return _with_standalone_xml_declaration(ET.tostring(root, encoding="utf-8", xml_declaration=True))


def _candidate_text_map(model: dict[str, Any]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for area in ("front_matter",):
        _collect_refs(model.get(area), mapping)
    _collect_refs(model.get("body"), mapping)
    _collect_refs(model.get("references"), mapping)
    for obj in model.get("objects") or []:
        cid = obj.get("candidate_id")
        if cid:
            merged = dict(mapping.get(cid) or {})
            merged.update(obj)
            if "body_child_index" not in merged and (obj.get("source_refs") or {}).get("body_child_index") is not None:
                merged["body_child_index"] = (obj.get("source_refs") or {}).get("body_child_index")
            mapping[cid] = merged
    return mapping


def _collect_refs(value: Any, mapping: dict[str, dict[str, Any]]) -> None:
    if isinstance(value, dict):
        cid = value.get("candidate_id")
        if cid:
            mapping[cid] = value
        for child in value.values():
            _collect_refs(child, mapping)
    elif isinstance(value, list):
        for item in value:
            _collect_refs(item, mapping)


def _ref_text(ref: dict[str, Any], candidates: dict[str, dict[str, Any]]) -> str:
    cid = ref.get("candidate_id")
    source = candidates.get(cid, ref) if cid else ref
    return str(source.get("text_preview") or "").strip()


def _paragraph(
    text: str,
    *,
    style_id: str | None,
    effective_format: dict[str, Any] | None = None,
    numbering: dict[str, Any] | None = None,
    omit_direct_run_size: bool = False,
) -> ET.Element:
    p = ET.Element(_qn("p"))
    if style_id:
        p_pr = ET.SubElement(p, _qn("pPr"))
        p_style = ET.SubElement(p_pr, _qn("pStyle"))
        p_style.set(_qn("val"), style_id)
    if numbering:
        _apply_paragraph_numbering(p, numbering)
    _apply_paragraph_effective_format(p, effective_format)
    r = ET.SubElement(p, _qn("r"))
    _apply_run_effective_format(r, effective_format, omit_size=omit_direct_run_size)
    t = ET.SubElement(r, _qn("t"))
    if text.startswith(" ") or text.endswith(" "):
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text
    return p


def _apply_paragraph_numbering(paragraph: ET.Element, numbering: dict[str, Any]) -> None:
    num_id = numbering.get("num_id")
    if num_id is None:
        return
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    if p_pr.find("w:numPr", NS) is not None:
        return
    num_pr = ET.Element(_qn("numPr"))
    ilvl_value = numbering.get("ilvl")
    if ilvl_value is not None:
        ilvl = ET.SubElement(num_pr, _qn("ilvl"))
        ilvl.set(_qn("val"), str(ilvl_value))
    num = ET.SubElement(num_pr, _qn("numId"))
    num.set(_qn("val"), str(num_id))
    _insert_ppr_child_ordered(p_pr, num_pr)


def _apply_paragraph_effective_format(paragraph: ET.Element, effective_format: dict[str, Any] | None) -> None:
    paragraph_format = (effective_format or {}).get("paragraph") or {}
    if not paragraph_format:
        return
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    alignment = paragraph_format.get("alignment")
    if alignment and p_pr.find("w:jc", NS) is None:
        jc = ET.Element(_qn("jc"))
        jc.set(_qn("val"), str(alignment))
        _insert_ppr_child_ordered(p_pr, jc)
    spacing_values = {
        key: value
        for key, value in (paragraph_format.get("spacing") or {}).items()
        if value is not None
    }
    if spacing_values and p_pr.find("w:spacing", NS) is None:
        spacing = ET.Element(_qn("spacing"))
        for key, value in spacing_values.items():
            attr = "lineRule" if key == "line_rule" else key
            spacing.set(_qn(attr), str(value))
        _insert_ppr_child_ordered(p_pr, spacing)
    indent_values = {
        key: value
        for key, value in (paragraph_format.get("indent") or {}).items()
        if value is not None
    }
    if indent_values and p_pr.find("w:ind", NS) is None:
        ind = ET.Element(_qn("ind"))
        for key, value in indent_values.items():
            attr = "firstLine" if key == "first_line" else key
            ind.set(_qn(attr), str(value))
        _insert_ppr_child_ordered(p_pr, ind)


def _insert_ppr_child_ordered(p_pr: ET.Element, child: ET.Element) -> None:
    order = {
        "pStyle": 10,
        "keepNext": 20,
        "keepLines": 21,
        "pageBreakBefore": 22,
        "widowControl": 23,
        "numPr": 30,
        "tabs": 40,
        "spacing": 50,
        "ind": 60,
        "jc": 70,
        "textDirection": 80,
        "textAlignment": 90,
        "outlineLvl": 91,
        "rPr": 120,
        "sectPr": 200,
    }
    child_rank = order.get(_local_name(child.tag), 100)
    for index, existing in enumerate(list(p_pr)):
        if order.get(_local_name(existing.tag), 100) > child_rank:
            p_pr.insert(index, child)
            return
    p_pr.append(child)


def _apply_run_effective_format(run: ET.Element, effective_format: dict[str, Any] | None, *, omit_size: bool = False) -> None:
    run_format = (effective_format or {}).get("run") or {}
    if not run_format:
        return
    r_pr = run.find("w:rPr", NS)
    if r_pr is None:
        r_pr = ET.Element(_qn("rPr"))
        run.insert(0, r_pr)
    font_attrs = {
        "ascii": run_format.get("font_ascii"),
        "eastAsia": run_format.get("font_east_asia"),
        "hint": run_format.get("font_hint"),
    }
    if any(value for value in font_attrs.values()) and r_pr.find("w:rFonts", NS) is None:
        fonts = ET.SubElement(r_pr, _qn("rFonts"))
        for key, value in font_attrs.items():
            if value:
                fonts.set(_qn(key), str(value))
    size = run_format.get("size_half_points")
    if size is not None and not omit_size and r_pr.find("w:sz", NS) is None:
        sz = ET.SubElement(r_pr, _qn("sz"))
        sz.set(_qn("val"), str(size))
    if size is not None and not omit_size and r_pr.find("w:szCs", NS) is None:
        sz_cs = ET.SubElement(r_pr, _qn("szCs"))
        sz_cs.set(_qn("val"), str(size))
    if run_format.get("bold") is True and r_pr.find("w:b", NS) is None:
        ET.SubElement(r_pr, _qn("b"))
    if run_format.get("italic") is True and r_pr.find("w:i", NS) is None:
        ET.SubElement(r_pr, _qn("i"))
    underline = run_format.get("underline")
    if underline and r_pr.find("w:u", NS) is None:
        u = ET.SubElement(r_pr, _qn("u"))
        u.set(_qn("val"), str(underline))
    color = run_format.get("color")
    if color and r_pr.find("w:color", NS) is None:
        c = ET.SubElement(r_pr, _qn("color"))
        c.set(_qn("val"), str(color))


def _toc_field_elements(style_id: str | None, effective_format: dict[str, Any] | None = None) -> list[ET.Element]:
    heading = _paragraph("目 录", style_id=style_id, effective_format=effective_format)
    paragraph = ET.Element(_qn("p"))
    if style_id:
        p_pr = ET.SubElement(paragraph, _qn("pPr"))
        p_style = ET.SubElement(p_pr, _qn("pStyle"))
        p_style.set(_qn("val"), style_id)
    _apply_paragraph_effective_format(paragraph, effective_format)
    begin_run = ET.SubElement(paragraph, _qn("r"))
    _apply_run_effective_format(begin_run, effective_format)
    begin = ET.SubElement(begin_run, _qn("fldChar"))
    begin.set(_qn("fldCharType"), "begin")
    instr_run = ET.SubElement(paragraph, _qn("r"))
    _apply_run_effective_format(instr_run, effective_format)
    instr = ET.SubElement(instr_run, _qn("instrText"))
    instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    instr.text = ' TOC \\o "1-3" \\h \\z \\u '
    separate_run = ET.SubElement(paragraph, _qn("r"))
    _apply_run_effective_format(separate_run, effective_format)
    separate = ET.SubElement(separate_run, _qn("fldChar"))
    separate.set(_qn("fldCharType"), "separate")
    placeholder_run = ET.SubElement(paragraph, _qn("r"))
    _apply_run_effective_format(placeholder_run, effective_format)
    placeholder = ET.SubElement(placeholder_run, _qn("t"))
    placeholder.text = "目录将在打开文档或导出 PDF 时自动更新"
    end_run = ET.SubElement(paragraph, _qn("r"))
    _apply_run_effective_format(end_run, effective_format)
    end = ET.SubElement(end_run, _qn("fldChar"))
    end.set(_qn("fldCharType"), "end")
    return [heading, paragraph]


def _coerce_plan(value: RenderPlan | dict[str, Any] | str | Path) -> RenderPlan:
    if isinstance(value, RenderPlan):
        return value
    if isinstance(value, dict):
        return RenderPlan.from_dict(value)
    return RenderPlan.read_json(value)


def _read_json(value: dict[str, Any] | str | Path) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return json.loads(Path(value).read_text(encoding="utf-8"))


def _clone(element: ET.Element) -> ET.Element:
    return ET.fromstring(ET.tostring(element, encoding="utf-8"))


def _qn(local: str) -> str:
    return f"{{{W_NS}}}{local}"


def _with_standalone_xml_declaration(xml: bytes) -> bytes:
    text = xml.decode("utf-8")
    if text.startswith("<?xml"):
        declaration, separator, remainder = text.partition("?>")
        if separator and "standalone" not in declaration:
            text = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + remainder
    return text.encode("utf-8")


def _serialize_content_types_xml(root: ET.Element) -> bytes:
    """Serialize OPC content types with the package namespace as default.

    LibreOffice is stricter than Word for this package part: it can fail to
    load otherwise valid DOCX packages when ``[Content_Types].xml`` is
    re-serialized with an arbitrary ``ns0:`` prefix.  Keep the OPC namespace as
    the default namespace to preserve the template package shape.
    """

    return _serialize_default_namespace_tree(root, CONTENT_TYPES_NS)


def _serialize_relationships_xml(root: ET.Element) -> bytes:
    """Serialize OPC relationships with their package namespace as default."""

    return _serialize_default_namespace_tree(root, REL_NS)


def _serialize_default_namespace_tree(root: ET.Element, namespace: str) -> bytes:
    """Serialize a same-namespace XML tree without an arbitrary ns0 prefix."""

    def render(element: ET.Element) -> str:
        local = _local_name(element.tag)
        attrs = "".join(
            f' {_xml_escape_attr(_local_name(key))}="{_xml_escape_attr(value)}"'
            for key, value in element.attrib.items()
        )
        if element is root:
            attrs = f' xmlns="{_xml_escape_attr(namespace)}"' + attrs
        text = _xml_escape_text(element.text or "")
        children = "".join(render(child) for child in list(element))
        tail = _xml_escape_text(element.tail or "")
        if children or text:
            return f"<{local}{attrs}>{text}{children}</{local}>{tail}"
        return f"<{local}{attrs} />{tail}"

    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n' + render(root)).encode("utf-8")


def _xml_escape_text(value: Any) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _xml_escape_attr(value: Any) -> str:
    return (
        _xml_escape_text(value)
        .replace('"', "&quot;")
        .replace("\r", "&#13;")
        .replace("\n", "&#10;")
        .replace("\t", "&#9;")
    )


class _SourceFragments:
    def __init__(
        self,
        *,
        body_children: list[ET.Element],
        rel_targets: dict[str, str],
        rel_elements: dict[str, ET.Element],
        package_parts: dict[str, bytes],
        content_type_defaults: dict[str, str],
        content_type_overrides: dict[str, str],
    ) -> None:
        self.body_children = body_children
        self.rel_targets = rel_targets
        self.rel_elements = rel_elements
        self.package_parts = package_parts
        self.content_type_defaults = content_type_defaults
        self.content_type_overrides = content_type_overrides
        self.used_relationship_ids: set[str] = set()
        self.rel_id_remap: dict[str, str] = {}
        self.package_part_remap: dict[str, str] = {}
        self.used_package_part_targets: set[str] = set()
        self.package_part_relationship_remap: dict[str, dict[str, str]] = {}
        self.migration_counts: dict[str, int] = {}
        self.placeholder_counts: dict[str, int] = {}
        self.skipped_risky_counts: dict[str, int] = {}
        self.pending_note_comment_reference_count = 0
        self.note_comment_merge_counts: dict[str, int] = {}
        self.note_comment_part_xml: dict[str, bytes] = {}
        self.note_comment_relationships: dict[str, ET.Element] = {}
        self.reference_anchor_policy_counts: dict[str, int] = {}
        self.list_numbering_policy_counts: dict[str, Any] = {}
        self.caption_field_policy_counts: dict[str, int] = {}
        self.numbering_part_xml: bytes | None = None
        self.numbering_relationships: dict[str, ET.Element] = {}
        # Elements cloned from the source document and inserted into the
        # template skeleton.  Relationship-ID remapping must be scoped to this
        # list only; preserved template cover/front-matter blocks may legally
        # use the same rId values as source objects, and remapping them would
        # create dangling template references.
        self.migrated_elements: list[ET.Element] = []
        self.numbered_elements: list[ET.Element] = []

    @classmethod
    def from_docx(cls, docx_path: str | Path | None) -> "_SourceFragments":
        path = Path(docx_path) if docx_path else None
        if path is None or not path.is_file():
            return cls(
                body_children=[],
                rel_targets={},
                rel_elements={},
                package_parts={},
                content_type_defaults={},
                content_type_overrides={},
            )
        with zipfile.ZipFile(path, "r") as zf:
            root = ET.fromstring(zf.read("word/document.xml"))
            body = root.find("w:body", NS)
            body_children = [_clone(child) for child in list(body)] if body is not None else []
            rel_targets, rel_elements = _read_document_relationships(zf)
            package_parts = _read_supported_object_parts(zf, rel_targets)
            for spec in NOTE_COMMENT_PARTS.values():
                part_name = str(spec["part_name"])
                if part_name in zf.namelist():
                    package_parts[part_name] = zf.read(part_name)
            if NUMBERING_PART_NAME in zf.namelist():
                package_parts[NUMBERING_PART_NAME] = zf.read(NUMBERING_PART_NAME)
            defaults, overrides = _read_content_types(zf)
        return cls(
            body_children=body_children,
            rel_targets=rel_targets,
            rel_elements=rel_elements,
            package_parts=package_parts,
            content_type_defaults=defaults,
            content_type_overrides=overrides,
        )

    def element_for_block(self, block: dict[str, Any], *, expected_tag: str, object_type: str) -> ET.Element | None:
        index = block.get("body_child_index")
        try:
            index = int(index)
        except (TypeError, ValueError):
            return None
        if index < 0 or index >= len(self.body_children):
            return None
        element = _clone(self.body_children[index])
        if element.tag != expected_tag:
            return None
        if object_type == "figure" and not _has_drawing(element):
            return None
        if object_type == "equation" and not _has_math(element):
            return None
        if object_type == "risky_reference" and not _has_note_comment_reference(element):
            return None
        if object_type == "reference_anchor" and not _has_reference_anchor(element):
            return None
        if object_type == "numbered_paragraph" and not _has_paragraph_numbering(element):
            return None
        if object_type == "caption_field" and not _has_caption_sequence_field(element):
            return None
        if object_type == "text_paragraph":
            _strip_nonsemantic_bookmarks(element)
        self.used_relationship_ids.update(_relationship_ids_in_element(element))
        self.migrated_elements.append(element)
        if _has_paragraph_numbering(element):
            self.numbered_elements.append(element)
        self.migration_counts[object_type] = self.migration_counts.get(object_type, 0) + 1
        return element

    def record_reference_anchor_preserved(self, block: dict[str, Any]) -> None:
        summary = block.get("anchor_summary") or {}
        mapping = {
            "relationship_hyperlink_count": "external_hyperlinks",
            "anchor_hyperlink_count": "internal_hyperlinks",
            "bookmark_start_count": "bookmark_starts",
            "bookmark_end_count": "bookmark_ends",
            "field_reference_count": "field_references",
        }
        preserved = 0
        for source_key, target_key in mapping.items():
            count = int(summary.get(source_key) or 0)
            if count <= 0:
                continue
            self.reference_anchor_policy_counts[target_key] = self.reference_anchor_policy_counts.get(target_key, 0) + count
            preserved += count
        if preserved:
            self.reference_anchor_policy_counts["paragraphs_preserved"] = (
                self.reference_anchor_policy_counts.get("paragraphs_preserved", 0) + 1
            )

    def record_numbered_paragraph_preserved(self, block: dict[str, Any]) -> None:
        numbering = block.get("numbering_summary") or {}
        num_id = numbering.get("num_id")
        ilvl = numbering.get("ilvl")
        self.list_numbering_policy_counts["paragraphs_preserved"] = (
            self.list_numbering_policy_counts.get("paragraphs_preserved", 0) + 1
        )
        if num_id is not None:
            key = "source_num_ids"
            values = set(str(item) for item in self.list_numbering_policy_counts.get(key, [])) if isinstance(self.list_numbering_policy_counts.get(key), list) else set()
            values.add(str(num_id))
            self.list_numbering_policy_counts[key] = sorted(values)
        if ilvl is not None:
            key = "source_levels"
            values = set(str(item) for item in self.list_numbering_policy_counts.get(key, [])) if isinstance(self.list_numbering_policy_counts.get(key), list) else set()
            values.add(str(ilvl))
            self.list_numbering_policy_counts[key] = sorted(values)

    def record_caption_field_preserved(self, block: dict[str, Any]) -> None:
        summary = block.get("anchor_summary") or {}
        seq_count = int(summary.get("field_sequence_count") or 0)
        if seq_count <= 0:
            instructions = " ".join(str(value or "") for value in block.get("field_instructions") or [])
            seq_count = len(re.findall(r"\bSEQ\b", instructions, re.I))
        self.caption_field_policy_counts["paragraphs_preserved"] = (
            self.caption_field_policy_counts.get("paragraphs_preserved", 0) + 1
        )
        self.caption_field_policy_counts["sequence_fields"] = (
            self.caption_field_policy_counts.get("sequence_fields", 0) + max(seq_count, 1)
        )
        role = str(block.get("role") or "")
        if role == "figure_caption":
            self.caption_field_policy_counts["figure_caption_fields"] = (
                self.caption_field_policy_counts.get("figure_caption_fields", 0) + max(seq_count, 1)
            )
        elif role == "table_caption":
            self.caption_field_policy_counts["table_caption_fields"] = (
                self.caption_field_policy_counts.get("table_caption_fields", 0) + max(seq_count, 1)
            )

    def prepare_note_comment_merges(
        self,
        *,
        skeleton_docx: str | Path,
        body_children: list[ET.Element],
        skeleton_rels_xml: bytes | None,
        skeleton_content_types_xml: bytes | None,
    ) -> None:
        if self.pending_note_comment_reference_count <= 0:
            return
        skeleton_path = Path(skeleton_docx)
        with zipfile.ZipFile(skeleton_path, "r") as skeleton_zip:
            skeleton_names = set(skeleton_zip.namelist())
            skeleton_rels = _read_relationships_xml(skeleton_rels_xml)
            for key, spec in NOTE_COMMENT_PARTS.items():
                self._prepare_single_note_comment_merge(
                    key=key,
                    spec=spec,
                    skeleton_zip=skeleton_zip,
                    skeleton_names=skeleton_names,
                    skeleton_rels=skeleton_rels,
                    skeleton_content_types_xml=skeleton_content_types_xml,
                    body_children=body_children,
                )
            unresolved = _unmerged_note_comment_reference_count(body_children, self.note_comment_part_xml)
            if unresolved:
                self.skipped_risky_counts["note_or_comment_reference_pending"] = unresolved
            else:
                self.skipped_risky_counts.pop("note_or_comment_reference_pending", None)

    def _prepare_single_note_comment_merge(
        self,
        *,
        key: str,
        spec: dict[str, str],
        skeleton_zip: zipfile.ZipFile,
        skeleton_names: set[str],
        skeleton_rels: dict[str, ET.Element],
        skeleton_content_types_xml: bytes | None,
        body_children: list[ET.Element],
    ) -> None:
        part_name = spec["part_name"]
        source_xml = self.package_parts.get(part_name)
        if source_xml is None:
            return
        source_root = ET.fromstring(source_xml)
        source_items = _note_comment_items(source_root, spec["item_local"])
        if not source_items:
            return
        skeleton_xml = skeleton_zip.read(part_name) if part_name in skeleton_names else None
        merged_root = ET.fromstring(skeleton_xml) if skeleton_xml is not None else ET.Element(f"{{{W_NS}}}{spec['root_local']}")
        existing_ids = _note_comment_ids(merged_root, spec["item_local"])
        id_remap: dict[str, str] = {}
        merged_count = 0
        for item in source_items:
            old_id = item.attrib.get(f"{{{W_NS}}}id")
            if old_id is None:
                continue
            new_id = old_id if old_id not in existing_ids else str(_next_numeric_id(existing_ids))
            existing_ids.add(new_id)
            id_remap[old_id] = new_id
            copied = _clone(item)
            copied.set(f"{{{W_NS}}}id", new_id)
            merged_root.append(copied)
            merged_count += 1
        if not merged_count:
            return
        _remap_note_comment_reference_ids(body_children, spec["reference_local"], id_remap)
        self.note_comment_part_xml[part_name] = _serialize_wordprocessing_xml(merged_root)
        self.note_comment_merge_counts[spec["merged_count_key"]] = merged_count
        rel_id = _relationship_id_by_type(skeleton_rels, spec["rel_type"])
        if rel_id is None:
            rel_id = _next_relationship_id(set(skeleton_rels) | set(self.used_relationship_ids) | set(self.note_comment_relationships))
            rel = ET.Element(f"{{{REL_NS}}}Relationship")
            rel.set("Id", rel_id)
            rel.set("Type", spec["rel_type"])
            rel.set("Target", posixpath.basename(part_name))
            self.note_comment_relationships[rel_id] = rel
        if skeleton_content_types_xml is not None and not _content_type_has_override(skeleton_content_types_xml, part_name):
            self.content_type_overrides[part_name] = spec["content_type"]

    def prepare_numbering_merge(
        self,
        *,
        skeleton_docx: str | Path,
        body_children: list[ET.Element],
        skeleton_rels_xml: bytes | None,
        skeleton_content_types_xml: bytes | None,
    ) -> None:
        used_num_ids = _used_num_ids_in_elements(self.numbered_elements)
        if not used_num_ids:
            return
        source_xml = self.package_parts.get(NUMBERING_PART_NAME)
        if source_xml is None:
            self.skipped_risky_counts["numbering_part_missing"] = len(used_num_ids)
            return
        skeleton_path = Path(skeleton_docx)
        with zipfile.ZipFile(skeleton_path, "r") as skeleton_zip:
            skeleton_names = set(skeleton_zip.namelist())
            skeleton_xml = skeleton_zip.read(NUMBERING_PART_NAME) if NUMBERING_PART_NAME in skeleton_names else None
            skeleton_rels = _read_relationships_xml(skeleton_rels_xml)
        source_root = ET.fromstring(source_xml)
        skeleton_root = (
            ET.fromstring(skeleton_xml)
            if skeleton_xml is not None
            else ET.Element(f"{{{W_NS}}}numbering")
        )
        num_remap, abstract_remap, copied_num_count, copied_abstract_count = _merge_numbering_definitions(
            skeleton_root=skeleton_root,
            source_root=source_root,
            used_num_ids=used_num_ids,
        )
        if not copied_num_count:
            self.skipped_risky_counts["numbering_definitions_unmerged"] = len(used_num_ids)
            return
        _remap_paragraph_num_ids(self.numbered_elements, num_remap)
        self.numbering_part_xml = _serialize_wordprocessing_xml(skeleton_root)
        self.list_numbering_policy_counts["numbering_part_merged"] = 1
        self.list_numbering_policy_counts["num_definitions_merged"] = copied_num_count
        self.list_numbering_policy_counts["abstract_num_definitions_merged"] = copied_abstract_count
        self.list_numbering_policy_counts["num_id_remap"] = num_remap
        self.list_numbering_policy_counts["abstract_num_id_remap"] = abstract_remap
        rel_id = _relationship_id_by_type(skeleton_rels, NUMBERING_REL_TYPE)
        if rel_id is None:
            rel_id = _next_relationship_id(
                set(skeleton_rels)
                | set(self.used_relationship_ids)
                | set(self.note_comment_relationships)
                | set(self.numbering_relationships)
            )
            rel = ET.Element(f"{{{REL_NS}}}Relationship")
            rel.set("Id", rel_id)
            rel.set("Type", NUMBERING_REL_TYPE)
            rel.set("Target", "numbering.xml")
            self.numbering_relationships[rel_id] = rel
        if (
            skeleton_content_types_xml is not None
            and not _content_type_has_override(skeleton_content_types_xml, NUMBERING_PART_NAME)
            and NUMBERING_PART_NAME not in self.content_type_overrides
        ):
            self.content_type_overrides[NUMBERING_PART_NAME] = NUMBERING_CONTENT_TYPE

    def used_package_parts(self) -> set[str]:
        return set(self._used_package_part_name_map().keys())

    def used_package_part_bytes(self) -> dict[str, bytes]:
        return {
            final_name: self.package_parts[original_name]
            for final_name, original_name in self._used_package_part_name_map().items()
            if original_name in self.package_parts
            and not _is_sidecar_relationship_part(original_name)
        }

    def used_sidecar_relationship_bytes(self) -> dict[str, bytes]:
        output: dict[str, bytes] = {}
        for final_name, original_name in self._used_package_part_name_map().items():
            if original_name not in self.package_parts or not _is_sidecar_relationship_part(original_name):
                continue
            remap = self.package_part_relationship_remap.get(original_name, {})
            if remap:
                output[final_name] = _remap_relationship_targets_in_rels_xml(
                    self.package_parts[original_name],
                    remap,
                    rels_name=original_name,
                    final_rels_name=final_name,
                )
            else:
                output[final_name] = self.package_parts[original_name]
        return output

    def merged_note_comment_part_bytes(self) -> dict[str, bytes]:
        return dict(self.note_comment_part_xml)

    def merged_numbering_part_bytes(self) -> dict[str, bytes]:
        return {NUMBERING_PART_NAME: self.numbering_part_xml} if self.numbering_part_xml is not None else {}

    def _used_package_part_name_map(self) -> dict[str, str]:
        pairs: dict[str, str] = {}
        used_targets = set(self.used_package_part_targets)
        for rel_id, target in self.rel_targets.items():
            if rel_id in self.used_relationship_ids and target in self.package_parts:
                used_targets.add(target)
        for target in sorted(used_targets):
            if target in self.package_parts:
                pairs[self.package_part_remap.get(target, target)] = target
        return pairs

    def merged_document_rels_xml(self, skeleton_rels_xml: bytes | None) -> bytes | None:
        if skeleton_rels_xml is None and not self.rel_elements and not self.note_comment_relationships and not self.numbering_relationships:
            return None
        root = ET.Element(f"{{{REL_NS}}}Relationships")
        existing_ids: set[str] = set()
        if skeleton_rels_xml is not None:
            original = ET.fromstring(skeleton_rels_xml)
            for rel in original.findall(f"{{{REL_NS}}}Relationship"):
                copied = _clone(rel)
                rel_id = copied.attrib.get("Id")
                if rel_id:
                    existing_ids.add(rel_id)
                root.append(copied)
        for rel_id in sorted(self.used_relationship_ids):
            rel = self.rel_elements.get(rel_id)
            target = self.rel_targets.get(rel_id)
            if rel is None:
                continue
            if rel.attrib.get("TargetMode") != "External" and target not in self.package_parts:
                continue
            copied = _clone(rel)
            final_rel_id = self.rel_id_remap.get(rel_id, rel_id)
            copied.set("Id", final_rel_id)
            final_target = self.package_part_remap.get(target, target)
            if copied.attrib.get("TargetMode") != "External" and final_target != target:
                copied.set("Target", _relative_target_for_relationship("word/_rels/document.xml.rels", final_target))
            if final_rel_id in existing_ids:
                continue
            root.append(copied)
            existing_ids.add(final_rel_id)
        for rel_id, rel in sorted(self.note_comment_relationships.items()):
            if rel_id in existing_ids:
                continue
            root.append(_clone(rel))
            existing_ids.add(rel_id)
        for rel_id, rel in sorted(self.numbering_relationships.items()):
            if rel_id in existing_ids:
                continue
            root.append(_clone(rel))
            existing_ids.add(rel_id)
        return _serialize_relationships_xml(root)

    def merged_content_types_xml(self, skeleton_content_types_xml: bytes) -> bytes:
        root = ET.fromstring(skeleton_content_types_xml)
        defaults = {
            (item.attrib.get("Extension") or "").lower(): item
            for item in root.findall(f"{{{CONTENT_TYPES_NS}}}Default")
            if item.attrib.get("Extension")
        }
        overrides = {
            (item.attrib.get("PartName") or "").lstrip("/"): item
            for item in root.findall(f"{{{CONTENT_TYPES_NS}}}Override")
            if item.attrib.get("PartName")
        }
        for part_name, original_part_name in self._used_package_part_name_map().items():
            suffix = Path(part_name).suffix.lstrip(".").lower()
            if suffix and suffix not in defaults:
                item = ET.SubElement(root, f"{{{CONTENT_TYPES_NS}}}Default")
                item.set("Extension", suffix)
                item.set("ContentType", self.content_type_defaults.get(suffix) or _default_content_type_for_extension(suffix))
                defaults[suffix] = item
            content_type = self.content_type_overrides.get(original_part_name)
            if content_type and part_name not in overrides:
                item = ET.SubElement(root, f"{{{CONTENT_TYPES_NS}}}Override")
                item.set("PartName", "/" + part_name.lstrip("/"))
                item.set("ContentType", content_type)
                overrides[part_name] = item
        for part_name, content_type in self.content_type_overrides.items():
            if part_name not in self.note_comment_part_xml and part_name != NUMBERING_PART_NAME:
                continue
            if part_name == NUMBERING_PART_NAME and self.numbering_part_xml is None:
                continue
            if part_name in overrides:
                continue
            item = ET.SubElement(root, f"{{{CONTENT_TYPES_NS}}}Override")
            item.set("PartName", "/" + part_name.lstrip("/"))
            item.set("ContentType", content_type)
            overrides[part_name] = item
        return _serialize_content_types_xml(root)


def _prepare_source_relationships(
    fragments: _SourceFragments,
    body_children: list[ET.Element],
    skeleton_rels_xml: bytes | None,
    skeleton_names: set[str],
) -> None:
    skeleton_ids = _relationship_ids_from_rels_xml(skeleton_rels_xml)
    source_used_ids = set(fragments.used_relationship_ids)
    existing = skeleton_ids | _relationship_ids_in_elements(body_children)
    remap: dict[str, str] = {}
    for rel_id in sorted(source_used_ids & skeleton_ids):
        new_id = _next_relationship_id(existing)
        remap[rel_id] = new_id
        existing.add(new_id)
    if remap:
        _remap_relationship_ids_in_elements(fragments.migrated_elements, remap)
        fragments.rel_id_remap.update(remap)
    _prepare_source_package_part_remaps(fragments, skeleton_names)


def _prepare_source_package_part_remaps(fragments: _SourceFragments, skeleton_names: set[str]) -> None:
    existing_names = set(skeleton_names) | set(fragments.package_parts)
    used_targets = {
        target
        for rel_id, target in fragments.rel_targets.items()
        if rel_id in fragments.used_relationship_ids and target in fragments.package_parts
    }
    used_targets.update(_nested_supported_parts_for_targets(fragments, used_targets))
    fragments.used_package_part_targets = set(used_targets)
    for target in sorted(used_targets, key=lambda name: (1 if _is_sidecar_relationship_part(name) else 0, name)):
        if target not in skeleton_names:
            continue
        remapped = _next_package_part_name(target, existing_names)
        if _is_sidecar_relationship_part(target):
            owner = _owner_part_for_rels_name(target)
            owner_final = fragments.package_part_remap.get(owner or "")
            if owner_final:
                owner_sidecar = _sidecar_rels_name(owner_final)
                if owner_sidecar not in existing_names:
                    remapped = owner_sidecar
        fragments.package_part_remap[target] = remapped
        existing_names.add(remapped)
    _prepare_sidecar_relationship_remaps(fragments, used_targets)


def _nested_supported_parts_for_targets(fragments: "_SourceFragments", initial_targets: set[str]) -> set[str]:
    found: set[str] = set()
    pending = list(initial_targets)
    while pending:
        part = pending.pop()
        sidecar = _sidecar_rels_name(part)
        if sidecar not in fragments.package_parts:
            continue
        found.add(sidecar)
        try:
            root = ET.fromstring(fragments.package_parts[sidecar])
        except ET.ParseError:
            continue
        for rel in root.findall(f"{{{REL_NS}}}Relationship"):
            if rel.attrib.get("TargetMode") == "External":
                continue
            target = rel.attrib.get("Target")
            if not target:
                continue
            nested = _normalize_relationship_target(sidecar, target)
            if nested in fragments.package_parts and nested not in found:
                found.add(nested)
                pending.append(nested)
    return found


def _prepare_sidecar_relationship_remaps(fragments: "_SourceFragments", used_targets: set[str]) -> None:
    for sidecar in sorted(part for part in fragments.package_parts if _is_sidecar_relationship_part(part)):
        try:
            root = ET.fromstring(fragments.package_parts[sidecar])
        except ET.ParseError:
            continue
        target_remap: dict[str, str] = {}
        final_sidecar = fragments.package_part_remap.get(sidecar, sidecar)
        for rel in root.findall(f"{{{REL_NS}}}Relationship"):
            if rel.attrib.get("TargetMode") == "External":
                continue
            target = rel.attrib.get("Target")
            if not target:
                continue
            source_target = _normalize_relationship_target(sidecar, target)
            if source_target not in fragments.package_parts and source_target not in used_targets:
                continue
            final_target = fragments.package_part_remap.get(source_target, source_target)
            if final_target != source_target or final_sidecar != sidecar:
                target_remap[source_target] = final_target
        if target_remap:
            fragments.package_part_relationship_remap[sidecar] = target_remap


def _has_paragraph_numbering(element: ET.Element) -> bool:
    return element.find("w:pPr/w:numPr/w:numId", NS) is not None


def _strip_nonsemantic_bookmarks(element: ET.Element) -> None:
    _remove_descendants_by_local_name(element, {"bookmarkStart", "bookmarkEnd"})


def _remove_descendants_by_local_name(element: ET.Element, local_names: set[str]) -> None:
    for child in list(element):
        if _local_name(child.tag) in local_names:
            element.remove(child)
        else:
            _remove_descendants_by_local_name(child, local_names)


def _used_num_ids_in_elements(elements: list[ET.Element]) -> set[str]:
    ids: set[str] = set()
    for element in elements:
        for num_id in element.findall(".//w:pPr/w:numPr/w:numId", NS):
            value = num_id.attrib.get(f"{{{W_NS}}}val")
            if value is not None:
                ids.add(value)
    return ids


def _remap_paragraph_num_ids(elements: list[ET.Element], remap: dict[str, str]) -> None:
    if not remap:
        return
    for element in elements:
        for num_id in element.findall(".//w:pPr/w:numPr/w:numId", NS):
            value = num_id.attrib.get(f"{{{W_NS}}}val")
            if value in remap:
                num_id.set(f"{{{W_NS}}}val", remap[value])


def _merge_numbering_definitions(
    *,
    skeleton_root: ET.Element,
    source_root: ET.Element,
    used_num_ids: set[str],
) -> tuple[dict[str, str], dict[str, str], int, int]:
    source_nums = _numbering_nums(source_root)
    source_abstracts = _numbering_abstracts(source_root)
    existing_num_ids = set(_numbering_nums(skeleton_root))
    existing_abstract_ids = set(_numbering_abstracts(skeleton_root))
    num_remap: dict[str, str] = {}
    abstract_remap: dict[str, str] = {}
    copied_num_count = 0
    copied_abstract_count = 0
    ordered_used = sorted(used_num_ids, key=_numeric_sort_key)
    for old_num_id in ordered_used:
        source_num = source_nums.get(old_num_id)
        if source_num is None:
            continue
        old_abs_id = _numbering_num_abstract_id(source_num)
        if old_abs_id is None or old_abs_id not in source_abstracts:
            continue
        if old_abs_id not in abstract_remap:
            new_abs_id = old_abs_id if old_abs_id not in existing_abstract_ids else str(_next_numeric_id(existing_abstract_ids))
            existing_abstract_ids.add(new_abs_id)
            abstract_remap[old_abs_id] = new_abs_id
            copied_abs = _clone(source_abstracts[old_abs_id])
            copied_abs.set(f"{{{W_NS}}}abstractNumId", new_abs_id)
            _append_numbering_child_ordered(skeleton_root, copied_abs)
            copied_abstract_count += 1
        new_num_id = old_num_id if old_num_id not in existing_num_ids else str(_next_numeric_id(existing_num_ids))
        existing_num_ids.add(new_num_id)
        num_remap[old_num_id] = new_num_id
        copied_num = _clone(source_num)
        copied_num.set(f"{{{W_NS}}}numId", new_num_id)
        abstract_ref = copied_num.find("w:abstractNumId", NS)
        if abstract_ref is not None:
            abstract_ref.set(f"{{{W_NS}}}val", abstract_remap[old_abs_id])
        _append_numbering_child_ordered(skeleton_root, copied_num)
        copied_num_count += 1
    return num_remap, abstract_remap, copied_num_count, copied_abstract_count


def _numbering_nums(root: ET.Element) -> dict[str, ET.Element]:
    return {
        num_id: num
        for num in root.findall("w:num", NS)
        if (num_id := num.attrib.get(f"{{{W_NS}}}numId"))
    }


def _numbering_abstracts(root: ET.Element) -> dict[str, ET.Element]:
    return {
        abstract_id: abstract
        for abstract in root.findall("w:abstractNum", NS)
        if (abstract_id := abstract.attrib.get(f"{{{W_NS}}}abstractNumId"))
    }


def _numbering_num_abstract_id(num: ET.Element) -> str | None:
    abstract = num.find("w:abstractNumId", NS)
    return abstract.attrib.get(f"{{{W_NS}}}val") if abstract is not None else None


def _append_numbering_child_ordered(root: ET.Element, child: ET.Element) -> None:
    child_local = _local_name(child.tag)
    child_rank = 10 if child_local == "abstractNum" else 20
    for index, existing in enumerate(list(root)):
        existing_local = _local_name(existing.tag)
        existing_rank = 10 if existing_local == "abstractNum" else 20 if existing_local == "num" else 30
        if existing_rank > child_rank:
            root.insert(index, child)
            return
    root.append(child)


def _numeric_sort_key(value: str) -> tuple[int, str]:
    try:
        return (int(value), value)
    except (TypeError, ValueError):
        return (10**9, str(value))


def _zip_read(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        return zf.read(name)
    except KeyError:
        return None


def _read_document_relationships(zf: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, ET.Element]]:
    try:
        rels_xml = zf.read("word/_rels/document.xml.rels")
    except KeyError:
        return {}, {}
    root = ET.fromstring(rels_xml)
    targets: dict[str, str] = {}
    elements: dict[str, ET.Element] = {}
    for rel in root.findall(f"{{{REL_NS}}}Relationship"):
        rel_id = rel.attrib.get("Id")
        target = rel.attrib.get("Target")
        if not rel_id or not target:
            continue
        if rel.attrib.get("TargetMode") == "External":
            targets[rel_id] = target
        else:
            targets[rel_id] = _normalize_relationship_target("word/_rels/document.xml.rels", target)
        elements[rel_id] = _clone(rel)
    return targets, elements


def _read_relationships_xml(rels_xml: bytes | None) -> dict[str, ET.Element]:
    if not rels_xml:
        return {}
    root = ET.fromstring(rels_xml)
    return {
        rel_id: _clone(rel)
        for rel in root.findall(f"{{{REL_NS}}}Relationship")
        if (rel_id := rel.attrib.get("Id"))
    }


def _relationship_id_by_type(rels: dict[str, ET.Element], rel_type: str) -> str | None:
    for rel_id, rel in rels.items():
        if rel.attrib.get("Type") == rel_type:
            return rel_id
    return None


def _note_comment_items(root: ET.Element, item_local: str) -> list[ET.Element]:
    return list(root.findall(f"w:{item_local}", NS))


def _note_comment_ids(root: ET.Element, item_local: str) -> set[str]:
    ids: set[str] = set()
    for item in _note_comment_items(root, item_local):
        value = item.attrib.get(f"{{{W_NS}}}id")
        if value is not None:
            ids.add(value)
    return ids


def _next_numeric_id(existing_ids: set[str]) -> int:
    highest = -1
    for value in existing_ids:
        try:
            highest = max(highest, int(value))
        except (TypeError, ValueError):
            continue
    candidate = highest + 1
    while str(candidate) in existing_ids:
        candidate += 1
    return candidate


def _remap_note_comment_reference_ids(elements: list[ET.Element], reference_local: str, remap: dict[str, str]) -> None:
    for element in elements:
        for ref in element.findall(f".//w:{reference_local}", NS):
            value = ref.attrib.get(f"{{{W_NS}}}id")
            if value in remap:
                ref.set(f"{{{W_NS}}}id", remap[value])


def _unmerged_note_comment_reference_count(elements: list[ET.Element], merged_parts: dict[str, bytes]) -> int:
    part_by_reference = {
        str(spec["reference_local"]): str(spec["part_name"])
        for spec in NOTE_COMMENT_PARTS.values()
    }
    count = 0
    for element in elements:
        for reference_local, part_name in part_by_reference.items():
            if part_name in merged_parts:
                continue
            count += len(element.findall(f".//w:{reference_local}", NS))
    return count


def _content_type_has_override(content_types_xml: bytes, part_name: str) -> bool:
    root = ET.fromstring(content_types_xml)
    expected = "/" + part_name.lstrip("/")
    return any(
        item.attrib.get("PartName") == expected
        for item in root.findall(f"{{{CONTENT_TYPES_NS}}}Override")
    )


def _serialize_wordprocessing_xml(root: ET.Element) -> bytes:
    ET.register_namespace("w", W_NS)
    return _with_standalone_xml_declaration(ET.tostring(root, encoding="utf-8", xml_declaration=True))


def _read_supported_object_parts(zf: zipfile.ZipFile, rel_targets: dict[str, str]) -> dict[str, bytes]:
    names = set(zf.namelist())
    parts: dict[str, bytes] = {}
    pending = [target for target in rel_targets.values() if _is_supported_object_part(target) and target in names]
    seen: set[str] = set()
    while pending:
        part = pending.pop()
        if part in seen or part not in names:
            continue
        seen.add(part)
        parts[part] = zf.read(part)
        sidecar = _sidecar_rels_name(part)
        if sidecar in names and sidecar not in seen:
            parts[sidecar] = zf.read(sidecar)
            try:
                root = ET.fromstring(parts[sidecar])
            except ET.ParseError:
                continue
            for rel in root.findall(f"{{{REL_NS}}}Relationship"):
                if rel.attrib.get("TargetMode") == "External":
                    continue
                target = rel.attrib.get("Target")
                if target:
                    nested = _normalize_relationship_target(sidecar, target)
                    if _is_supported_object_part(nested) and nested not in seen:
                        pending.append(nested)
    return parts


def _read_content_types(zf: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, str]]:
    try:
        root = ET.fromstring(zf.read("[Content_Types].xml"))
    except KeyError:
        return {}, {}
    defaults = {
        (item.attrib.get("Extension") or "").lower(): item.attrib.get("ContentType") or ""
        for item in root.findall(f"{{{CONTENT_TYPES_NS}}}Default")
        if item.attrib.get("Extension")
    }
    overrides = {
        (item.attrib.get("PartName") or "").lstrip("/"): item.attrib.get("ContentType") or ""
        for item in root.findall(f"{{{CONTENT_TYPES_NS}}}Override")
        if item.attrib.get("PartName")
    }
    return defaults, overrides


def _relationship_attribute_names() -> set[str]:
    return {
        f"{{{R_NS}}}id",
        f"{{{R_NS}}}embed",
        f"{{{R_NS}}}link",
        f"{{{R_NS}}}dm",
        f"{{{R_NS}}}lo",
        f"{{{R_NS}}}qs",
        f"{{{R_NS}}}cs",
    }


def _relationship_ids_in_element(element: ET.Element) -> set[str]:
    rel_attrs = _relationship_attribute_names()
    ids: set[str] = set()
    for node in element.iter():
        for attr_name, value in node.attrib.items():
            if attr_name in rel_attrs and value:
                ids.add(value)
    return ids


def _relationship_ids_in_elements(elements: list[ET.Element]) -> set[str]:
    ids: set[str] = set()
    for element in elements:
        ids.update(_relationship_ids_in_element(element))
    return ids


def _remap_relationship_ids_in_elements(elements: list[ET.Element], remap: dict[str, str]) -> None:
    rel_attrs = _relationship_attribute_names()
    for element in elements:
        for node in element.iter():
            for attr_name in rel_attrs:
                value = node.attrib.get(attr_name)
                if value in remap:
                    node.set(attr_name, remap[value])


def _remove_relationship_ids_in_elements(elements: list[ET.Element], rel_ids: set[str]) -> None:
    rel_attrs = _relationship_attribute_names()
    for element in elements:
        for node in element.iter():
            for attr_name in rel_attrs:
                if node.attrib.get(attr_name) in rel_ids:
                    del node.attrib[attr_name]


def _relationship_ids_from_rels_xml(rels_xml: bytes | None) -> set[str]:
    if not rels_xml:
        return set()
    root = ET.fromstring(rels_xml)
    return {rel_id for rel in root.findall(f"{{{REL_NS}}}Relationship") if (rel_id := rel.attrib.get("Id"))}


def _next_relationship_id(existing_ids: set[str]) -> str:
    highest = 0
    for rel_id in existing_ids:
        if rel_id.startswith("rId") and rel_id[3:].isdigit():
            highest = max(highest, int(rel_id[3:]))
    index = highest + 1
    while True:
        candidate = f"rId{index}"
        if candidate not in existing_ids:
            return candidate
        index += 1


def _next_package_part_name(original_name: str, existing_names: set[str]) -> str:
    directory = posixpath.dirname(original_name)
    stem = Path(original_name).stem
    suffix = Path(original_name).suffix
    index = 1
    while True:
        candidate = posixpath.join(directory, f"{stem}_phase110_{index}{suffix}")
        if candidate not in existing_names:
            return candidate
        index += 1


def _relative_target_for_relationship(rels_name: str, package_part_name: str) -> str:
    owner = _owner_part_for_rels_name(rels_name)
    base_dir = posixpath.dirname(owner) if owner else ""
    return posixpath.relpath(package_part_name, base_dir or ".").replace("\\", "/")


def _normalize_relationship_target(rels_name: str, target: str) -> str:
    target = target.replace("\\", "/")
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    owner = _owner_part_for_rels_name(rels_name)
    base_dir = posixpath.dirname(owner) if owner else ""
    return posixpath.normpath(posixpath.join(base_dir, target))


def _owner_part_for_rels_name(rels_name: str) -> str | None:
    name = rels_name.replace("\\", "/")
    if name == "_rels/.rels":
        return ""
    if "/_rels/" not in name or not name.endswith(".rels"):
        return None
    prefix, rel_file = name.rsplit("/_rels/", 1)
    owner_file = rel_file[:-5]
    return posixpath.normpath(posixpath.join(prefix, owner_file)) if owner_file else None


def _sidecar_rels_name(part_name: str) -> str:
    normalized = part_name.replace("\\", "/").lstrip("/")
    return posixpath.join(posixpath.dirname(normalized), "_rels", posixpath.basename(normalized) + ".rels")


def _is_sidecar_relationship_part(part_name: str | None) -> bool:
    normalized = (part_name or "").replace("\\", "/").lstrip("/")
    return "/_rels/" in normalized and normalized.endswith(".rels")


def _is_supported_object_part(part_name: str | None) -> bool:
    if not part_name:
        return False
    normalized = part_name.replace("\\", "/").lstrip("/")
    return normalized.startswith(("word/media/", "word/embeddings/", "word/charts/", "word/diagrams/")) or (
        _is_sidecar_relationship_part(normalized)
        and normalized.startswith(("word/charts/_rels/", "word/diagrams/_rels/", "word/embeddings/_rels/"))
    )


def _remap_relationship_targets_in_rels_xml(
    rels_xml: bytes,
    remap: dict[str, str],
    *,
    rels_name: str,
    final_rels_name: str,
) -> bytes:
    root = ET.fromstring(rels_xml)
    for rel in root.findall(f"{{{REL_NS}}}Relationship"):
        if rel.attrib.get("TargetMode") == "External":
            continue
        target = rel.attrib.get("Target")
        if not target:
            continue
        normalized = _normalize_relationship_target(rels_name, target)
        final_target = remap.get(normalized)
        if final_target:
            rel.set("Target", _relative_target_for_relationship(final_rels_name, final_target))
    return _serialize_relationships_xml(root)


def _default_content_type_for_extension(extension: str) -> str:
    mapping = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "gif": "image/gif",
        "bmp": "image/bmp",
        "emf": "image/x-emf",
        "wmf": "image/x-wmf",
        "svg": "image/svg+xml",
        "bin": "application/vnd.openxmlformats-officedocument.oleObject",
        "xml": "application/xml",
    }
    return mapping.get(extension.lower(), "application/octet-stream")


def _has_drawing(element: ET.Element) -> bool:
    return element.find(".//w:drawing", NS) is not None or element.find(".//w:pict", NS) is not None


def _has_math(element: ET.Element) -> bool:
    return element.find(f".//{{{M_NS}}}oMath") is not None or element.find(f".//{{{M_NS}}}oMathPara") is not None


def _has_note_comment_reference(element: ET.Element) -> bool:
    return any(
        element.find(f".//w:{local_name}", NS) is not None
        for local_name in ("footnoteReference", "endnoteReference", "commentReference")
    )


def _has_reference_anchor(element: ET.Element) -> bool:
    return (
        element.find(".//w:hyperlink", NS) is not None
        or _has_non_toc_bookmark(element)
        or any(
            _field_instruction_is_reference(instr.text or "")
            for instr in element.findall(".//w:instrText", NS)
        )
        or any(
            _field_instruction_is_reference(field.attrib.get(_qn("instr"), ""))
            for field in element.findall(".//w:fldSimple", NS)
        )
    )


def _has_caption_sequence_field(element: ET.Element) -> bool:
    return any(
        _field_instruction_is_sequence(instr.text or "")
        for instr in element.findall(".//w:instrText", NS)
    ) or any(
        _field_instruction_is_sequence(field.attrib.get(_qn("instr"), ""))
        for field in element.findall(".//w:fldSimple", NS)
    )


def _has_non_toc_bookmark(element: ET.Element) -> bool:
    for marker in element.findall(".//w:bookmarkStart", NS):
        name = marker.attrib.get(_qn("name"), "")
        if not name.startswith("_Toc"):
            return True
    for marker in element.findall(".//w:bookmarkEnd", NS):
        marker_id = marker.attrib.get(_qn("id"))
        if not marker_id:
            return True
        start = element.find(f'.//w:bookmarkStart[@w:id="{marker_id}"]', NS)
        if start is None or not (start.attrib.get(_qn("name"), "").startswith("_Toc")):
            return True
    return False


def _field_instruction_is_reference(value: str) -> bool:
    return bool(re.search(r"\b(?:REF|PAGEREF|NOTEREF|HYPERLINK)\b", value or "", re.I))


def _field_instruction_is_sequence(value: str) -> bool:
    return bool(re.search(r"\bSEQ\b", value or "", re.I))


def _ensure_ignorable_namespace_declarations(root: ET.Element) -> None:
    mc_ns = "http://schemas.openxmlformats.org/markup-compatibility/2006"
    value = root.attrib.get(f"{{{mc_ns}}}Ignorable", "")
    for prefix in value.split():
        uri = _KNOWN_IGNORABLE_NAMESPACES.get(prefix)
        if uri and not _root_xml_has_namespace(root, prefix, uri):
            root.set(f"xmlns:{prefix}", uri)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _root_xml_has_namespace(root: ET.Element, prefix: str, uri: str) -> bool:
    # ElementTree does not expose xmlns declarations in attrib.  Serializing
    # just the start tag is enough to prevent duplicate manual declarations.
    text = ET.tostring(root, encoding="unicode", short_empty_elements=False)
    start = text.split(">", 1)[0]
    return f'xmlns:{prefix}="{uri}"' in start or f"xmlns:{prefix}='{uri}'" in start
