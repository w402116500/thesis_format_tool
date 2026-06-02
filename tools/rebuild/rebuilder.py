"""Deterministic Template-First Rebuild.

The MVP copies the template package, preserves styles/page/header/footer parts,
and rewrites only the main document body with approved migration actions. P0
text blocks are emitted as template-styled paragraphs; P1 table/figure/caption
blocks are copied from the source DOCX with package relationships/media carried
forward. P2 objects remain conservative and are skipped for review.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from tools.core.template_profile import NS, W_NS, _attr, _read_xml
from tools.rebuild.schemas import (
    ContentBlock,
    ContentBlockSet,
    MigrationAction,
    MigrationPlan,
    RebuildArtifact,
    RebuildResult,
    RebuildStepResult,
    TemplateSlot,
    TemplateSlotSet,
)

_P0_BLOCK_TYPES = {"abstract_heading", "abstract", "keyword", "heading", "paragraph", "reference_heading", "reference_item"}
_P1_BLOCK_TYPES = {"table", "figure", "figure_caption", "table_caption"}
_SKIPPED_OBJECT_TYPES = {"equation", "footnote"}
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
EMU_PER_INCH = 914400
MAX_STANDALONE_DRAWING_HEIGHT_EMU = int(2.9 * EMU_PER_INCH)
TOC_BOOKMARK_NAME = "RebuildTocScope"
TOC_BOOKMARK_ID = "901"
KNOWN_DOCUMENT_NAMESPACES = {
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
KNOWN_STYLE_NAMESPACES = {
    **KNOWN_DOCUMENT_NAMESPACES,
    "r": R_NS,
}
ET.register_namespace("w", W_NS)
ET.register_namespace("r", R_NS)
ET.register_namespace("mc", MC_NS)
ET.register_namespace("wp", WP_NS)
ET.register_namespace("a", A_NS)
ET.register_namespace("pic", PIC_NS)
for _prefix, _uri in KNOWN_DOCUMENT_NAMESPACES.items():
    ET.register_namespace(_prefix, _uri)
ET.register_namespace("", REL_NS)


class TemplateFirstRebuilder:
    """Create a conservative `formatted.docx` from template + migration plan."""

    def rebuild(
        self,
        *,
        template_docx: str | Path,
        output_docx: str | Path,
        content_blocks: ContentBlockSet,
        template_slots: TemplateSlotSet,
        migration_plan: MigrationPlan,
        result_json: str | Path | None = None,
    ) -> RebuildResult:
        template_path = Path(template_docx)
        output_path = Path(output_docx)
        if not template_path.is_file():
            raise FileNotFoundError(f"Template DOCX not found: {template_path}")
        if output_path.resolve() == template_path.resolve():
            raise ValueError("output_docx must not overwrite template_docx")
        block_map = {block.block_id: block for block in content_blocks.blocks}
        slot_map = {slot.slot_id: slot for slot in template_slots.slots}
        object_fragments = _SourceObjectFragments.from_docx(content_blocks.source_path)
        body_children, step_results, planning_summary = self._build_body_children(migration_plan, block_map, slot_map, object_fragments)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        copy_summary = self._copy_template_with_document_xml(
            template_path,
            output_path,
            body_children,
            object_fragments,
        )
        style_merge_summary = copy_summary.get("style_merge", {})
        layout_normalization_summary = copy_summary.get("layout_normalization", {})
        status_counts: dict[str, int] = {}
        for step in step_results:
            status_counts[step.status] = status_counts.get(step.status, 0) + 1
        failed = status_counts.get("failed", 0)
        applied = status_counts.get("applied", 0)
        skipped = status_counts.get("skipped", 0)
        status = "FAILED" if failed else ("WARNING" if skipped else "PASS")
        deliverable = failed == 0 and output_path.exists() and zipfile.is_zipfile(output_path)
        result = RebuildResult.create(
            task_id=migration_plan.task_id,
            migration_plan_path=None,
            status=status,
            deliverable=deliverable,
            artifacts=[
                RebuildArtifact("formatted_docx", str(output_path), file_hash=_sha256(output_path)),
            ],
            steps=step_results,
            summary={
                "rebuilder": "TemplateFirstRebuilder",
                "applied_count": applied,
                "skipped_count": skipped,
                "failed_count": failed,
                "template_preserved": True,
                "body_rewritten": True,
                "style_merge": style_merge_summary,
                "layout_normalization": layout_normalization_summary,
                "object_blocks_migrated": sum(1 for step in step_results if step.status == "applied" and step.metadata.get("block_type") in _P1_BLOCK_TYPES),
                "object_blocks_deferred": sum(1 for step in step_results if step.status == "skipped" and step.metadata.get("block_type") in _SKIPPED_OBJECT_TYPES),
                **planning_summary,
            },
        )
        if result_json:
            result.write_json(result_json)
        return result

    def _build_body_children(
        self,
        migration_plan: MigrationPlan,
        block_map: dict[str, ContentBlock],
        slot_map: dict[str, TemplateSlot],
        object_fragments: "_SourceObjectFragments",
    ) -> tuple[list[ET.Element], list[RebuildStepResult], dict[str, object]]:
        children: list[ET.Element] = []
        steps: list[RebuildStepResult] = []
        toc_field_inserted = False
        toc_static_entries_covered = 0
        for action in sorted(migration_plan.actions, key=lambda item: item.order):
            block = block_map.get(action.source_block_id)
            slot = slot_map.get(action.target_slot_id)
            if block is None:
                steps.append(_step(action, "failed", "内容块不存在，无法重建"))
                continue
            if block.block_type == "toc":
                if action.metadata.get("toc_rebuild") and action.operation == "insert" and not toc_field_inserted:
                    children.extend(_dynamic_toc_field_elements())
                    toc_field_inserted = True
                    steps.append(
                        _step(
                            action,
                            "applied",
                            "已重建动态目录域，静态页码由 Word/LibreOffice 刷新",
                            block=block,
                            slot=slot,
                            output_index=len(children) - 1,
                            metadata_extra={
                                "toc_rebuild": True,
                                "toc_strategy": "word_field_rebuild",
                                "static_page_numbers_copied": False,
                            },
                        )
                    )
                    continue
                if action.metadata.get("toc_rebuild"):
                    toc_static_entries_covered += 1
                    steps.append(
                        _step(
                            action,
                            "applied",
                            "静态目录条目已由重建目录域覆盖，未复制旧页码",
                            block=block,
                            slot=slot,
                            output_index=None,
                            metadata_extra={
                                "toc_rebuild": True,
                                "toc_strategy": "covered_by_word_field",
                                "toc_entry": True,
                                "static_page_numbers_copied": False,
                            },
                        )
                    )
                    continue
            if action.operation == "skip":
                reason = action.reason or "迁移计划要求跳过"
                if block.block_type in _SKIPPED_OBJECT_TYPES and "P2" not in reason:
                    reason = f"{block.block_type} 属于 P2 对象；{reason}"
                steps.append(_step(action, "skipped", reason, block=block, slot=slot))
                continue
            if block.block_type in _P1_BLOCK_TYPES:
                migrated = object_fragments.elements_for_block(block)
                if not migrated:
                    steps.append(_step(action, "skipped", f"{block.block_type} 对象未找到可安全复制的源片段", block=block, slot=slot))
                    continue
                children.extend(migrated)
                steps.append(
                    _step(
                        action,
                        "applied",
                        f"已安全复制 {block.block_type} 对象到模板主文档",
                        block=block,
                        slot=slot,
                        output_index=len(children) - 1,
                    )
                )
                continue
            if block.block_type in _SKIPPED_OBJECT_TYPES or block.block_type not in _P0_BLOCK_TYPES:
                steps.append(_step(action, "skipped", f"{block.block_type} 对象迁移将在后续对象级重建阶段处理", block=block, slot=slot))
                continue
            paragraph = object_fragments.paragraph_for_text_block(
                block,
                style_id=action.target_style_id or (slot.target_style_id if slot else None),
            )
            children.append(paragraph)
            steps.append(_step(action, "applied", "已写入模板主文档正文", block=block, slot=slot, output_index=len(children) - 1))
        if not children:
            children.append(_paragraph("", style_id=None))
        return children, steps, {
            "toc_field_rebuilt": toc_field_inserted,
            "toc_static_entries_covered": toc_static_entries_covered,
        }

    def _copy_template_with_document_xml(
        self,
        template_path: Path,
        output_path: Path,
        body_children: list[ET.Element],
        object_fragments: "_SourceObjectFragments",
    ) -> dict[str, object]:
        with zipfile.ZipFile(template_path, "r") as src:
            original_xml = _read_xml(src, "word/document.xml")
            template_rels_xml = _read_xml(src, "word/_rels/document.xml.rels", required=False)
            template_content_types_xml = _read_xml(src, "[Content_Types].xml", required=False)
            template_styles_xml = _read_xml(src, "word/styles.xml", required=False)
            template_keep_rel_ids = _template_preserved_relationship_ids(original_xml)
            source_rel_ids = _relationship_ids_in_elements(body_children)
            referenced_style_ids = _style_ids_in_elements(body_children)
            styles_xml, style_merge_summary = _merge_referenced_source_styles(
                template_styles_xml,
                object_fragments.styles_xml,
                referenced_style_ids,
            )
            template_rel_ids = _relationship_ids_from_rels_xml(template_rels_xml)
            source_rel_collisions = source_rel_ids & template_rel_ids
            if source_rel_collisions:
                existing_ids = template_rel_ids | source_rel_ids
                remap: dict[str, str] = {}
                for rel_id in sorted(source_rel_collisions):
                    new_id = _next_relationship_id(existing_ids)
                    remap[rel_id] = new_id
                    existing_ids.add(new_id)
                _remap_relationship_ids_in_elements(body_children, remap)
                object_fragments.rel_id_remap.update(remap)
            document_xml, layout_normalization_summary = _replace_body_children(original_xml, body_children)
            settings_xml = _settings_xml_with_update_fields(_read_xml(src, "word/settings.xml", required=False))
            template_supported_parts_to_keep = _template_supported_parts_to_keep(src, template_rels_xml, template_keep_rel_ids)
            source_package_parts = object_fragments._used_package_parts()
            with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as dst:
                written: set[str] = set()
                for info in src.infolist():
                    if info.filename in {"word/_rels/document.xml.rels", "[Content_Types].xml"}:
                        continue
                    if info.filename in source_package_parts:
                        continue
                    if _is_supported_object_part(info.filename) and info.filename not in template_supported_parts_to_keep:
                        continue
                    if info.filename == "word/document.xml":
                        data = document_xml
                    elif info.filename == "word/styles.xml" and styles_xml is not None:
                        data = styles_xml
                    elif info.filename == "word/settings.xml" and settings_xml is not None:
                        data = settings_xml
                    else:
                        data = src.read(info.filename)
                    dst.writestr(info, data)
                    written.add(info.filename)
                if styles_xml is not None and "word/styles.xml" not in written:
                    dst.writestr("word/styles.xml", styles_xml)
                    written.add("word/styles.xml")
                if settings_xml is not None and "word/settings.xml" not in written:
                    dst.writestr("word/settings.xml", settings_xml)
                    written.add("word/settings.xml")
                for part_name, data in object_fragments.package_parts.items():
                    if part_name not in source_package_parts:
                        continue
                    if part_name not in written:
                        dst.writestr(part_name, data)
                        written.add(part_name)
                rels_data = object_fragments.document_rels_xml(template_rels_xml, template_keep_rel_ids=template_keep_rel_ids)
                if rels_data is not None:
                    dst.writestr("word/_rels/document.xml.rels", rels_data)
                    written.add("word/_rels/document.xml.rels")
                content_types_data = _with_standalone_xml_declaration(
                    _content_types_xml_default_namespace(
                        object_fragments.content_types_xml(
                            template_content_types_xml,
                            final_package_parts=template_supported_parts_to_keep | source_package_parts,
                        )
                    )
                )
                if content_types_data is not None:
                    dst.writestr("[Content_Types].xml", content_types_data)
                    written.add("[Content_Types].xml")
        return {
            "style_merge": style_merge_summary,
            "layout_normalization": layout_normalization_summary,
        }


def _replace_body_children(document_xml: bytes, children: list[ET.Element]) -> tuple[bytes, dict[str, object]]:
    root = ET.fromstring(document_xml)
    ignorable_prefixes = _ensure_ignorable_namespaces(root)
    body = root.find("w:body", NS)
    if body is None:
        raise ValueError("Template document.xml does not contain w:body")
    sect_pr = None
    page_geometry_sect_pr = None
    for child in list(body):
        if child.tag == f"{{{W_NS}}}sectPr":
            if page_geometry_sect_pr is None:
                page_geometry_sect_pr = child
            sect_pr = child
            break
        nested = child.find("w:pPr/w:sectPr", NS)
        if nested is not None:
            if page_geometry_sect_pr is None:
                page_geometry_sect_pr = nested
            sect_pr = nested
    for child in list(body):
        body.remove(child)
    layout_normalization_summary = _normalize_rebuilt_layout_controls(
        children,
        sect_pr,
        page_geometry_sect_pr=page_geometry_sect_pr,
    )
    for child in children:
        body.append(child)
    if sect_pr is not None:
        body.append(sect_pr)
    xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return _with_standalone_xml_declaration(_declare_ignorable_namespaces(xml, ignorable_prefixes)), layout_normalization_summary


def _normalize_rebuilt_layout_controls(
    children: list[ET.Element],
    sect_pr: ET.Element | None,
    *,
    page_geometry_sect_pr: ET.Element | None = None,
) -> dict[str, object]:
    """Apply conservative pagination normalizations to copied source XML."""

    relaxed_paragraphs = 0
    removed_controls = 0
    for child in children:
        removed = _relax_drawing_paragraph_pagination(child)
        if removed:
            relaxed_paragraphs += 1
            removed_controls += removed
    front_cover_detected = _looks_like_front_cover(children)
    cover_duplicate_colons_removed = _normalize_front_cover_duplicate_colons(children) if front_cover_detected else 0
    cover_title_font_adjustments = _normalize_front_cover_title_fit(children) if front_cover_detected else 0
    front_matter_page_breaks_inserted = _restore_front_matter_page_breaks(children) if front_cover_detected else 0
    standalone_drawings_compacted = _compact_standalone_drawings(children)
    table_caption_keep_next_applied = _keep_table_captions_with_following_table(children)
    table_header_rows_repeated = _repeat_table_header_rows(children)
    table_rows_cant_split_applied = _prevent_table_row_splitting(children)
    reference_paragraphs_left_aligned = _left_align_reference_paragraphs(children)
    toc_outline_levels_marked = _mark_toc_scope_and_outline_levels(children)
    section_geometry_source = page_geometry_sect_pr or sect_pr
    cover_section_inserted = (
        _insert_cover_section_after_cover(children, section_geometry_source)
        if front_cover_detected
        else False
    )
    front_matter_section_inserted = (
        _insert_front_matter_section_before_body(children, sect_pr, section_geometry_source)
        if front_cover_detected
        else False
    )
    title_page_footer_suppressed = False
    if front_cover_detected and sect_pr is not None:
        if front_matter_section_inserted:
            title_page_footer_suppressed = True
            _remove_section_title_page(sect_pr)
        else:
            title_page_footer_suppressed = _ensure_section_title_page(sect_pr)
    return {
        "drawing_paragraphs_relaxed": relaxed_paragraphs,
        "drawing_paragraph_keep_controls_removed": removed_controls,
        "front_cover_detected": front_cover_detected,
        "cover_duplicate_colons_removed": cover_duplicate_colons_removed,
        "cover_title_font_adjustments": cover_title_font_adjustments,
        "front_matter_page_breaks_inserted": front_matter_page_breaks_inserted,
        "standalone_drawings_compacted": standalone_drawings_compacted,
        "table_caption_keep_next_applied": table_caption_keep_next_applied,
        "table_header_rows_repeated": table_header_rows_repeated,
        "table_rows_cant_split_applied": table_rows_cant_split_applied,
        "reference_paragraphs_left_aligned": reference_paragraphs_left_aligned,
        "toc_outline_levels_marked": toc_outline_levels_marked,
        "toc_bookmark_inserted": toc_outline_levels_marked > 0,
        "cover_section_inserted": cover_section_inserted,
        "front_matter_section_inserted": front_matter_section_inserted,
        "title_page_footer_suppressed": title_page_footer_suppressed,
    }


def _relax_drawing_paragraph_pagination(element: ET.Element) -> int:
    if element.tag != f"{{{W_NS}}}p" or element.find(".//w:drawing", NS) is None:
        return 0
    p_pr = element.find("w:pPr", NS)
    if p_pr is None:
        return 0
    removed = 0
    for local_name in ("keepNext", "keepLines"):
        for node in list(p_pr.findall(f"w:{local_name}", NS)):
            p_pr.remove(node)
            removed += 1
    return removed


def _looks_like_front_cover(children: list[ET.Element]) -> bool:
    if not children or children[0].tag != f"{{{W_NS}}}tbl":
        return False
    first_pages_text = "".join(_element_text(child) for child in children[:2]).replace(" ", "")
    cover_markers = (
        "毕业论文",
        "毕业设计",
        "论文（设计）",
        "学位论文",
        "GraduationThesis",
        "GraduationThesis(Project)",
    )
    return any(marker in first_pages_text for marker in cover_markers)


def _normalize_front_cover_title_fit(children: list[ET.Element]) -> int:
    if not children or children[0].tag != f"{{{W_NS}}}tbl":
        return 0
    for table in children[:2]:
        if table.tag != f"{{{W_NS}}}tbl":
            continue
        for paragraph in table.findall(".//w:p", NS):
            title_text = _cover_title_text(paragraph)
            if not title_text or paragraph.find(".//w:br", NS) is not None:
                continue
            if _shrink_paragraph_font_size(paragraph, max_half_points=40):
                return 1
    return 0


def _normalize_front_cover_duplicate_colons(children: list[ET.Element]) -> int:
    removed = 0
    for table in children[:2]:
        if table.tag != f"{{{W_NS}}}tbl":
            continue
        for paragraph in list(table.findall(".//w:p", NS)):
            if _paragraph_visible_text(paragraph) != "：":
                continue
            if _previous_paragraph_text_endswith_colon(table, paragraph):
                _clear_paragraph_text(paragraph)
                removed += 1
    return removed


def _insert_front_matter_section_before_body(
    children: list[ET.Element],
    final_sect_pr: ET.Element | None,
    geometry_sect_pr: ET.Element | None,
) -> bool:
    if final_sect_pr is None or geometry_sect_pr is None:
        return False
    index = _find_body_child_by_text(children, ("1 绪论",))
    if index is None or index == 0:
        return False
    previous = children[index - 1]
    if previous.find("w:pPr/w:sectPr", NS) is not None:
        return False
    if previous.tag != f"{{{W_NS}}}p":
        previous = _page_break_paragraph()
        children.insert(index, previous)
    p_pr = previous.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        previous.insert(0, p_pr)
    if p_pr.find("w:sectPr", NS) is not None:
        return False
    p_pr.append(_front_matter_section_properties(final_sect_pr, geometry_sect_pr))
    _ensure_page_number_start(final_sect_pr, start=1)
    return True


def _insert_cover_section_after_cover(children: list[ET.Element], geometry_sect_pr: ET.Element | None) -> bool:
    if geometry_sect_pr is None:
        return False
    insert_at = _leading_cover_end_index(children)
    if insert_at is None or insert_at <= 0 or insert_at >= len(children):
        return False
    previous = children[insert_at - 1]
    if previous.find("w:pPr/w:sectPr", NS) is not None:
        return False
    section_paragraph = ET.Element(_qn("p"))
    p_pr = ET.SubElement(section_paragraph, _qn("pPr"))
    p_pr.append(_cover_section_properties(geometry_sect_pr))
    children.insert(insert_at, section_paragraph)
    return True


def _leading_cover_end_index(children: list[ET.Element]) -> int | None:
    if not children or children[0].tag != f"{{{W_NS}}}tbl":
        return None
    count = 0
    for child in children[:3]:
        if child.tag != f"{{{W_NS}}}tbl":
            break
        text = _element_text(child).replace(" ", "")
        if count == 0 or any(marker in text for marker in ("GraduationThesis", "School", "学院", "学生姓名")):
            count += 1
            continue
        break
    return count or None


def _cover_section_properties(final_sect_pr: ET.Element) -> ET.Element:
    section = _section_page_geometry(final_sect_pr)
    section_type = ET.Element(_qn("type"))
    section_type.set(_qn("val"), "continuous")
    _insert_section_child(section, section_type)
    return section


def _front_matter_section_properties(final_sect_pr: ET.Element, geometry_sect_pr: ET.Element) -> ET.Element:
    section = _section_page_geometry(geometry_sect_pr)
    for child in list(final_sect_pr):
        local_name = _local_name(child.tag)
        if local_name == "footerReference":
            _insert_section_child(section, ET.fromstring(ET.tostring(child, encoding="utf-8")))
    pg_num_type = ET.Element(_qn("pgNumType"))
    pg_num_type.set(_qn("fmt"), "upperRoman")
    pg_num_type.set(_qn("start"), "1")
    _insert_section_child(section, pg_num_type)
    return section


def _section_page_geometry(source_sect_pr: ET.Element) -> ET.Element:
    section = ET.Element(_qn("sectPr"))
    for child in list(source_sect_pr):
        if _local_name(child.tag) in {"pgSz", "pgMar", "paperSrc", "pgBorders", "cols", "docGrid"}:
            _insert_section_child(section, ET.fromstring(ET.tostring(child, encoding="utf-8")))
    return section


def _ensure_page_number_start(sect_pr: ET.Element, *, start: int) -> None:
    pg_num_type = sect_pr.find("w:pgNumType", NS)
    if pg_num_type is None:
        pg_num_type = ET.Element(_qn("pgNumType"))
        _insert_section_child(sect_pr, pg_num_type)
    pg_num_type.set(_qn("start"), str(start))


def _insert_section_child(sect_pr: ET.Element, child: ET.Element) -> None:
    order = {
        "headerReference": 10,
        "footerReference": 10,
        "footnotePr": 20,
        "endnotePr": 20,
        "type": 30,
        "pgSz": 40,
        "pgMar": 50,
        "paperSrc": 60,
        "pgBorders": 70,
        "lnNumType": 80,
        "pgNumType": 90,
        "cols": 100,
        "formProt": 110,
        "vAlign": 120,
        "noEndnote": 130,
        "titlePg": 140,
        "textDirection": 150,
        "bidi": 160,
        "rtlGutter": 170,
        "docGrid": 180,
        "printerSettings": 190,
        "sectPrChange": 200,
    }
    child_order = order.get(_local_name(child.tag), 10_000)
    insert_at = len(list(sect_pr))
    for index, existing in enumerate(list(sect_pr)):
        if order.get(_local_name(existing.tag), 10_000) > child_order:
            insert_at = index
            break
    sect_pr.insert(insert_at, child)


def _restore_front_matter_page_breaks(children: list[ET.Element]) -> int:
    inserted = 0
    targets = (
        ("原创性声明",),
        ("摘  要", "摘要"),
        ("Abstract",),
        ("1 绪论",),
        ("参考文献", "References"),
    )
    for aliases in targets:
        index = _find_body_child_by_text(children, aliases)
        if index is None or index == 0:
            continue
        previous = children[index - 1]
        if _element_ends_with_page_break(previous) or _paragraph_has_page_break_before(children[index]):
            continue
        children.insert(index, _page_break_paragraph())
        inserted += 1
    return inserted


def _compact_standalone_drawings(children: list[ET.Element]) -> int:
    compacted = 0
    for index, child in enumerate(children):
        if child.tag != f"{{{W_NS}}}p" or child.find(".//w:drawing", NS) is None:
            continue
        previous_text = _element_text(children[index - 1]).strip() if index > 0 else ""
        next_text = _element_text(children[index + 1]).strip() if index + 1 < len(children) else ""
        if _looks_like_figure_caption(previous_text) or _looks_like_figure_caption(next_text):
            continue
        if _scale_drawing_extents_to_max_height(child, MAX_STANDALONE_DRAWING_HEIGHT_EMU):
            compacted += 1
    return compacted


def _looks_like_figure_caption(text: str) -> bool:
    return re.match(r"^图\s*\d+(?:[.\-．]\d+)*", text.strip()) is not None


def _scale_drawing_extents_to_max_height(paragraph: ET.Element, max_height_emu: int) -> bool:
    changed = False
    for extent in paragraph.findall(f".//{{{WP_NS}}}extent"):
        changed = _scale_extent_to_max_height(extent, max_height_emu) or changed
    for extent in paragraph.findall(f".//{{{A_NS}}}ext"):
        changed = _scale_extent_to_max_height(extent, max_height_emu) or changed
    return changed


def _scale_extent_to_max_height(extent: ET.Element, max_height_emu: int) -> bool:
    cx = _safe_int(extent.attrib.get("cx"))
    cy = _safe_int(extent.attrib.get("cy"))
    if cx is None or cy is None or cy <= max_height_emu or cy <= 0:
        return False
    new_cx = max(1, round(cx * max_height_emu / cy))
    extent.set("cx", str(new_cx))
    extent.set("cy", str(max_height_emu))
    return True


def _keep_table_captions_with_following_table(children: list[ET.Element]) -> int:
    applied = 0
    for index, child in enumerate(children[:-1]):
        if not _is_table_caption_followed_by_table(children, index):
            continue
        if _ensure_paragraph_keep_next(child):
            applied += 1
    return applied


def _repeat_table_header_rows(children: list[ET.Element]) -> int:
    applied = 0
    for index, child in enumerate(children[:-1]):
        if not _is_table_caption_followed_by_table(children, index):
            continue
        table = children[index + 1]
        first_row = table.find("w:tr", NS)
        if first_row is not None and _ensure_table_row_property(first_row, "tblHeader"):
            applied += 1
    return applied


def _prevent_table_row_splitting(children: list[ET.Element]) -> int:
    applied = 0
    for index, child in enumerate(children[:-1]):
        if not _is_table_caption_followed_by_table(children, index):
            continue
        table = children[index + 1]
        for row in table.findall("w:tr", NS):
            if _ensure_table_row_property(row, "cantSplit"):
                applied += 1
    return applied


def _is_table_caption_followed_by_table(children: list[ET.Element], index: int) -> bool:
    if index < 0 or index >= len(children) - 1:
        return False
    caption = children[index]
    return (
        caption.tag == f"{{{W_NS}}}p"
        and children[index + 1].tag == f"{{{W_NS}}}tbl"
        and re.match(r"^表\s*\d+(?:[.\-．]\d+)*", _element_text(caption).strip()) is not None
    )


def _ensure_table_row_property(row: ET.Element, local_name: str) -> bool:
    tr_pr = row.find("w:trPr", NS)
    if tr_pr is None:
        tr_pr = ET.Element(_qn("trPr"))
        row.insert(0, tr_pr)
    if tr_pr.find(f"w:{local_name}", NS) is not None:
        return False
    tr_pr.append(ET.Element(_qn(local_name)))
    return True


def _ensure_paragraph_keep_next(paragraph: ET.Element) -> bool:
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    if p_pr.find("w:keepNext", NS) is not None:
        return False
    p_pr.insert(0, ET.Element(_qn("keepNext")))
    return True


def _left_align_reference_paragraphs(children: list[ET.Element]) -> int:
    heading_index = _find_body_child_by_text(children, ("参考文献", "References"))
    if heading_index is None:
        return 0
    aligned = 0
    for child in children[heading_index + 1 :]:
        if child.tag == f"{{{W_NS}}}tbl":
            break
        if child.tag != f"{{{W_NS}}}p":
            continue
        text = _element_text(child).strip()
        if not text:
            continue
        if re.match(r"^\[\d+\]", text) is None:
            continue
        if _set_paragraph_justification(child, "left"):
            aligned += 1
    return aligned


def _set_paragraph_justification(paragraph: ET.Element, value: str) -> bool:
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    jc = p_pr.find("w:jc", NS)
    if jc is None:
        jc = ET.Element(_qn("jc"))
        p_pr.append(jc)
    if _attr(jc, "val") == value:
        return False
    jc.set(_qn("val"), value)
    return True


def _find_body_child_by_text(children: list[ET.Element], aliases: tuple[str, ...]) -> int | None:
    for index, child in enumerate(children):
        if child.tag != f"{{{W_NS}}}p":
            continue
        text = _element_text(child).strip()
        if any(text == alias for alias in aliases):
            return index
    return None


def _element_ends_with_page_break(element: ET.Element) -> bool:
    last_break_type = None
    for br in element.findall(".//w:br", NS):
        last_break_type = _attr(br, "type")
    return last_break_type == "page"


def _paragraph_has_page_break_before(element: ET.Element) -> bool:
    return element.tag == f"{{{W_NS}}}p" and element.find("w:pPr/w:pageBreakBefore", NS) is not None


def _page_break_paragraph() -> ET.Element:
    paragraph = ET.Element(_qn("p"))
    run = ET.SubElement(paragraph, _qn("r"))
    br = ET.SubElement(run, _qn("br"))
    br.set(_qn("type"), "page")
    return paragraph


def _dynamic_toc_field_elements() -> list[ET.Element]:
    return [
        _dynamic_toc_heading_paragraph(),
        _dynamic_toc_field_paragraph(),
    ]


def _dynamic_toc_heading_paragraph() -> ET.Element:
    paragraph = _paragraph("目 录", style_id=None)
    p_pr = ET.Element(_qn("pPr"))
    ET.SubElement(p_pr, _qn("pageBreakBefore"))
    paragraph.insert(0, p_pr)
    return paragraph


def _dynamic_toc_field_paragraph() -> ET.Element:
    paragraph = ET.Element(_qn("p"))

    begin_run = ET.SubElement(paragraph, _qn("r"))
    begin = ET.SubElement(begin_run, _qn("fldChar"))
    begin.set(_qn("fldCharType"), "begin")
    begin.set(_qn("dirty"), "true")

    instr_run = ET.SubElement(paragraph, _qn("r"))
    instr = ET.SubElement(instr_run, _qn("instrText"))
    instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    instr.text = ' TOC \\o "1-3" \\h \\z \\u '

    separate_run = ET.SubElement(paragraph, _qn("r"))
    separate = ET.SubElement(separate_run, _qn("fldChar"))
    separate.set(_qn("fldCharType"), "separate")

    placeholder_run = ET.SubElement(paragraph, _qn("r"))
    placeholder = ET.SubElement(placeholder_run, _qn("t"))
    placeholder.text = "目录将在打开文档或导出 PDF 时自动更新"

    end_run = ET.SubElement(paragraph, _qn("r"))
    end = ET.SubElement(end_run, _qn("fldChar"))
    end.set(_qn("fldCharType"), "end")
    return paragraph


def _mark_toc_scope_and_outline_levels(children: list[ET.Element]) -> int:
    """Add invisible outline metadata used by regenerated TOC fields.

    Copied source headings are visually retargeted to template body styles in
    the Template-First path.  Direct ``w:outlineLvl`` metadata plus a bookmark
    scope lets Word/LibreOffice rebuild the TOC without also indexing cover
    labels and other front-matter paragraphs.
    """

    marked: list[ET.Element] = []
    for child in children:
        child_is_top_level_paragraph = child.tag == f"{{{W_NS}}}p"
        for paragraph in _paragraphs_in_body_child(child):
            level = _toc_outline_level_for_text(_element_text(paragraph).strip()) if paragraph is child and child_is_top_level_paragraph else None
            if level is None:
                _set_paragraph_outline_level(paragraph, 9)
                continue
            _set_paragraph_outline_level(paragraph, level)
            marked.append(paragraph)
    if not marked:
        return 0
    _insert_bookmark_start(marked[0], bookmark_id=TOC_BOOKMARK_ID, name=TOC_BOOKMARK_NAME)
    _append_bookmark_end(marked[-1], bookmark_id=TOC_BOOKMARK_ID)
    return len(marked)


def _toc_outline_level_for_text(text: str) -> int | None:
    normalized = " ".join((text or "").replace("\u3000", " ").split())
    compact = re.sub(r"\s+", "", normalized)
    if not compact:
        return None
    if compact in {"摘要", "摘　要", "Abstract", "ABSTRACT", "致谢", "参考文献"}:
        return 0
    if re.match(r"^第?\s*[一二三四五六七八九十百千万\d]+\s*章\s+\S", normalized):
        return 0
    if re.match(r"^[1-9]\d*\s+\S", normalized):
        return 0
    match = re.match(r"^([1-9]\d*(?:[.．]\d+){1,2})\s+\S", normalized)
    if match:
        return min(match.group(1).count(".") + match.group(1).count("．"), 2)
    return None


def _paragraphs_in_body_child(element: ET.Element) -> list[ET.Element]:
    paragraphs: list[ET.Element] = []
    if element.tag == f"{{{W_NS}}}p":
        paragraphs.append(element)
    paragraphs.extend(element.findall(".//w:p", NS))
    return paragraphs


def _set_paragraph_outline_level(paragraph: ET.Element, level: int) -> None:
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    outline = p_pr.find("w:outlineLvl", NS)
    if outline is None:
        outline = ET.Element(_qn("outlineLvl"))
    else:
        p_pr.remove(outline)
    outline.set(_qn("val"), str(level))
    _insert_ppr_child_before_late_properties(p_pr, outline)


def _remove_paragraph_outline_level(paragraph: ET.Element) -> None:
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        return
    outline = p_pr.find("w:outlineLvl", NS)
    if outline is not None:
        p_pr.remove(outline)


def _insert_ppr_child_before_late_properties(p_pr: ET.Element, child: ET.Element) -> None:
    late_property_names = {"divId", "cnfStyle", "rPr", "sectPr", "pPrChange"}
    for index, existing in enumerate(list(p_pr)):
        if _local_name(existing.tag) in late_property_names:
            p_pr.insert(index, child)
            return
    p_pr.append(child)


def _insert_bookmark_start(paragraph: ET.Element, *, bookmark_id: str, name: str) -> None:
    _remove_bookmark_markers(paragraph, bookmark_id=bookmark_id, name=name)
    marker = ET.Element(_qn("bookmarkStart"))
    marker.set(_qn("id"), bookmark_id)
    marker.set(_qn("name"), name)
    p_pr = paragraph.find("w:pPr", NS)
    insert_index = list(paragraph).index(p_pr) + 1 if p_pr is not None else 0
    paragraph.insert(insert_index, marker)


def _append_bookmark_end(paragraph: ET.Element, *, bookmark_id: str) -> None:
    for child in list(paragraph):
        if child.tag == _qn("bookmarkEnd") and _attr(child, "id") == bookmark_id:
            paragraph.remove(child)
    marker = ET.Element(_qn("bookmarkEnd"))
    marker.set(_qn("id"), bookmark_id)
    paragraph.append(marker)


def _remove_bookmark_markers(paragraph: ET.Element, *, bookmark_id: str, name: str | None = None) -> None:
    for child in list(paragraph):
        if child.tag == _qn("bookmarkStart") and (_attr(child, "id") == bookmark_id or (name and _attr(child, "name") == name)):
            paragraph.remove(child)
        elif child.tag == _qn("bookmarkEnd") and _attr(child, "id") == bookmark_id:
            paragraph.remove(child)


def _cover_title_text(paragraph: ET.Element) -> str | None:
    text = _element_text(paragraph).strip()
    compact = re.sub(r"\s+", "", text)
    if compact != text or len(compact) < 18 or len(compact) > 80:
        return None
    excluded_markers = (
        "毕业论文",
        "毕业设计",
        "GraduationThesis",
        "学院",
        "专业",
        "班级",
        "学号",
        "姓名",
        "教师",
        "导师",
    )
    if any(marker in compact for marker in excluded_markers):
        return None
    title_markers = ("系统", "设计", "实现", "研究", "平台", "应用", "管理")
    if not any(marker in compact for marker in title_markers):
        return None
    cjk_count = sum(1 for char in compact if "\u4e00" <= char <= "\u9fff")
    if cjk_count < max(8, int(len(compact) * 0.5)):
        return None
    return compact


def _paragraph_visible_text(paragraph: ET.Element) -> str:
    return "".join(node.text or "" for node in paragraph.findall(".//w:t", NS)).strip()


def _previous_paragraph_text_endswith_colon(scope: ET.Element, paragraph: ET.Element) -> bool:
    previous_text = ""
    for candidate in scope.findall(".//w:p", NS):
        if candidate is paragraph:
            return previous_text.rstrip().endswith(("：", ":"))
        text = _paragraph_visible_text(candidate)
        if text:
            previous_text = text
    return False


def _clear_paragraph_text(paragraph: ET.Element) -> None:
    for text_node in paragraph.findall(".//w:t", NS):
        text_node.text = ""


def _shrink_paragraph_font_size(paragraph: ET.Element, *, max_half_points: int) -> bool:
    changed = False
    for r_pr in _paragraph_run_properties(paragraph):
        for local_name in ("sz", "szCs"):
            node = r_pr.find(f"w:{local_name}", NS)
            current = _safe_int(_attr(node, "val")) if node is not None else None
            if node is None:
                node = ET.Element(_qn(local_name))
                r_pr.append(node)
            if current is None or current > max_half_points:
                node.set(_qn("val"), str(max_half_points))
                changed = True
    return changed


def _paragraph_run_properties(paragraph: ET.Element) -> list[ET.Element]:
    properties: list[ET.Element] = []
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    p_r_pr = p_pr.find("w:rPr", NS)
    if p_r_pr is None:
        p_r_pr = ET.Element(_qn("rPr"))
        p_pr.append(p_r_pr)
    properties.append(p_r_pr)
    for run in paragraph.findall("w:r", NS):
        r_pr = run.find("w:rPr", NS)
        if r_pr is None:
            r_pr = ET.Element(_qn("rPr"))
            run.insert(0, r_pr)
        properties.append(r_pr)
    return properties


def _ensure_section_title_page(sect_pr: ET.Element) -> bool:
    if sect_pr.find("w:titlePg", NS) is not None:
        return False
    before_title_page = {
        "headerReference",
        "footerReference",
        "footnotePr",
        "endnotePr",
        "type",
        "pgSz",
        "pgMar",
        "paperSrc",
        "pgBorders",
        "lnNumType",
        "pgNumType",
        "cols",
        "formProt",
        "vAlign",
        "noEndnote",
    }
    insert_at = 0
    for index, child in enumerate(list(sect_pr)):
        local_name = _local_name(child.tag)
        if local_name in before_title_page:
            insert_at = index + 1
            continue
        if local_name == "titlePg":
            return False
        break
    sect_pr.insert(insert_at, ET.Element(_qn("titlePg")))
    return True


def _remove_section_title_page(sect_pr: ET.Element) -> bool:
    title_pg = sect_pr.find("w:titlePg", NS)
    if title_pg is None:
        return False
    sect_pr.remove(title_pg)
    return True


def _element_text(element: ET.Element) -> str:
    return "".join(node.text or "" for node in element.findall(".//w:t", NS))


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _safe_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _ensure_ignorable_namespaces(root: ET.Element) -> list[str]:
    ignorable_attr = f"{{{MC_NS}}}Ignorable"
    value = root.attrib.get(ignorable_attr)
    if not value:
        return []
    prefixes = [prefix for prefix in value.split() if prefix]
    kept: list[str] = []
    for prefix in prefixes:
        if prefix in KNOWN_DOCUMENT_NAMESPACES:
            kept.append(prefix)
    if kept:
        root.set(ignorable_attr, " ".join(kept))
    else:
        root.attrib.pop(ignorable_attr, None)
    return kept


def _declare_ignorable_namespaces(xml: bytes, prefixes: list[str]) -> bytes:
    return _declare_namespaces(
        xml,
        prefixes,
        namespaces=KNOWN_DOCUMENT_NAMESPACES,
        root_local_name="document",
    )


def _declare_namespaces(
    xml: bytes,
    prefixes: list[str],
    *,
    namespaces: dict[str, str],
    root_local_name: str | None = None,
) -> bytes:
    if not prefixes:
        return xml
    text = xml.decode("utf-8")
    start = text.find(f"<w:{root_local_name}") if root_local_name else -1
    if start < 0:
        declaration_end = text.find("?>")
        search_from = declaration_end + 2 if declaration_end >= 0 else 0
        start = text.find("<", search_from)
    if start < 0:
        return xml
    end = text.find(">", start)
    if end < 0:
        return xml
    root_start = text[start:end]
    injections: list[str] = []
    for prefix in prefixes:
        uri = namespaces.get(prefix)
        if uri and f"xmlns:{prefix}=" not in root_start:
            injections.append(f' xmlns:{prefix}="{uri}"')
    if not injections:
        return xml
    return (text[:end] + "".join(injections) + text[end:]).encode("utf-8")


def _ignorable_prefixes(root: ET.Element) -> list[str]:
    value = root.attrib.get(f"{{{MC_NS}}}Ignorable")
    if not value:
        return []
    return [prefix for prefix in value.split() if prefix]


def _paragraph(text: str, *, style_id: str | None) -> ET.Element:
    p = ET.Element(_qn("p"))
    if style_id:
        p_pr = ET.SubElement(p, _qn("pPr"))
        p_style = ET.SubElement(p_pr, _qn("pStyle"))
        p_style.set(_qn("val"), style_id)
    r = ET.SubElement(p, _qn("r"))
    t = ET.SubElement(r, _qn("t"))
    if text.startswith(" ") or text.endswith(" "):
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text
    return p


def _set_paragraph_style(paragraph: ET.Element, style_id: str | None) -> None:
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        if not style_id:
            return
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    p_style = p_pr.find("w:pStyle", NS)
    if style_id:
        if p_style is None:
            p_style = ET.Element(_qn("pStyle"))
            p_pr.insert(0, p_style)
        p_style.set(_qn("val"), style_id)
    elif p_style is not None:
        p_pr.remove(p_style)


def _remove_relationship_bound_content(element: ET.Element) -> None:
    relationship_attrs = {
        f"{{{R_NS}}}embed",
        f"{{{R_NS}}}link",
        f"{{{R_NS}}}id",
    }
    for node in list(element.iter()):
        for attr_name in list(node.attrib):
            if attr_name in relationship_attrs:
                node.attrib.pop(attr_name, None)


def _merge_referenced_source_styles(
    template_styles_xml: bytes | None,
    source_styles_xml: bytes | None,
    referenced_style_ids: set[str],
) -> tuple[bytes | None, dict[str, object]]:
    summary: dict[str, object] = {
        "referenced_style_count": len(referenced_style_ids),
        "merged_style_count": 0,
        "merged_style_ids": [],
        "remaining_missing_style_ids": [],
        "source_styles_available": source_styles_xml is not None,
    }
    if not referenced_style_ids or source_styles_xml is None:
        return template_styles_xml, summary
    source_root = ET.fromstring(source_styles_xml)
    template_root = (
        ET.fromstring(template_styles_xml)
        if template_styles_xml is not None
        else ET.Element(f"{{{W_NS}}}styles")
    )
    existing = _style_ids_in_styles_root(template_root)
    source_styles = {
        style_id: style
        for style in source_root.findall("w:style", NS)
        if (style_id := _attr(style, "styleId"))
    }
    to_merge = set(referenced_style_ids) - existing
    merged: list[str] = []
    visiting: set[str] = set()
    for style_id in sorted(to_merge):
        if _append_style_with_dependencies(
            style_id,
            template_root,
            source_styles,
            existing,
            merged,
            visiting,
        ):
            existing.add(style_id)
    remaining = sorted(style_id for style_id in referenced_style_ids if style_id not in existing)
    summary.update(
        {
            "merged_style_count": len(merged),
            "merged_style_ids": merged,
            "remaining_missing_style_ids": remaining,
        }
    )
    if not merged and template_styles_xml is not None:
        return template_styles_xml, summary
    styles_xml = _declare_namespaces(
        ET.tostring(template_root, encoding="utf-8", xml_declaration=True),
        _ignorable_prefixes(template_root),
        namespaces=KNOWN_STYLE_NAMESPACES,
        root_local_name="styles",
    )
    return _with_standalone_xml_declaration(styles_xml), summary


def _append_style_with_dependencies(
    style_id: str,
    template_root: ET.Element,
    source_styles: dict[str, ET.Element],
    existing: set[str],
    merged: list[str],
    visiting: set[str],
) -> bool:
    if style_id in existing:
        return True
    if style_id in visiting:
        return False
    source_style = source_styles.get(style_id)
    if source_style is None:
        return False
    visiting.add(style_id)
    for dep in _style_dependencies(source_style):
        if dep not in existing and dep in source_styles:
            _append_style_with_dependencies(dep, template_root, source_styles, existing, merged, visiting)
    visiting.discard(style_id)
    if style_id not in existing:
        template_root.append(ET.fromstring(ET.tostring(source_style, encoding="utf-8")))
        existing.add(style_id)
        merged.append(style_id)
    return True


def _style_dependencies(style: ET.Element) -> set[str]:
    deps: set[str] = set()
    for child in ("basedOn", "next", "link"):
        value = _attr(style.find(f"w:{child}", NS), "val")
        if value:
            deps.add(value)
    return deps


def _style_ids_in_styles_root(root: ET.Element) -> set[str]:
    return {
        style_id
        for style in root.findall("w:style", NS)
        if (style_id := _attr(style, "styleId"))
    }


def _style_ids_in_elements(elements: list[ET.Element]) -> set[str]:
    style_tags = {
        f"{{{W_NS}}}pStyle",
        f"{{{W_NS}}}rStyle",
        f"{{{W_NS}}}tblStyle",
    }
    style_ids: set[str] = set()
    for element in elements:
        for node in element.iter():
            if node.tag in style_tags:
                value = _attr(node, "val")
                if value:
                    style_ids.add(value)
    return style_ids


class _SourceObjectFragments:
    def __init__(
        self,
        *,
        body_children: list[ET.Element],
        styles_xml: bytes | None,
        rel_targets: dict[str, str],
        rel_elements: dict[str, ET.Element],
        package_parts: dict[str, bytes],
        content_type_defaults: dict[str, str],
        content_type_overrides: dict[str, str],
    ) -> None:
        self.body_children = body_children
        self.styles_xml = styles_xml
        self.rel_targets = rel_targets
        self.rel_elements = rel_elements
        self.package_parts = package_parts
        self.content_type_defaults = content_type_defaults
        self.content_type_overrides = content_type_overrides
        self.used_relationship_ids: set[str] = set()
        self.rel_id_remap: dict[str, str] = {}

    @classmethod
    def from_docx(cls, docx_path: str | Path) -> "_SourceObjectFragments":
        path = Path(docx_path)
        if not path.is_file():
            return cls(
                body_children=[],
                styles_xml=None,
                rel_targets={},
                rel_elements={},
                package_parts={},
                content_type_defaults={},
                content_type_overrides={},
            )
        with zipfile.ZipFile(path, "r") as zf:
            document_xml = _read_xml(zf, "word/document.xml")
            root = ET.fromstring(document_xml)
            body = root.find("w:body", NS)
            body_children = [ET.fromstring(ET.tostring(child, encoding="utf-8")) for child in list(body)] if body is not None else []
            styles_xml = _read_xml(zf, "word/styles.xml", required=False)
            rel_targets, rel_elements = _read_document_relationships(zf)
            package_parts = _read_supported_object_parts(zf, rel_targets)
            defaults, overrides = _read_content_types(zf)
        return cls(
            body_children=body_children,
            styles_xml=styles_xml,
            rel_targets=rel_targets,
            rel_elements=rel_elements,
            package_parts=package_parts,
            content_type_defaults=defaults,
            content_type_overrides=overrides,
        )

    def elements_for_block(self, block: ContentBlock) -> list[ET.Element]:
        if block.metadata.get("caption_block") or block.block_type in {"figure_caption", "table_caption"}:
            return [_paragraph(block.text_preview, style_id=None)]
        child_index = block.metadata.get("body_child_index")
        try:
            child_index = int(child_index)
        except (TypeError, ValueError):
            child_index = None
        if child_index is None or child_index < 0 or child_index >= len(self.body_children):
            return []
        element = ET.fromstring(ET.tostring(self.body_children[child_index], encoding="utf-8"))
        self._copy_relationship_metadata(block, element)
        return [element]

    def paragraph_for_text_block(self, block: ContentBlock, *, style_id: str | None) -> ET.Element:
        element = self._element_by_body_child_index(block)
        if element is not None and element.tag == f"{{{W_NS}}}p":
            paragraph = ET.fromstring(ET.tostring(element, encoding="utf-8"))
            _remove_relationship_bound_content(paragraph)
            _set_paragraph_style(paragraph, style_id)
            return paragraph
        return _paragraph(block.text_preview, style_id=style_id)

    def _element_by_body_child_index(self, block: ContentBlock) -> ET.Element | None:
        child_index = block.metadata.get("body_child_index")
        try:
            child_index = int(child_index)
        except (TypeError, ValueError):
            return None
        if child_index < 0 or child_index >= len(self.body_children):
            return None
        return self.body_children[child_index]

    def _copy_relationship_metadata(self, block: ContentBlock, element: ET.Element) -> None:
        # Relationship IDs in copied source elements remain stable; the package
        # part bytes and relationship XML are copied at the document level, but
        # only for relationships that are actually referenced by migrated XML.
        # Analyzer metadata can be broader than the exact XML fragment (for
        # example a bound caption can carry the preceding drawing's media IDs),
        # so it must not be used as the copy boundary.
        # The hook intentionally does no logging of raw OOXML or media bytes.
        self.used_relationship_ids.update(_relationship_ids_in_element(element))

    def document_rels_xml(
        self,
        template_rels_xml: bytes | None = None,
        *,
        template_keep_rel_ids: set[str] | None = None,
    ) -> bytes | None:
        if template_rels_xml is None and not self.rel_elements:
            return None
        root = ET.Element(f"{{{REL_NS}}}Relationships")
        template_keep_rel_ids = set(template_keep_rel_ids or set())
        if template_rels_xml is not None:
            original_root = ET.fromstring(template_rels_xml)
            for rel in original_root.findall(f"{{{REL_NS}}}Relationship"):
                rel_id = rel.attrib.get("Id")
                target = _relationship_target_part("word/_rels/document.xml.rels", rel)
                if rel_id and (rel_id in template_keep_rel_ids or not _is_supported_object_part(target)):
                    root.append(ET.fromstring(ET.tostring(rel, encoding="utf-8")))
        existing_ids = {
            rel.attrib.get("Id")
            for rel in root.findall(f"{{{REL_NS}}}Relationship")
            if rel.attrib.get("Id")
        }
        for rel_id in sorted(self.used_relationship_ids):
            target = self.rel_targets.get(rel_id)
            rel_element = self.rel_elements.get(rel_id)
            if rel_element is None:
                continue
            if target not in self.package_parts and rel_element.attrib.get("TargetMode") != "External":
                continue
            rel = ET.fromstring(ET.tostring(rel_element, encoding="utf-8"))
            final_rel_id = self.rel_id_remap.get(rel_id, rel_id)
            rel.set("Id", final_rel_id)
            if final_rel_id in existing_ids:
                continue
            root.append(rel)
            existing_ids.add(final_rel_id)
        return _with_standalone_xml_declaration(ET.tostring(root, encoding="utf-8", xml_declaration=True))

    def content_types_xml(
        self,
        template_content_types_xml: bytes | None = None,
        *,
        final_package_parts: set[str] | None = None,
    ) -> bytes | None:
        if template_content_types_xml is None and not self.package_parts:
            return None
        final_package_parts = set(final_package_parts or set()) | self._used_package_parts()
        root = (
            ET.fromstring(template_content_types_xml)
            if template_content_types_xml is not None
            else ET.Element(f"{{{CONTENT_TYPES_NS}}}Types")
        )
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
        for part_name, item in list(overrides.items()):
            if _is_supported_object_part(part_name) and part_name not in final_package_parts:
                root.remove(item)
                overrides.pop(part_name, None)
        for part_name in self._used_package_parts():
            suffix = Path(part_name).suffix.lstrip(".").lower()
            if suffix and suffix not in defaults:
                item = ET.SubElement(root, f"{{{CONTENT_TYPES_NS}}}Default")
                item.set("Extension", suffix)
                item.set(
                    "ContentType",
                    self.content_type_defaults.get(suffix) or _default_content_type_for_extension(suffix),
                )
                defaults[suffix] = item
        for part_name, content_type in sorted(self.content_type_overrides.items()):
            if part_name not in self._used_package_parts() or part_name in overrides:
                continue
            item = ET.SubElement(root, f"{{{CONTENT_TYPES_NS}}}Override")
            item.set("PartName", "/" + part_name.lstrip("/"))
            item.set("ContentType", content_type)
            overrides[part_name] = item
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    def _used_package_parts(self) -> set[str]:
        return {
            target
            for rel_id, target in self.rel_targets.items()
            if rel_id in self.used_relationship_ids and target in self.package_parts
        }


def _relationship_ids_in_element(element: ET.Element) -> set[str]:
    ids: set[str] = set()
    relationship_attrs = {
        f"{{{R_NS}}}embed",
        f"{{{R_NS}}}link",
        f"{{{R_NS}}}id",
    }
    for node in element.iter():
        for attr_name, attr_value in node.attrib.items():
            if attr_name in relationship_attrs and attr_value:
                ids.add(attr_value)
    return ids


def _relationship_ids_in_elements(elements: list[ET.Element]) -> set[str]:
    ids: set[str] = set()
    for element in elements:
        ids.update(_relationship_ids_in_element(element))
    return ids


def _remap_relationship_ids_in_elements(elements: list[ET.Element], remap: dict[str, str]) -> None:
    if not remap:
        return
    relationship_attrs = {
        f"{{{R_NS}}}embed",
        f"{{{R_NS}}}link",
        f"{{{R_NS}}}id",
    }
    for element in elements:
        for node in element.iter():
            for attr_name in relationship_attrs:
                attr_value = node.attrib.get(attr_name)
                if attr_value in remap:
                    node.set(attr_name, remap[attr_value])


def _relationship_ids_from_rels_xml(rels_xml: bytes | None) -> set[str]:
    if not rels_xml:
        return set()
    root = ET.fromstring(rels_xml)
    return {
        rel_id
        for rel in root.findall(f"{{{REL_NS}}}Relationship")
        if (rel_id := rel.attrib.get("Id"))
    }


def _next_relationship_id(existing_ids: set[str]) -> str:
    highest = 0
    for rel_id in existing_ids:
        if rel_id.startswith("rId") and rel_id[3:].isdigit():
            highest = max(highest, int(rel_id[3:]))
    candidate_index = highest + 1
    while True:
        candidate = f"rId{candidate_index}"
        if candidate not in existing_ids:
            return candidate
        candidate_index += 1


def _template_preserved_relationship_ids(document_xml: bytes) -> set[str]:
    root = ET.fromstring(document_xml)
    body = root.find("w:body", NS)
    if body is None:
        return set()
    preserved: set[str] = set()
    for child in list(body):
        if child.tag == f"{{{W_NS}}}sectPr":
            preserved.update(_relationship_ids_in_element(child))
            continue
        nested = child.find("w:pPr/w:sectPr", NS)
        if nested is not None:
            preserved.update(_relationship_ids_in_element(nested))
    return preserved


def _template_supported_parts_to_keep(
    zf: zipfile.ZipFile,
    template_rels_xml: bytes | None,
    template_keep_rel_ids: set[str],
) -> set[str]:
    del template_rels_xml
    rel_entries: list[tuple[str, str | None, str | None, str | None]] = []
    names = set(zf.namelist())
    for rels_name in names:
        if not rels_name.endswith(".rels"):
            continue
        try:
            root = ET.fromstring(zf.read(rels_name))
        except (KeyError, ET.ParseError):
            continue
        owner = _owner_part_for_rels_name(rels_name)
        for rel in root.findall(f"{{{REL_NS}}}Relationship"):
            if rel.attrib.get("TargetMode") == "External":
                continue
            target = _relationship_target_part(rels_name, rel)
            rel_entries.append((rels_name, owner, rel.attrib.get("Id"), target))

    keep: set[str] = set()
    changed = True
    while changed:
        changed = False
        for rels_name, owner, rel_id, target in rel_entries:
            if not _is_supported_object_part(target):
                continue
            if rels_name == "word/_rels/document.xml.rels":
                should_keep = rel_id in template_keep_rel_ids
            else:
                should_keep = bool(owner) and (not _is_supported_object_part(owner) or owner in keep)
            if should_keep and target not in keep:
                keep.add(target)
                changed = True

    for part_name in list(keep):
        rels_name = _sidecar_rels_name(part_name)
        if rels_name in names:
            keep.add(rels_name)
    return keep


def _relationship_target_part(rels_name: str, rel: ET.Element) -> str | None:
    target = rel.attrib.get("Target")
    if not target or rel.attrib.get("TargetMode") == "External":
        return None
    return _normalize_relationship_target(rels_name, target)


def _owner_part_for_rels_name(rels_name: str) -> str | None:
    name = rels_name.replace("\\", "/")
    if name == "_rels/.rels":
        return ""
    if "/_rels/" not in name or not name.endswith(".rels"):
        return None
    prefix, rel_file = name.rsplit("/_rels/", 1)
    owner_file = rel_file[:-5]
    if not owner_file:
        return None
    return posixpath.normpath(posixpath.join(prefix, owner_file))


def _sidecar_rels_name(part_name: str) -> str:
    normalized = part_name.replace("\\", "/").lstrip("/")
    return posixpath.join(posixpath.dirname(normalized), "_rels", posixpath.basename(normalized) + ".rels")


def _normalize_relationship_target(rels_name: str, target: str) -> str:
    target = target.replace("\\", "/")
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    owner = _owner_part_for_rels_name(rels_name)
    base_dir = posixpath.dirname(owner) if owner else ""
    return posixpath.normpath(posixpath.join(base_dir, target))


def _is_supported_object_part(part_name: str | None) -> bool:
    if not part_name:
        return False
    normalized = part_name.replace("\\", "/").lstrip("/")
    supported_prefixes = ("word/media/", "word/embeddings/", "word/charts/", "word/diagrams/")
    return normalized.startswith(supported_prefixes)


def _with_standalone_xml_declaration(xml: bytes | None) -> bytes | None:
    if xml is None:
        return None
    text = xml.decode("utf-8")
    if text.startswith("<?xml"):
        end = text.find("?>")
        if end >= 0:
            text = text[end + 2 :].lstrip("\r\n")
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n' + text).encode("utf-8")


def _content_types_xml_default_namespace(xml: bytes | None) -> bytes | None:
    if xml is None:
        return None
    text = xml.decode("utf-8")
    prefix_match = re.search(
        r"<(?P<prefix>[A-Za-z_][\w.-]*):Types\b[^>]*xmlns:(?P=prefix)=[\"']"
        + re.escape(CONTENT_TYPES_NS)
        + r"[\"']",
        text,
    )
    if not prefix_match:
        return xml
    prefix = prefix_match.group("prefix")
    text = re.sub(
        r"<" + re.escape(prefix) + r":Types\b([^>]*)\sxmlns:" + re.escape(prefix) + r"=[\"']"
        + re.escape(CONTENT_TYPES_NS)
        + r"[\"']([^>]*)>",
        lambda m: f'<Types xmlns="{CONTENT_TYPES_NS}"{m.group(1)}{m.group(2)}>',
        text,
        count=1,
    )
    text = text.replace(f"<{prefix}:Default", "<Default")
    text = text.replace(f"</{prefix}:Default>", "</Default>")
    text = text.replace(f"<{prefix}:Override", "<Override")
    text = text.replace(f"</{prefix}:Override>", "</Override>")
    text = text.replace(f"</{prefix}:Types>", "</Types>")
    return text.encode("utf-8")


def _settings_xml_with_update_fields(settings_xml: bytes | None) -> bytes:
    if settings_xml is not None:
        root = ET.fromstring(settings_xml)
        ignorable_prefixes = _ensure_ignorable_namespaces(root)
    else:
        root = ET.Element(_qn("settings"))
        ignorable_prefixes = []
    update_fields = root.find("w:updateFields", NS)
    if update_fields is None:
        update_fields = ET.Element(_qn("updateFields"))
        _insert_settings_child(root, update_fields)
    update_fields.set(_qn("val"), "true")
    xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    xml = _declare_namespaces(
        xml,
        ignorable_prefixes,
        namespaces=KNOWN_DOCUMENT_NAMESPACES,
        root_local_name="settings",
    )
    return _with_standalone_xml_declaration(xml) or b""


def _insert_settings_child(settings_root: ET.Element, child: ET.Element) -> None:
    order = {
        "writeProtection": 10,
        "view": 20,
        "zoom": 30,
        "removePersonalInformation": 40,
        "removeDateAndTime": 50,
        "doNotDisplayPageBoundaries": 60,
        "displayBackgroundShape": 70,
        "printPostScriptOverText": 80,
        "printFractionalCharacterWidth": 90,
        "printFormsData": 100,
        "embedTrueTypeFonts": 110,
        "embedSystemFonts": 120,
        "saveSubsetFonts": 130,
        "saveFormsData": 140,
        "mirrorMargins": 150,
        "alignBordersAndEdges": 160,
        "bordersDoNotSurroundHeader": 170,
        "bordersDoNotSurroundFooter": 180,
        "gutterAtTop": 190,
        "hideSpellingErrors": 200,
        "hideGrammaticalErrors": 210,
        "activeWritingStyle": 220,
        "proofState": 230,
        "formsDesign": 240,
        "attachedTemplate": 250,
        "linkStyles": 260,
        "stylePaneFormatFilter": 270,
        "stylePaneSortMethod": 280,
        "documentType": 290,
        "mailMerge": 300,
        "revisionView": 310,
        "trackRevisions": 320,
        "doNotTrackMoves": 330,
        "doNotTrackFormatting": 340,
        "documentProtection": 350,
        "autoFormatOverride": 360,
        "styleLockTheme": 370,
        "styleLockQFSet": 380,
        "defaultTabStop": 390,
        "autoHyphenation": 400,
        "consecutiveHyphenLimit": 410,
        "hyphenationZone": 420,
        "doNotHyphenateCaps": 430,
        "showEnvelope": 440,
        "summaryLength": 450,
        "clickAndTypeStyle": 460,
        "defaultTableStyle": 470,
        "evenAndOddHeaders": 480,
        "bookFoldRevPrinting": 490,
        "bookFoldPrinting": 500,
        "bookFoldPrintingSheets": 510,
        "drawingGridHorizontalSpacing": 520,
        "drawingGridVerticalSpacing": 530,
        "displayHorizontalDrawingGridEvery": 540,
        "displayVerticalDrawingGridEvery": 550,
        "doNotUseMarginsForDrawingGridOrigin": 560,
        "drawingGridHorizontalOrigin": 570,
        "drawingGridVerticalOrigin": 580,
        "doNotShadeFormData": 590,
        "noPunctuationKerning": 600,
        "characterSpacingControl": 610,
        "printTwoOnOne": 620,
        "strictFirstAndLastChars": 630,
        "noLineBreaksAfter": 640,
        "noLineBreaksBefore": 650,
        "savePreviewPicture": 660,
        "doNotValidateAgainstSchema": 670,
        "saveInvalidXml": 680,
        "ignoreMixedContent": 690,
        "alwaysShowPlaceholderText": 700,
        "doNotDemarcateInvalidXml": 710,
        "saveXmlDataOnly": 720,
        "useXSLTWhenSaving": 730,
        "saveThroughXslt": 740,
        "showXMLTags": 750,
        "alwaysMergeEmptyNamespace": 760,
        "updateFields": 770,
        "hdrShapeDefaults": 780,
        "footnotePr": 790,
        "endnotePr": 800,
        "compat": 810,
        "docVars": 820,
        "rsids": 830,
        "mathPr": 840,
        "uiCompat97To2003": 850,
        "attachedSchema": 860,
        "themeFontLang": 870,
        "clrSchemeMapping": 880,
        "doNotIncludeSubdocsInStats": 890,
        "doNotAutoCompressPictures": 900,
        "forceUpgrade": 910,
        "captions": 920,
        "readModeInkLockDown": 930,
        "smartTagType": 940,
        "schemaLibrary": 950,
        "shapeDefaults": 960,
        "doNotEmbedSmartTags": 970,
        "decimalSymbol": 980,
        "listSeparator": 990,
    }
    child_order = order.get(_local_name(child.tag), 10_000)
    insert_at = len(list(settings_root))
    for index, existing in enumerate(list(settings_root)):
        if order.get(_local_name(existing.tag), 10_000) > child_order:
            insert_at = index
            break
    settings_root.insert(insert_at, child)


def _read_document_relationships(zf: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, ET.Element]]:
    try:
        rels_xml = zf.read("word/_rels/document.xml.rels")
    except KeyError:
        return {}, {}
    root = ET.fromstring(rels_xml)
    rel_targets: dict[str, str] = {}
    rel_elements: dict[str, ET.Element] = {}
    for rel in root.findall(f"{{{REL_NS}}}Relationship"):
        rel_id = rel.attrib.get("Id")
        target = rel.attrib.get("Target")
        if not rel_id or not target:
            continue
        rel_targets[rel_id] = _normalize_word_part(target)
        rel_elements[rel_id] = rel
    return rel_targets, rel_elements


def _read_supported_object_parts(zf: zipfile.ZipFile, rel_targets: dict[str, str]) -> dict[str, bytes]:
    supported_prefixes = ("word/media/", "word/embeddings/", "word/charts/", "word/diagrams/")
    candidates = {part for part in rel_targets.values() if part.startswith(supported_prefixes)}
    parts: dict[str, bytes] = {}
    for name in candidates:
        try:
            parts[name] = zf.read(name)
        except KeyError:
            continue
    return parts


def _read_content_types(zf: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, str]]:
    try:
        xml = zf.read("[Content_Types].xml")
    except KeyError:
        return {}, {}
    root = ET.fromstring(xml)
    defaults: dict[str, str] = {}
    overrides: dict[str, str] = {}
    for item in root.findall(f"{{{CONTENT_TYPES_NS}}}Default"):
        extension = item.attrib.get("Extension")
        content_type = item.attrib.get("ContentType")
        if extension and content_type:
            defaults[extension.lower()] = content_type
    for item in root.findall(f"{{{CONTENT_TYPES_NS}}}Override"):
        part_name = item.attrib.get("PartName")
        content_type = item.attrib.get("ContentType")
        if part_name and content_type:
            overrides[part_name.lstrip("/")] = content_type
    return defaults, overrides


def _normalize_word_part(target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    if target.startswith("word/"):
        return target
    return "word/" + target.lstrip("/")


def _default_content_type_for_extension(extension: str) -> str:
    mapping = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "gif": "image/gif",
        "bmp": "image/bmp",
        "emf": "image/x-emf",
        "wmf": "image/x-wmf",
        "rels": "application/vnd.openxmlformats-package.relationships+xml",
        "xml": "application/xml",
    }
    return mapping.get(extension.lower(), "application/octet-stream")


def _step(
    action: MigrationAction,
    status: str,
    message: str,
    *,
    block: ContentBlock | None = None,
    slot: TemplateSlot | None = None,
    output_index: int | None = None,
    metadata_extra: dict[str, object] | None = None,
) -> RebuildStepResult:
    metadata = {
        "block_type": block.block_type if block else None,
        "slot_type": slot.slot_type if slot else None,
        "review_status": action.review_status,
        "risk_level": action.risk_level,
        "migration_tier": action.metadata.get("migration_tier") or (block.metadata.get("migration_tier") if block else None),
        "migration_policy": action.metadata.get("migration_policy") or (block.metadata.get("migration_policy") if block else None),
        "source_position_id": action.metadata.get("source_position_id") or (block.source_position_id if block else None),
    }
    metadata.update(metadata_extra or {})
    return RebuildStepResult(
        action_id=action.action_id,
        source_block_id=action.source_block_id,
        target_slot_id=action.target_slot_id,
        status=status,
        message=message,
        output_position_id=f"rebuilt:{output_index:06d}" if output_index is not None else None,
        metadata=metadata,
    ).validated()


def _qn(local: str) -> str:
    return f"{{{W_NS}}}{local}"


def _sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
