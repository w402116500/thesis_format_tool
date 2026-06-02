"""Phase111 deterministic DOCX renderer MVP.

The renderer consumes a validated normalized Markdown package and a template
profile.  It keeps the front matter donor as the package base, then appends
generated abstract, TOC, body chapters and references using direct OOXML.  The
MVP focuses on page/section boundaries and Word TOC field correctness; richer
object rendering is reserved for A6.
"""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from .package import Phase111PackageValidator
from .schemas import PHASE111_RENDER_RESULT_SCHEMA_VERSION, Phase111Manifest
from .section_donor import Phase111SectionDonorApplier

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
EMU_PER_INCH = 914400
CONTENT_WIDTH_EMU = int(5.95 * EMU_PER_INCH)
MAX_IMAGE_HEIGHT_EMU = int(5.6 * EMU_PER_INCH)
DEFAULT_TOC_INDENT_STEP_DXA = 280

NSMAP = {
    "w": W_NS,
    "r": R_NS,
    "a": A_NS,
    "wp": WP_NS,
    "pic": PIC_NS,
    "m": M_NS,
    "rel": REL_NS,
    "ct": CT_NS,
}


@dataclass(frozen=True)
class Phase111RendererOptions:
    validate_package: bool = True
    include_placeholder_text: bool = True


class Phase111Renderer:
    """Render Phase111 normalized Markdown into a DOCX artifact."""

    _style_context: dict[str, dict[str, Any]] = {}
    _toc_style_profile: dict[str, Any] = {}
    _table_style_profile: dict[str, Any] = {}

    def render(
        self,
        *,
        package_dir: str | Path,
        template_profile_json: str | Path,
        output_docx: str | Path,
        options: Phase111RendererOptions | None = None,
    ) -> dict[str, Any]:
        options = options or Phase111RendererOptions()
        package_root = Path(package_dir)
        profile_path = Path(template_profile_json)
        output = Path(output_docx)
        output.parent.mkdir(parents=True, exist_ok=True)
        if options.validate_package:
            validation = Phase111PackageValidator().validate(package_root, require_audit_artifacts=False)
            if validation.status == "FAIL":
                raise ValueError(f"Phase111 package validation failed: {validation.summary}")

        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        manifest = Phase111Manifest.read_json(package_root / "manifest.json")
        self._style_context = self._style_context_from_profile(profile)
        self._toc_style_profile = profile.get("toc_style_profile") if isinstance(profile.get("toc_style_profile"), dict) else {}
        self._table_style_profile = profile.get("table_style_profile") if isinstance(profile.get("table_style_profile"), dict) else {}
        self._toc_visual_indent_fallback_count = 0
        self._toc_style_visual_indent_fallback_count = 0
        render_context = self._prepare_render_context(package_root)
        render_context["reference_policy"] = {
            "enable_reference_bookmarks": bool(manifest.reference_policy.enable_reference_bookmarks),
            "enable_inline_ref_fields": bool(manifest.reference_policy.enable_inline_ref_fields),
        }
        toc_targets = self._build_toc_targets(manifest, package_root)
        render_context["toc_targets"] = toc_targets
        render_context["toc_hierarchy_source"] = "normalized_markdown_heading_levels+heading_number_semantic_guard"
        render_context["toc_hierarchy_adjustment_count"] = sum(
            1
            for target in toc_targets
            if int(target.get("markdown_level") or target.get("level") or 1) != int(target.get("level") or 1)
        )
        boundary_policy = self._boundary_policy_from_manifest(manifest)
        render_context["boundary_policy"] = boundary_policy
        front_docx = Path(str((profile.get("front_template") or {}).get("path") or ""))
        if not front_docx.is_file():
            raise FileNotFoundError(f"front_matter_template.docx not found: {front_docx}")

        with zipfile.ZipFile(front_docx, "r") as zf:
            entries = {name: zf.read(name) for name in zf.namelist()}
        root = etree.fromstring(entries["word/document.xml"])
        body = root.find(".//w:body", namespaces=NSMAP)
        if body is None:
            raise ValueError("front template is missing w:body")
        tail_section, section_donor_result = self._extract_tail_section(body, profile, entries)

        # Remove final body-level sectPr while preserving all front matter
        # paragraphs/tables before it.
        for child in list(body):
            if etree.QName(child).localname == "sectPr":
                body.remove(child)

        self._append_markdown_section(
            body,
            package_root / manifest.abstract_cn_file,
            render_context,
            section_role="abstract",
            heading_level_offset=0,
            page_break_before_keywords=True,
            page_break_before_first_heading=self._boundary_enabled(boundary_policy["front_matter"]),
        )
        self._append_markdown_section(
            body,
            package_root / manifest.abstract_en_file,
            render_context,
            section_role="abstract",
            heading_level_offset=0,
            page_break_before_keywords=True,
            page_break_before_first_heading=self._boundary_enabled(boundary_policy["after_cn_abstract"]),
            spacer_paragraphs_before_first_heading=12,
        )
        self._append_boundary(body, boundary_policy["after_en_abstract"])
        self._append_toc(body, manifest, package_root, render_context)
        chapter_files_all = [name for name in manifest.chapter_order if name != manifest.reference_file]
        leading_non_body_files: list[str] = []
        chapter_files = self._body_chapter_files(package_root, chapter_files_all, leading_non_body_files)
        if leading_non_body_files:
            render_context["leading_non_body_files_skipped"] = leading_non_body_files
        self._append_body_boundary(body, boundary_policy["body_start_break"], tail_section)

        for index, rel in enumerate(chapter_files):
            if index > 0:
                self._append_boundary(body, boundary_policy["between_chapters"])
            self._append_markdown_section(body, package_root / rel, render_context, heading_level_offset=0)
        if chapter_files:
            self._append_boundary(body, boundary_policy["reference_start_break"])
        self._append_markdown_section(
            body,
            package_root / manifest.reference_file,
            render_context,
            heading_level_offset=0,
            section_role="reference",
        )
        self._append_tail_section(body, tail_section)

        entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
        entries["word/settings.xml"] = self._ensure_update_fields(entries.get("word/settings.xml"))
        if entries.get("word/styles.xml"):
            entries["word/styles.xml"] = self._ensure_toc_style_visual_indents(entries["word/styles.xml"])
        self._merge_render_context_package_parts(entries, render_context)
        content_override_result = self._apply_content_overrides(entries, profile)
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries.items():
                zf.writestr(name, data)

        result = {
            "schema_version": PHASE111_RENDER_RESULT_SCHEMA_VERSION,
            "status": "PASS",
            "package_dir": str(package_root),
            "template_profile_json": str(profile_path),
            "formatted_docx": str(output),
            "summary": {
                "chapter_count": len(chapter_files),
                "toc_field_inserted": True,
                "update_fields_on_open": True,
                "front_template_used": str(front_docx),
                "body_section_donor_applied": bool(tail_section is not None),
                "body_section_donor_status": section_donor_result.get("status"),
                "body_section_donor_summary": section_donor_result.get("summary", {}),
                "content_override_status": content_override_result.get("status"),
                "content_override_applied_count": content_override_result.get("applied_count", 0),
                "front_matter_boundary_policy": boundary_policy["front_matter"],
                "after_cn_abstract_boundary_policy": boundary_policy["after_cn_abstract"],
                "after_en_abstract_boundary_policy": boundary_policy["after_en_abstract"],
                "body_start_break_policy": boundary_policy["body_start_break"],
                "between_chapters_boundary_policy": boundary_policy["between_chapters"],
                "reference_start_break_policy": boundary_policy["reference_start_break"],
                "toc_static_entry_count": render_context.get("toc_static_entry_count", 0),
                "toc_static_pageref_count": render_context.get("toc_static_pageref_count", 0),
                "toc_bookmark_target_count": render_context.get("toc_bookmark_target_count", 0),
                "toc_hierarchy_source": render_context.get("toc_hierarchy_source", "normalized_markdown_heading_levels"),
                "toc_hierarchy_adjustment_count": render_context.get("toc_hierarchy_adjustment_count", 0),
                "toc_visual_indent_fallback_count": self._toc_visual_indent_fallback_count,
                "toc_style_visual_indent_fallback_count": self._toc_style_visual_indent_fallback_count,
                "heading_hierarchy_adjustment_count": render_context.get("heading_hierarchy_adjustment_count", 0),
                "leading_non_body_file_count": len(leading_non_body_files),
                "leading_non_body_files_skipped": leading_non_body_files,
                "table_count": render_context["rendered_counts"]["tables"],
                "table_caption_count": render_context["rendered_counts"].get("table_captions", 0),
                "image_count": render_context["rendered_counts"]["images"],
                "figure_caption_count": render_context["rendered_counts"].get("figure_captions", 0),
                "equation_count": render_context["rendered_counts"]["equations"],
                "equation_placeholder_count": render_context["rendered_counts"].get("equation_placeholders", 0),
                "reference_item_count": render_context["rendered_counts"].get("references", 0),
                "reference_bookmark_count": render_context["rendered_counts"].get("reference_bookmarks", 0),
                "inline_citation_ref_field_count": render_context["rendered_counts"].get("inline_citation_ref_fields", 0),
                "inline_citation_superscript_count": render_context["rendered_counts"].get("inline_citation_superscripts", 0),
                "template_style_roles_applied": sorted(self._style_context.keys()),
            },
        }
        (output.parent / "render_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _boundary_policy_from_manifest(self, manifest: Phase111Manifest) -> dict[str, str]:
        """Return the render-time pagination policy consumed by the renderer.

        Phase111 repair plans write formatting-only policy fields.  The renderer
        must consume those fields directly so QA/repair evidence can change
        boundaries without touching thesis content.
        """

        return {
            "front_matter": self._normalize_boundary_policy(manifest.pagination_policy.front_matter),
            "after_cn_abstract": self._normalize_boundary_policy(manifest.pagination_policy.after_cn_abstract),
            "after_en_abstract": self._normalize_boundary_policy(manifest.pagination_policy.after_en_abstract),
            "body_start_break": self._normalize_boundary_policy(manifest.section_policy.body.start_break),
            "between_chapters": self._normalize_boundary_policy(manifest.pagination_policy.between_chapters),
            "reference_start_break": self._normalize_boundary_policy(manifest.reference_policy.start_break),
        }

    def _normalize_boundary_policy(self, value: Any) -> str:
        text = str(value or "").strip()
        return text or "none"

    def _boundary_enabled(self, value: Any) -> bool:
        normalized = self._normalize_boundary_policy(value).lower()
        return normalized not in {"none", "continuous", "false", "0", "skip", "disabled"}

    def _append_boundary(self, body: Any, policy: Any) -> bool:
        if not self._boundary_enabled(policy):
            return False
        self._append_page_break(body)
        return True

    def _append_body_boundary(self, body: Any, policy: Any, sect_pr: Any | None) -> bool:
        if not self._boundary_enabled(policy):
            return False
        normalized = self._normalize_boundary_policy(policy).lower()
        if normalized.startswith("section_break"):
            self._append_section_break(body, sect_pr)
        else:
            self._append_page_break(body)
        return True

    def _append_markdown_section(
        self,
        body: Any,
        md_path: Path,
        render_context: dict[str, Any],
        *,
        section_role: str = "body",
        heading_level_offset: int = 0,
        page_break_before_keywords: bool = False,
        page_break_before_first_heading: bool = False,
        spacer_paragraphs_before_first_heading: int = 0,
    ) -> None:
        if not md_path.is_file():
            return
        lines = md_path.read_text(encoding="utf-8").splitlines()
        paragraph_buffer: list[str] = []
        first_heading_seen = False

        def flush_paragraph() -> None:
            if not paragraph_buffer:
                return
            text = " ".join(part.strip() for part in paragraph_buffer if part.strip()).strip()
            paragraph_buffer.clear()
            if text:
                role = "abstract_body" if section_role == "abstract" else "reference_entry" if section_role == "reference" else "body"
                if page_break_before_keywords and self._is_keyword_paragraph(text):
                    body.append(self._paragraph(text, role="keywords", page_break_before=True))
                    return
                if role == "reference_entry":
                    body.append(self._reference_entry_paragraph(text, render_context=render_context))
                    return
                body.append(self._paragraph_with_citations(text, role=role, render_context=render_context))

        for line_index, raw_line in enumerate(lines):
            line = raw_line.rstrip()
            if not line.strip():
                flush_paragraph()
                continue
            if self._line_is_table_caption_before_table(lines, line_index, render_context):
                paragraph_buffer.clear()
                continue
            if self._line_is_caption_before_image(lines, line_index, render_context):
                paragraph_buffer.clear()
                continue
            heading = re.match(r"^(#{1,6})\s+(.+)$", line)
            if heading:
                flush_paragraph()
                markdown_level = min(len(heading.group(1)) + heading_level_offset, 6)
                raw_heading_text = heading.group(2).strip()
                level = self._toc_semantic_level(raw_heading_text, markdown_level=markdown_level)
                if level != markdown_level:
                    render_context["heading_hierarchy_adjustment_count"] = int(
                        render_context.get("heading_hierarchy_adjustment_count", 0) or 0
                    ) + 1
                text = self._heading_display_text(raw_heading_text, level)
                page_break_before = page_break_before_first_heading and not first_heading_seen
                if page_break_before:
                    for _ in range(max(0, spacer_paragraphs_before_first_heading)):
                        body.append(self._empty_spacer_paragraph())
                first_heading_seen = True
                role = "reference_title" if section_role == "reference" and self._is_reference_heading(text) else self._heading_role(level)
                paragraph = self._paragraph(
                    text,
                    style_id=self._style_id_for_role(role) or f"Heading{min(level, 3)}",
                    outline_level=level - 1,
                    role=role,
                    page_break_before=page_break_before,
                )
                self._attach_toc_bookmark_if_target(paragraph, text=text, level=level, render_context=render_context)
                body.append(paragraph)
                continue
            table = re.match(r"^\[\[TABLE:([A-Za-z0-9_.-]+)\]\]$", line.strip())
            if table:
                flush_paragraph()
                table_id = table.group(1)
                table_payload = render_context["tables"].get(table_id)
                if table_payload:
                    caption = self._table_caption_for(table_payload, table_id, render_context, lines=lines, index=line_index)
                    if caption:
                        body.append(self._table_caption_paragraph(caption))
                        render_context["rendered_counts"]["table_captions"] += 1
                    body.append(self._table(table_payload.get("rows") or [], table_id=table_id, table_payload=table_payload, render_context=render_context))
                    render_context["rendered_counts"]["tables"] += 1
                else:
                    body.append(self._paragraph(f"（表格占位：{table_id}）"))
                continue
            equation = re.match(r"^\[\[EQUATION:([A-Za-z0-9_.-]+)\]\]$", line.strip())
            if equation:
                flush_paragraph()
                if self._append_equation(body, equation.group(1), render_context):
                    render_context["rendered_counts"]["equations"] += 1
                else:
                    body.append(self._paragraph(f"（公式占位：{equation.group(1)}）", role="body"))
                    render_context["rendered_counts"]["equation_placeholders"] += 1
                continue
            image = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)$", line.strip())
            if image:
                flush_paragraph()
                figure = self._figure_for_markdown_image(render_context, alt=image.group(1), path=image.group(2))
                image_path = str(figure.get("path") or image.group(2))
                rel_id = self._register_image(render_context, image_path)
                if rel_id:
                    caption = str(figure.get("caption") or image.group(1) or "").strip()
                    keep_with_caption = bool(figure.get("keep_with_caption", True))
                    body.append(
                        self._image_paragraph(
                            rel_id,
                            image.group(1) or Path(image_path).stem,
                            render_context,
                            keep_with_next=bool(caption and keep_with_caption),
                        )
                    )
                    if caption:
                        body.append(self._figure_caption_paragraph(caption, keep_with_previous=keep_with_caption))
                        render_context.setdefault("rendered_figure_captions", set()).add(self._compact_text(caption))
                        render_context["rendered_counts"]["figure_captions"] += 1
                    render_context["rendered_counts"]["images"] += 1
                else:
                    body.append(self._paragraph(f"（图片占位：{image_path}）", role="body"))
                continue
            if self._should_skip_rendered_figure_caption(line, render_context):
                flush_paragraph()
                continue
            paragraph_buffer.append(line)
        flush_paragraph()

    def _append_toc(self, body: Any, manifest: Phase111Manifest, package_root: Path, render_context: dict[str, Any]) -> None:
        toc_title = str((self._toc_style_profile or {}).get("title") or manifest.toc.title or "目  录")
        body.append(self._paragraph(toc_title, role="toc_title"))
        p = self._w("p")
        p.append(self._field_char("begin", dirty=True))
        instr_run = self._w("r")
        instr = self._w("instrText")
        instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        instr.text = f' TOC \\o "{manifest.toc.levels}" \\h \\z \\u '
        instr_run.append(instr)
        p.append(instr_run)
        p.append(self._field_char("separate"))
        body.append(p)
        fallback_paragraphs: list[Any] = []
        # Deterministic visible fallback: LibreOffice/Word field refresh can be
        # unavailable or may not materialize TOC result text in headless export.
        # Keep the real TOC field for Word users, but put the static visible
        # fallback inside the TOC field result.  When Word refreshes the TOC it
        # replaces this result instead of exporting a second directory.
        # The visible fallback must not copy source static TOC page numbers:
        # those numbers are stale after re-pagination.  Instead, generate
        # entries from the normalized Markdown headings and use PAGEREF fields
        # targeting bookmarks that are inserted when the headings are rendered.
        toc_targets = render_context.get("toc_targets") if isinstance(render_context.get("toc_targets"), list) else []
        if toc_targets:
            for target in toc_targets:
                fallback_paragraphs.append(self._toc_field_entry_paragraph(target))
            render_context["toc_static_entry_count"] = len(toc_targets)
            render_context["toc_static_pageref_count"] = len(toc_targets)
        else:
            evidence_entries = self._toc_entries_from_evidence(package_root / "toc_source_evidence.md")
            if evidence_entries:
                for entry in evidence_entries:
                    fallback_paragraphs.append(self._toc_entry_paragraph(entry))
                render_context["toc_static_entry_count"] = len(evidence_entries)
                render_context["toc_static_pageref_count"] = 0
            else:
                for rel in manifest.chapter_order:
                    if rel == manifest.reference_file:
                        continue
                    title = self._toc_title_from_markdown(package_root / rel, rel)
                    if title:
                        fallback_paragraphs.append(self._toc_entry_paragraph(title))
                fallback_paragraphs.append(self._toc_entry_paragraph("参考文献"))
                render_context["toc_static_entry_count"] = max(len(manifest.chapter_order), 1)
                render_context["toc_static_pageref_count"] = 0
        if fallback_paragraphs:
            fallback_paragraphs[-1].append(self._field_char("end"))
            for paragraph in fallback_paragraphs:
                body.append(paragraph)
        else:
            p.append(self._field_char("end"))

    def _build_toc_targets(self, manifest: Phase111Manifest, package_root: Path) -> list[dict[str, Any]]:
        max_level = self._toc_max_level(manifest.toc.levels)
        targets: list[dict[str, Any]] = []
        chapter_files_all = [name for name in manifest.chapter_order if name != manifest.reference_file]
        leading_non_body_files: list[str] = []
        ordered_files = self._body_chapter_files(package_root, chapter_files_all, leading_non_body_files)
        if manifest.reference_file in manifest.chapter_order:
            ordered_files.append(manifest.reference_file)
        for rel in ordered_files:
            path = package_root / rel
            if not path.is_file():
                if rel == manifest.reference_file:
                    targets.append(self._toc_target("参考文献", 1, rel, len(targets)))
                continue
            headings = self._markdown_headings(path, max_level=6)
            if not headings and rel == manifest.reference_file:
                headings = [{"text": "参考文献", "level": 1}]
            for heading in headings:
                heading_level = int(heading["level"])
                display_text = self._heading_display_text(str(heading["text"]), heading_level)
                semantic_level = self._toc_semantic_level(display_text, markdown_level=heading_level)
                if semantic_level > max_level:
                    continue
                targets.append(
                    self._toc_target(
                        display_text,
                        semantic_level,
                        rel,
                        len(targets),
                        markdown_level=heading_level,
                    )
                )
        return targets

    def _body_chapter_files(self, package_root: Path, chapter_files: list[str], skipped: list[str] | None = None) -> list[str]:
        """Return renderable body chapter files, dropping front/declaration leaks.

        Gemini by-section extraction can occasionally classify a declaration or
        signature page as a top-level chapter.  Rendering that before the first
        real chapter moves the body section break to the wrong place and leaks
        non-heading text into TOC fallback.  This filter keeps the first real
        chapter as the body start without editing source thesis content.
        """

        result: list[str] = []
        seen_real_chapter = False
        for rel in chapter_files:
            path = package_root / rel
            headings = self._markdown_headings(path, max_level=1)
            first_heading = str(headings[0]["text"]) if headings else self._toc_title_from_markdown(path, rel)
            if self._is_body_chapter_title(first_heading):
                seen_real_chapter = True
                result.append(rel)
                continue
            if seen_real_chapter and self._is_back_matter_title(first_heading):
                result.append(rel)
                continue
            if skipped is not None:
                skipped.append(rel)
        return result

    def _is_body_chapter_title(self, text: str) -> bool:
        compact = self._compact_text(text)
        if re.match(r"^第[一二三四五六七八九十百零〇\d]+章", compact):
            return True
        if re.match(r"^\d+[、.．]?[^\d]", compact):
            return not self._is_non_body_title(compact)
        return False

    def _is_back_matter_title(self, text: str) -> bool:
        compact = self._compact_text(text)
        normalized = re.sub(r"^(第[一二三四五六七八九十百零〇\d]+章|\d+[、.．]?)", "", compact)
        return normalized in {"致谢", "参考文献", "附录"} or normalized.startswith(("致谢", "参考文献", "附录"))

    def _is_non_body_title(self, compact_text: str) -> bool:
        normalized = re.sub(r"^(第[一二三四五六七八九十百零〇\d]+章|\d+[、.．]?)", "", compact_text)
        if normalized in {"摘要", "Abstract", "目录", "原创性声明", "版权声明", "致谢", "参考文献", "附录"}:
            return True
        return bool(re.search(r"(本人签名|日期|原创性声明|版权|授权声明|学位论文)", normalized))

    def _toc_target(
        self,
        text: str,
        level: int,
        source_file: str,
        index: int,
        *,
        markdown_level: int | None = None,
    ) -> dict[str, Any]:
        safe_level = min(max(int(level or 1), 1), 3)
        target = {
            "text": text.strip(),
            "level": safe_level,
            "source_file": source_file,
            "bookmark_id": str(111000 + index + 1),
            "bookmark_name": f"Phase111TocTarget{index + 1:03d}",
            "fallback_page": "1",
        }
        if markdown_level is not None:
            safe_markdown_level = min(max(int(markdown_level or 1), 1), 6)
            target["markdown_level"] = safe_markdown_level
            target["level_source"] = "heading_number_semantic" if safe_markdown_level != safe_level else "markdown_heading"
        return target

    def _toc_semantic_level(self, text: str, *, markdown_level: int) -> int:
        safe_markdown_level = min(max(int(markdown_level or 1), 1), 6)
        compact = self._compact_text(text)
        if not compact:
            return safe_markdown_level
        if self._is_reference_heading(compact) or self._is_back_matter_title(compact):
            return 1
        if re.match(r"^第[一二三四五六七八九十百零〇\d]+章", compact):
            return 1
        match = re.match(r"^(\d+(?:[.．]\d+)+)", compact)
        if match:
            return min(match.group(1).replace("．", ".").count(".") + 1, 6)
        if re.match(r"^\d+[、.．]?[^\d]", compact):
            return 1
        return safe_markdown_level

    def _toc_max_level(self, levels: str) -> int:
        values = [int(item) for item in re.findall(r"\d+", str(levels or ""))]
        if not values:
            return 3
        return min(max(max(values), 1), 6)

    def _markdown_headings(self, md_path: Path, *, max_level: int = 3) -> list[dict[str, Any]]:
        if not md_path.is_file():
            return []
        headings: list[dict[str, Any]] = []
        for raw_line in md_path.read_text(encoding="utf-8", errors="replace").splitlines():
            match = re.match(r"^\s*(#{1,6})\s+(.+?)\s*$", raw_line)
            if not match:
                continue
            level = len(match.group(1))
            if level > max_level:
                continue
            text = match.group(2).strip()
            if text:
                headings.append({"level": level, "text": text})
        return headings

    def _attach_toc_bookmark_if_target(self, paragraph: Any, *, text: str, level: int, render_context: dict[str, Any]) -> None:
        targets = render_context.get("toc_targets") if isinstance(render_context.get("toc_targets"), list) else []
        cursor = int(render_context.get("toc_target_cursor", 0) or 0)
        if cursor >= len(targets):
            return
        target = targets[cursor]
        semantic_level = self._toc_semantic_level(text, markdown_level=level)
        if int(target.get("level", 1) or 1) != semantic_level:
            return
        if self._compact_text(str(target.get("text") or "")) != self._compact_text(text):
            return
        self._insert_bookmark(paragraph, bookmark_id=str(target["bookmark_id"]), name=str(target["bookmark_name"]))
        render_context["toc_target_cursor"] = cursor + 1
        render_context["toc_bookmark_target_count"] = int(render_context.get("toc_bookmark_target_count", 0) or 0) + 1
        render_context["toc_hierarchy_source"] = "normalized_markdown_heading_levels+heading_number_semantic_guard"

    def _toc_entries_from_evidence(self, evidence_path: Path) -> list[str]:
        if not evidence_path.is_file():
            return []
        entries: list[str] = []
        for raw_line in evidence_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("#") or line.startswith("<!--") or line.endswith("-->"):
                continue
            if re.fullmatch(r"目\s*录", line):
                continue
            # Keep source TOC text verbatim, including page numbers, but skip
            # pathological long lines that are unlikely to be directory items.
            if len(line) <= 120:
                entries.append(line)
        return entries[:120]

    def _toc_title_from_markdown(self, md_path: Path, fallback: str) -> str:
        # This method is patched at call time by passing package-root-relative
        # paths through render_context?  If the relative file cannot be opened,
        # derive a readable fallback from the filename.
        if md_path.is_file():
            for line in md_path.read_text(encoding="utf-8").splitlines():
                match = re.match(r"^#\s+(.+)$", line.strip())
                if match:
                    return match.group(1).strip()
        name = Path(fallback).stem
        return re.sub(r"^\d+-", "", name).strip()

    def _heading_role(self, level: int) -> str:
        safe_level = min(max(int(level or 1), 1), 3)
        return f"heading_{safe_level}"

    def _heading_display_text(self, text: str, level: int) -> str:
        safe_level = min(max(int(level or 1), 1), 3)
        if safe_level <= 1:
            return text.strip()
        profile = self._style_profile_for_role(f"heading_{safe_level}")
        policy = ((profile or {}).get("text_policy") or {}).get("number_title_separator")
        if policy not in {"space", "none"}:
            return text.strip()
        match = re.match(r"^(\d+(?:\.\d+)+)(\s*)(\S.*)$", text.strip())
        if not match:
            return text.strip()
        title = match.group(3).strip()
        separator = self._heading_number_title_separator(str(policy), title)
        return f"{match.group(1)}{separator}{title}"

    def _heading_number_title_separator(self, policy: str, title: str) -> str:
        if policy == "space":
            return " "
        if policy == "none" and re.match(r"^[A-Za-z]", str(title or "")):
            return " "
        return ""

    def _toc_entry_paragraph(self, title: str, *, level: int = 1) -> Any:
        label, page = self._split_toc_entry(title)
        if page:
            p = self._w("p")
            role = self._toc_entry_role(level)
            p_pr = self._toc_entry_paragraph_properties(level=level)
            p.append(p_pr)
            for value in [label, "\t", page]:
                r = self._w("r")
                r_pr = self._run_properties(role=role)
                if len(r_pr):
                    r.append(r_pr)
                t = self._w("t")
                if value == "\t":
                    r.append(self._w("tab"))
                else:
                    t.text = value
                    r.append(t)
                p.append(r)
            return p
        return self._paragraph(title, role=self._toc_entry_role(level))

    def _toc_field_entry_paragraph(self, target: dict[str, Any]) -> Any:
        label = str(target.get("text") or "").strip()
        level = min(max(int(target.get("level", 1) or 1), 1), 3)
        bookmark_name = str(target.get("bookmark_name") or "").strip()
        fallback_page = str(target.get("fallback_page") or "1").strip() or "1"
        if not label or not bookmark_name:
            return self._toc_entry_paragraph(label, level=level)
        p = self._w("p")
        p_pr = self._toc_entry_paragraph_properties(level=level)
        p.append(p_pr)
        role = self._toc_entry_role(level)
        p.append(self._text_run(label, role=role))
        p.append(self._tab_run(role=role))
        for run in self._pageref_field_runs(bookmark_name, fallback_page=fallback_page, role=role):
            p.append(run)
        return p

    def _toc_entry_paragraph_properties(self, *, level: int = 1) -> Any:
        p_pr = self._paragraph_properties(role=self._toc_entry_role(level))
        if not p_pr.xpath("./w:tabs/w:tab", namespaces=NSMAP):
            tabs = self._w("tabs")
            tab = self._w("tab")
            tab.set(f"{{{W_NS}}}val", "right")
            tab.set(f"{{{W_NS}}}leader", "dot")
            tab.set(f"{{{W_NS}}}pos", "9000")
            tabs.append(tab)
            p_pr.append(tabs)
        self._apply_toc_visual_indent_fallback(p_pr, level=level)
        return p_pr

    def _apply_toc_visual_indent_fallback(self, p_pr: Any, *, level: int) -> None:
        safe_level = min(max(int(level or 1), 1), 3)
        if safe_level <= 1:
            return
        fallback = self._toc_visual_indent_for_level(safe_level)
        if fallback <= 0:
            return
        if self._toc_visual_indent_offset_from_ppr(p_pr) >= fallback:
            return
        ind = p_pr.find("w:ind", namespaces=NSMAP)
        if ind is None:
            ind = self._w("ind")
            self._insert_paragraph_property_before(p_pr, ind, {"tabs", "jc", "rPr"})
        attr = self._toc_visual_indent_attr()
        self._set_toc_visual_indent(ind, attr, fallback)
        self._toc_visual_indent_fallback_count = int(getattr(self, "_toc_visual_indent_fallback_count", 0) or 0) + 1

    def _toc_visual_indent_offset_from_ppr(self, p_pr: Any) -> int:
        direct = p_pr.find("w:ind", namespaces=NSMAP)
        if direct is None:
            return 0
        return self._first_line_offset(self._xml_indent_to_profile(direct))

    def _set_toc_visual_indent(self, ind: Any, attr: str, value: int) -> None:
        ind.set(f"{{{W_NS}}}{attr}", str(value))
        if attr == "firstLine":
            ind.attrib.pop(f"{{{W_NS}}}firstLineChars", None)

    def _toc_visual_indent_for_level(self, level: int) -> int:
        anchors: list[tuple[int, int]] = []
        for candidate_level in (2, 3):
            offset = self._toc_profile_first_line_offset(candidate_level)
            if offset > 0:
                anchors.append((candidate_level, offset))
        if anchors:
            anchor_level, offset = min(anchors, key=lambda item: (abs(item[0] - level), item[0]))
            step = round(offset / max(anchor_level - 1, 1))
            step = min(max(step, 160), 720)
        else:
            step = DEFAULT_TOC_INDENT_STEP_DXA
        return int(step * (level - 1))

    def _toc_profile_first_line_offset(self, level: int) -> int:
        profile = self._style_profile_for_role(self._toc_entry_role(level))
        offsets: list[int] = []
        if isinstance(profile, dict):
            paragraph = profile.get("paragraph")
            if isinstance(paragraph, dict):
                offsets.append(self._first_line_offset(paragraph.get("indent")))
            style = profile.get("style")
            if isinstance(style, dict):
                style_paragraph = style.get("paragraph")
                if isinstance(style_paragraph, dict):
                    offsets.append(self._first_line_offset(style_paragraph.get("indent")))
        return max(offsets or [0])

    def _toc_visual_indent_attr(self) -> str:
        for level in (2, 3):
            profile = self._style_profile_for_role(self._toc_entry_role(level))
            for paragraph in (
                profile.get("paragraph") if isinstance(profile, dict) else None,
                ((profile.get("style") or {}).get("paragraph") if isinstance(profile.get("style"), dict) else None)
                if isinstance(profile, dict)
                else None,
            ):
                indent = paragraph.get("indent") if isinstance(paragraph, dict) else None
                if isinstance(indent, dict) and self._positive_int(indent.get("first_line")) > 0:
                    return "firstLine"
        return "left"

    def _ensure_toc_style_visual_indents(self, styles_xml: bytes) -> bytes:
        """Patch TOC style definitions so Word-refreshed TOCs keep hierarchy.

        Static fallback paragraphs get direct indentation, but Word COM replaces
        those paragraphs when it refreshes the real TOC field during PDF export.
        Therefore the same semantic indentation fallback must also live on the
        TOC2/TOC3 styles themselves.
        """

        try:
            root = etree.fromstring(styles_xml)
        except Exception:
            return styles_xml
        changed = False
        attr = self._toc_visual_indent_attr()
        for level in (2, 3):
            role = self._toc_entry_role(level)
            style_id = self._style_id_for_role(role) or f"TOC{level}"
            style = root.xpath(f".//w:style[@w:type='paragraph' and @w:styleId='{style_id}']", namespaces=NSMAP)
            if not style:
                continue
            style_node = style[0]
            p_pr = style_node.find("w:pPr", namespaces=NSMAP)
            if p_pr is None:
                p_pr = self._w("pPr")
                insert_index = 0
                name_node = style_node.find("w:name", namespaces=NSMAP)
                if name_node is not None:
                    insert_index = list(style_node).index(name_node) + 1
                style_node.insert(insert_index, p_pr)
            fallback = self._toc_visual_indent_for_level(level)
            if fallback <= 0:
                continue
            if self._toc_visual_indent_offset_from_ppr(p_pr) >= fallback:
                continue
            ind = p_pr.find("w:ind", namespaces=NSMAP)
            if ind is None:
                ind = self._w("ind")
                self._insert_paragraph_property_before(p_pr, ind, {"tabs", "jc", "rPr"})
            self._set_toc_visual_indent(ind, attr, fallback)
            changed = True
            self._toc_style_visual_indent_fallback_count = int(
                getattr(self, "_toc_style_visual_indent_fallback_count", 0) or 0
            ) + 1
        if not changed:
            return styles_xml
        return etree.tostring(root, encoding="utf-8", xml_declaration=True)

    def _xml_indent_to_profile(self, ind: Any) -> dict[str, Any]:
        return {
            "left": ind.get(f"{{{W_NS}}}left"),
            "start": ind.get(f"{{{W_NS}}}start"),
            "first_line": ind.get(f"{{{W_NS}}}firstLine"),
            "hanging": ind.get(f"{{{W_NS}}}hanging"),
        }

    def _first_line_offset(self, indent: Any) -> int:
        if not isinstance(indent, dict):
            return 0
        left = self._positive_int(indent.get("left") if indent.get("left") is not None else indent.get("start"))
        first_line = self._positive_int(indent.get("first_line") if indent.get("first_line") is not None else indent.get("firstLine"))
        hanging = self._positive_int(indent.get("hanging"))
        return max(0, left + first_line - hanging)

    def _positive_int(self, value: Any) -> int:
        try:
            parsed = int(str(value))
        except (TypeError, ValueError):
            return 0
        return max(parsed, 0)

    def _insert_paragraph_property_before(self, p_pr: Any, child: Any, before_names: set[str]) -> None:
        for index, existing in enumerate(list(p_pr)):
            if etree.QName(existing).localname in before_names:
                p_pr.insert(index, child)
                return
        p_pr.append(child)

    def _toc_entry_role(self, level: int) -> str:
        safe_level = min(max(int(level or 1), 1), 3)
        return f"toc_entry_{safe_level}"

    def _split_toc_entry(self, entry: str) -> tuple[str, str | None]:
        text = re.sub(r"\s+", " ", entry).strip()
        match = re.match(r"^(.+?)([IVXLCDM]+|\d+)$", text, flags=re.IGNORECASE)
        if not match:
            return text, None
        label = match.group(1).strip()
        page = match.group(2).strip()
        if not label:
            return text, None
        return label, page

    def _text_run(self, text: str, *, role: str, superscript: bool = False) -> Any:
        r = self._w("r")
        r_pr = self._run_properties(role=role)
        if superscript:
            vert = self._w("vertAlign")
            vert.set(f"{{{W_NS}}}val", "superscript")
            r_pr.append(vert)
        if len(r_pr):
            r.append(r_pr)
        t = self._w("t")
        if text.startswith(" ") or text.endswith(" "):
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        t.text = text
        r.append(t)
        return r

    def _tab_run(self, *, role: str) -> Any:
        r = self._w("r")
        r_pr = self._run_properties(role=role)
        if len(r_pr):
            r.append(r_pr)
        r.append(self._w("tab"))
        return r

    def _pageref_field_runs(self, bookmark_name: str, *, fallback_page: str = "1", role: str = "toc_entry") -> list[Any]:
        instr_run = self._w("r")
        instr = self._w("instrText")
        instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        instr.text = f" PAGEREF {bookmark_name} \\h "
        instr_run.append(instr)
        return [
            self._field_char("begin", dirty=True),
            instr_run,
            self._field_char("separate"),
            self._text_run(fallback_page, role=role),
            self._field_char("end"),
        ]

    def _ref_field_runs(self, bookmark_name: str, *, fallback_text: str, role: str) -> list[Any]:
        instr_run = self._w("r")
        instr = self._w("instrText")
        instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        instr.text = f" REF {bookmark_name} \\h "
        instr_run.append(instr)
        return [
            self._field_char("begin", dirty=True),
            instr_run,
            self._field_char("separate"),
            self._text_run(fallback_text, role=role, superscript=True),
            self._field_char("end"),
        ]

    def _insert_bookmark(self, paragraph: Any, *, bookmark_id: str, name: str) -> None:
        for node in list(paragraph):
            if etree.QName(node).localname == "bookmarkStart" and (
                node.get(f"{{{W_NS}}}id") == bookmark_id or node.get(f"{{{W_NS}}}name") == name
            ):
                paragraph.remove(node)
            elif etree.QName(node).localname == "bookmarkEnd" and node.get(f"{{{W_NS}}}id") == bookmark_id:
                paragraph.remove(node)
        start = self._w("bookmarkStart")
        start.set(f"{{{W_NS}}}id", bookmark_id)
        start.set(f"{{{W_NS}}}name", name)
        p_pr = paragraph.find("w:pPr", namespaces=NSMAP)
        insert_index = list(paragraph).index(p_pr) + 1 if p_pr is not None else 0
        paragraph.insert(insert_index, start)
        end = self._w("bookmarkEnd")
        end.set(f"{{{W_NS}}}id", bookmark_id)
        paragraph.append(end)

    def _reference_bookmark_name(self, number: int) -> str:
        return f"Phase111Ref{number:03d}"

    def _reference_bookmark_id(self, number: int) -> str:
        return str(112000 + max(int(number), 0))

    def _reference_entry_paragraph(self, text: str, *, render_context: dict[str, Any]) -> Any:
        number, body_text = self._split_reference_entry_text(text)
        display = f"[{number}] {body_text}" if number is not None and body_text else str(text or "")
        p = self._w("p")
        p_pr = self._paragraph_properties(role="reference_entry")
        if len(p_pr):
            p.append(p_pr)
        bookmark_enabled = bool((render_context.get("reference_policy") or {}).get("enable_reference_bookmarks", True))
        bookmark_name = self._reference_bookmark_name(number) if number is not None else ""
        bookmark_id = self._reference_bookmark_id(number) if number is not None else ""
        if bookmark_enabled and number is not None:
            start = self._w("bookmarkStart")
            start.set(f"{{{W_NS}}}id", bookmark_id)
            start.set(f"{{{W_NS}}}name", bookmark_name)
            p.append(start)
            p.append(self._text_run(f"[{number}]", role="reference_entry"))
        else:
            p.append(self._text_run(display, role="reference_entry"))
        if bookmark_enabled and number is not None:
            end = self._w("bookmarkEnd")
            end.set(f"{{{W_NS}}}id", bookmark_id)
            p.append(end)
            if body_text:
                p.append(self._text_run(f" {body_text}", role="reference_entry"))
            render_context.setdefault("reference_bookmarks", {})[number] = bookmark_name
            render_context["rendered_counts"]["reference_bookmarks"] += 1
        render_context["rendered_counts"]["references"] += 1
        return p

    def _split_reference_entry_text(self, text: str) -> tuple[int | None, str]:
        value = str(text or "").strip()
        match = re.match(r"^\[(\d+)\]\s*(.*)$", value)
        if not match:
            return None, value
        return int(match.group(1)), match.group(2).strip()

    def _paragraph_with_citations(
        self,
        text: str,
        *,
        role: str,
        render_context: dict[str, Any],
        style_id: str | None = None,
        outline_level: int | None = None,
        page_break_before: bool = False,
        keep_with_next: bool = False,
    ) -> Any:
        if not re.search(r"\[(\d+)\]", text or ""):
            return self._paragraph(
                text,
                role=role,
                style_id=style_id,
                outline_level=outline_level,
                page_break_before=page_break_before,
                keep_with_next=keep_with_next,
            )
        p = self._w("p")
        p_pr = self._paragraph_properties(role=role, style_id=style_id, outline_level=outline_level)
        if page_break_before:
            p_pr.append(self._w("pageBreakBefore"))
        if keep_with_next:
            p_pr.append(self._w("keepNext"))
        if len(p_pr):
            p.append(p_pr)
        last = 0
        for match in re.finditer(r"\[(\d+)\]", text or ""):
            if match.start() > last:
                p.append(self._text_run(text[last : match.start()], role=role))
            number = int(match.group(1))
            fallback = match.group(0)
            bookmark_name = self._reference_bookmark_name(number)
            has_target = number in (render_context.get("references_by_number") or {})
            use_ref_field = bool((render_context.get("reference_policy") or {}).get("enable_inline_ref_fields", True)) and has_target
            if use_ref_field:
                for run in self._ref_field_runs(bookmark_name, fallback_text=fallback, role=role):
                    p.append(run)
                render_context["rendered_counts"]["inline_citation_ref_fields"] += 1
            else:
                p.append(self._text_run(fallback, role=role, superscript=True))
            render_context["rendered_counts"]["inline_citation_superscripts"] += 1
            last = match.end()
        if last < len(text):
            p.append(self._text_run(text[last:], role=role))
        return p

    def _compact_text(self, text: str) -> str:
        return re.sub(r"\s+", "", text or "")

    def _is_keyword_paragraph(self, text: str) -> bool:
        compact = re.sub(r"\s+", " ", text).strip()
        return bool(re.match(r"^(关键词|关\s*键\s*词|Key\s*words?|Keywords?)\s*[:：]", compact, flags=re.IGNORECASE))

    def _is_reference_heading(self, text: str) -> bool:
        return re.sub(r"\s+", "", text or "") == "参考文献"

    def _style_context_from_profile(self, profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
        heading = profile.get("heading_style_profile") if isinstance(profile.get("heading_style_profile"), dict) else {}
        context: dict[str, dict[str, Any]] = {}
        for role in ("heading_1", "heading_2", "heading_3"):
            item = heading.get(role)
            if isinstance(item, dict):
                context[role] = item
        reference_profile = profile.get("reference_style_profile") if isinstance(profile.get("reference_style_profile"), dict) else {}
        reference_title_profile = self._reference_title_profile(reference_profile)
        reference_entry_profile = self._reference_entry_profile(reference_profile)
        role_profiles = {
            "abstract_body": profile.get("abstract_style_profile"),
            "keywords": profile.get("keyword_style_profile"),
            "body": profile.get("body_style_profile"),
            "equation": profile.get("equation_style_profile"),
            "toc_title": self._toc_title_profile(profile.get("toc_style_profile")),
            "toc_entry": self._toc_entry_profile(profile.get("toc_style_profile"), 1),
            "toc_entry_1": self._toc_entry_profile(profile.get("toc_style_profile"), 1),
            "toc_entry_2": self._toc_entry_profile(profile.get("toc_style_profile"), 2),
            "toc_entry_3": self._toc_entry_profile(profile.get("toc_style_profile"), 3),
            "reference_title": reference_title_profile,
            "reference_entry": reference_entry_profile,
            "figure_caption": profile.get("figure_style_profile"),
        }
        table_profile = profile.get("table_style_profile") if isinstance(profile.get("table_style_profile"), dict) else {}
        if isinstance(table_profile.get("caption_profile"), dict):
            role_profiles["table_caption"] = table_profile.get("caption_profile")
        if isinstance(table_profile.get("header_cell_profile"), dict):
            role_profiles["table_header_cell"] = table_profile.get("header_cell_profile")
        if isinstance(table_profile.get("body_cell_profile"), dict):
            role_profiles["table_body_cell"] = table_profile.get("body_cell_profile")
            role_profiles["table_cell"] = table_profile.get("body_cell_profile")
        for role, item in role_profiles.items():
            if isinstance(item, dict):
                context[role] = item
        if "abstract_body" in context and "keywords" not in context:
            context["keywords"] = context["abstract_body"]
        if "body" in context:
            for role in ("abstract_body", "reference_entry"):
                context.setdefault(role, context["body"])
        if "heading_1" in context:
            context.setdefault("toc_title", context["heading_1"])
            context.setdefault("reference_title", context["heading_1"])
        return context

    def _toc_title_profile(self, toc_profile: Any) -> dict[str, Any] | None:
        if not isinstance(toc_profile, dict):
            return None
        title_profile = toc_profile.get("title_profile")
        if isinstance(title_profile, dict) and self._has_profile_render_format(title_profile):
            return title_profile
        if self._has_profile_render_format(toc_profile):
            return toc_profile
        return None

    def _toc_entry_profile(self, toc_profile: Any, level: int) -> dict[str, Any] | None:
        if not isinstance(toc_profile, dict):
            return None
        profiles = toc_profile.get("entry_profiles")
        if isinstance(profiles, dict):
            direct = profiles.get(str(level)) or profiles.get(level)
            if isinstance(direct, dict) and self._has_profile_render_format(direct):
                return direct
            for fallback_level in range(level - 1, 0, -1):
                fallback = profiles.get(str(fallback_level)) or profiles.get(fallback_level)
                if isinstance(fallback, dict) and self._has_profile_render_format(fallback):
                    return fallback
            for fallback_level in range(level + 1, 4):
                fallback = profiles.get(str(fallback_level)) or profiles.get(fallback_level)
                if isinstance(fallback, dict) and self._has_profile_render_format(fallback):
                    return fallback
        if self._has_profile_render_format(toc_profile):
            return toc_profile
        return None

    def _reference_title_profile(self, reference_profile: dict[str, Any]) -> dict[str, Any] | None:
        title_profile = reference_profile.get("title_profile")
        if (
            isinstance(title_profile, dict)
            and int(reference_profile.get("title_sample_count") or title_profile.get("sample_count") or 0) > 0
            and self._has_profile_render_format(title_profile)
        ):
            return title_profile
        if self._has_profile_render_format(reference_profile):
            return reference_profile
        return None

    def _reference_entry_profile(self, reference_profile: dict[str, Any]) -> dict[str, Any] | None:
        entry_profile = reference_profile.get("entry_profile")
        if (
            isinstance(entry_profile, dict)
            and int(reference_profile.get("entry_sample_count") or entry_profile.get("sample_count") or 0) > 0
            and self._has_profile_render_format(entry_profile)
        ):
            return entry_profile
        return None

    def _has_profile_render_format(self, profile: dict[str, Any]) -> bool:
        if not isinstance(profile, dict):
            return False
        if profile.get("style_id"):
            return True
        for key in ("run", "paragraph"):
            value = profile.get(key)
            if isinstance(value, dict) and self._has_format_value(value):
                return True
        return False

    def _normalize_style_role(self, role: str) -> str:
        aliases = {
            "heading1": "heading_1",
            "heading2": "heading_2",
            "heading3": "heading_3",
            "abstract": "abstract_body",
            "reference": "reference_entry",
            "table_header": "table_header_cell",
            "table_body": "table_body_cell",
        }
        return aliases.get(role, role)

    def _style_profile_for_role(self, role: str) -> dict[str, Any]:
        normalized = self._normalize_style_role(role)
        return dict(getattr(self, "_style_context", {}).get(normalized) or {})

    def _style_id_for_role(self, role: str) -> str | None:
        profile = self._style_profile_for_role(role)
        style_id = profile.get("style_id")
        return str(style_id) if style_id else None

    def _has_format_value(self, value: Any) -> bool:
        if isinstance(value, dict):
            return any(self._has_format_value(item) for item in value.values())
        return value is not None and value != ""

    def _apply_paragraph_format(self, p_pr: Any, paragraph_format: dict[str, Any]) -> None:
        spacing_values = {
            key: value
            for key, value in (paragraph_format.get("spacing") or {}).items()
            if value is not None
        }
        if spacing_values:
            spacing = self._w("spacing")
            for key, value in spacing_values.items():
                attr = "lineRule" if key == "line_rule" else key
                spacing.set(f"{{{W_NS}}}{attr}", str(value))
            p_pr.append(spacing)
        indent_values = {
            key: value
            for key, value in (paragraph_format.get("indent") or {}).items()
            if value is not None
        }
        if indent_values:
            ind = self._w("ind")
            for key, value in indent_values.items():
                attr = "firstLine" if key == "first_line" else key
                ind.set(f"{{{W_NS}}}{attr}", str(value))
            p_pr.append(ind)
        tabs_values = paragraph_format.get("tabs")
        if isinstance(tabs_values, list) and tabs_values:
            tabs = self._w("tabs")
            for item in tabs_values:
                if not isinstance(item, dict):
                    continue
                tab = self._w("tab")
                applied = False
                for key in ("val", "leader", "pos"):
                    value = item.get(key)
                    if value is None:
                        continue
                    tab.set(f"{{{W_NS}}}{key}", str(value))
                    applied = True
                if applied:
                    tabs.append(tab)
            if len(tabs):
                p_pr.append(tabs)
        alignment = paragraph_format.get("alignment")
        if alignment:
            jc = self._w("jc")
            jc.set(f"{{{W_NS}}}val", str(alignment))
            p_pr.append(jc)
        if paragraph_format.get("keep_next"):
            p_pr.append(self._w("keepNext"))
        if paragraph_format.get("keep_lines"):
            p_pr.append(self._w("keepLines"))
        if paragraph_format.get("page_break_before"):
            p_pr.append(self._w("pageBreakBefore"))

    def _apply_run_format(self, r_pr: Any, run_format: dict[str, Any]) -> None:
        raw_ascii_font = run_format.get("font_ascii")
        raw_east_asia_font = run_format.get("font_east_asia")
        font_ascii = self._clean_font_name(raw_ascii_font)
        font_east_asia = self._clean_font_name(raw_east_asia_font)
        if not font_east_asia and str(run_format.get("font_hint") or "") == "eastAsia":
            if font_ascii and re.search(r"[\u4e00-\u9fff]", font_ascii):
                font_east_asia = font_ascii
            elif self._font_was_rejected(raw_ascii_font) or self._font_was_rejected(raw_east_asia_font):
                font_east_asia = "宋体"
        if not font_ascii and font_east_asia:
            font_ascii = font_east_asia
        font_attrs = {
            "ascii": font_ascii,
            "hAnsi": font_ascii,
            "eastAsia": font_east_asia,
            "hint": run_format.get("font_hint"),
        }
        if any(value for value in font_attrs.values()):
            fonts = self._w("rFonts")
            for key, value in font_attrs.items():
                if value:
                    fonts.set(f"{{{W_NS}}}{key}", str(value))
            r_pr.append(fonts)
        if run_format.get("bold") is True:
            r_pr.append(self._w("b"))
        if run_format.get("italic") is True:
            r_pr.append(self._w("i"))
        if run_format.get("caps") is True:
            r_pr.append(self._w("caps"))
        if run_format.get("small_caps") is True:
            r_pr.append(self._w("smallCaps"))
        underline = run_format.get("underline")
        if underline:
            u = self._w("u")
            u.set(f"{{{W_NS}}}val", str(underline))
            r_pr.append(u)
        color = run_format.get("color")
        if color:
            c = self._w("color")
            c.set(f"{{{W_NS}}}val", str(color))
            r_pr.append(c)
        size = run_format.get("size_half_points")
        if size is not None:
            sz = self._w("sz")
            sz.set(f"{{{W_NS}}}val", str(size))
            r_pr.append(sz)
            sz_cs = self._w("szCs")
            sz_cs.set(f"{{{W_NS}}}val", str(size))
            r_pr.append(sz_cs)

    def _clean_font_name(self, value: Any) -> str | None:
        font = str(value or "").strip()
        if not font:
            return None
        # Some WPS/legacy templates expose mojibake-like theme font names in
        # rFonts.  Writing them back makes the generated DOCX depend on a
        # non-existent font, so leave them to the fallback path.
        if re.search(r"[\u0600-\u06ff]", font):
            return None
        return font

    def _font_was_rejected(self, value: Any) -> bool:
        font = str(value or "").strip()
        return bool(font and self._clean_font_name(font) is None)

    def _table(
        self,
        rows: list[list[Any]],
        *,
        table_id: str | None = None,
        table_payload: dict[str, Any] | None = None,
        render_context: dict[str, Any] | None = None,
    ) -> Any:
        tbl = self._w("tbl")
        tbl_pr = self._w("tblPr")
        if table_id:
            caption = self._w("tblCaption")
            caption.set(f"{{{W_NS}}}val", f"phase111:table:{table_id}")
            tbl_pr.append(caption)
        table_format = self._template_table_format()
        style_id = table_format.get("style_id")
        if style_id:
            tbl_style = self._w("tblStyle")
            tbl_style.set(f"{{{W_NS}}}val", str(style_id))
            tbl_pr.append(tbl_style)
        width = table_format.get("width") if isinstance(table_format.get("width"), dict) else {}
        tbl_w = self._w("tblW")
        tbl_w.set(f"{{{W_NS}}}w", str(width.get("value") or "8500"))
        tbl_w.set(f"{{{W_NS}}}type", str(width.get("type") or "dxa"))
        tbl_pr.append(tbl_w)
        jc = self._w("jc")
        jc.set(f"{{{W_NS}}}val", str(table_format.get("alignment") or "center"))
        tbl_pr.append(jc)
        tbl_pr.append(self._table_borders(table_format.get("borders") if isinstance(table_format.get("borders"), dict) else {}))
        tbl.append(tbl_pr)
        if not rows:
            rows = [[""]]
        column_widths = self._column_widths_for_rows(rows, table_format)
        if column_widths:
            tbl_grid = self._w("tblGrid")
            for width_value in column_widths:
                grid_col = self._w("gridCol")
                grid_col.set(f"{{{W_NS}}}w", str(width_value))
                tbl_grid.append(grid_col)
            tbl.append(tbl_grid)
        for row_index, row in enumerate(rows):
            tr = self._w("tr")
            tr_pr = self._w("trPr")
            row_height = table_format.get("row_height") if isinstance(table_format.get("row_height"), dict) else {}
            if row_height.get("val"):
                tr_height = self._w("trHeight")
                tr_height.set(f"{{{W_NS}}}val", str(row_height.get("val")))
                if row_height.get("hRule"):
                    tr_height.set(f"{{{W_NS}}}hRule", str(row_height.get("hRule")))
                tr_pr.append(tr_height)
            tr.append(tr_pr)
            for cell_index, cell in enumerate(row):
                tc = self._w("tc")
                tc_pr = self._w("tcPr")
                if cell_index < len(column_widths):
                    tc_w = self._w("tcW")
                    tc_w.set(f"{{{W_NS}}}w", str(column_widths[cell_index]))
                    tc_w.set(f"{{{W_NS}}}type", "dxa")
                    tc_pr.append(tc_w)
                cell_margin = table_format.get("cell_margin") if isinstance(table_format.get("cell_margin"), dict) else {}
                if cell_margin:
                    tc_pr.append(self._cell_margin(cell_margin))
                if row_index == 0:
                    tc_borders = self._w("tcBorders")
                    bottom = self._w("bottom")
                    bottom.set(f"{{{W_NS}}}val", "single")
                    bottom.set(f"{{{W_NS}}}sz", "4")
                    bottom.set(f"{{{W_NS}}}space", "0")
                    bottom.set(f"{{{W_NS}}}color", "000000")
                    tc_borders.append(bottom)
                    tc_pr.append(tc_borders)
                tc.append(tc_pr)
                role = "table_header_cell" if row_index == 0 else "table_body_cell"
                cell_text = self._cell_text(cell)
                equation_ids = self._cell_equation_ids(cell)
                if equation_ids:
                    paragraph, rendered_equation_count = self._table_cell_equation_paragraph(cell_text, equation_ids, role=role, render_context=render_context or {})
                    tc.append(paragraph)
                    if render_context is not None:
                        render_context["rendered_counts"]["equations"] += rendered_equation_count
                        render_context["rendered_counts"]["equation_placeholders"] += max(0, len(equation_ids) - rendered_equation_count)
                else:
                    tc.append(self._paragraph(cell_text, role=role))
                tr.append(tc)
            tbl.append(tr)
        return tbl

    def _cell_text(self, cell: Any) -> str:
        if isinstance(cell, dict):
            return str(cell.get("text") or "")
        return str(cell or "")

    def _cell_equation_ids(self, cell: Any) -> list[str]:
        if not isinstance(cell, dict):
            return []
        refs = cell.get("equations")
        if not isinstance(refs, list):
            return []
        result: list[str] = []
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            equation_id = str(ref.get("id") or "")
            if equation_id:
                result.append(equation_id)
        return result

    def _table_cell_equation_paragraph(self, text: str, equation_ids: list[str], *, role: str, render_context: dict[str, Any]) -> tuple[Any, int]:
        p = self._w("p")
        p_pr = self._paragraph_properties(role=role)
        if len(p_pr):
            p.append(p_pr)
        rendered_count = 0
        for equation_id in equation_ids:
            equation_node = self._equation_node(equation_id, render_context)
            if equation_node is not None:
                self._append_math_to_paragraph(p, equation_node)
                rendered_count += 1
        if not p.xpath(".//m:oMath | .//m:oMathPara", namespaces=NSMAP):
            r = self._w("r")
            r_pr = self._run_properties(role=role)
            if len(r_pr):
                r.append(r_pr)
            t = self._w("t")
            t.text = text
            r.append(t)
            p.append(r)
        return p, rendered_count

    def _append_equation(self, body: Any, equation_id: str, render_context: dict[str, Any]) -> bool:
        node = self._equation_node(equation_id, render_context)
        if node is None:
            return False
        paragraph = self._equation_paragraph(node)
        body.append(paragraph)
        return True

    def _equation_node(self, equation_id: str, render_context: dict[str, Any]) -> Any | None:
        cache = render_context.setdefault("equation_nodes", {})
        if equation_id in cache:
            cached = cache[equation_id]
            return etree.fromstring(etree.tostring(cached)) if cached is not None else None
        equation = render_context.get("equations", {}).get(equation_id) if isinstance(render_context.get("equations"), dict) else None
        if not isinstance(equation, dict):
            cache[equation_id] = None
            return None
        path = str(equation.get("path") or "").strip()
        if not path:
            cache[equation_id] = None
            return None
        candidate = (Path(render_context["package_root"]) / path).resolve()
        try:
            package_root = Path(render_context["package_root"]).resolve()
            if package_root not in candidate.parents and candidate != package_root:
                cache[equation_id] = None
                return None
            root = etree.fromstring(candidate.read_bytes())
        except Exception:
            cache[equation_id] = None
            return None
        if etree.QName(root).namespace != M_NS or etree.QName(root).localname not in {"oMathPara", "oMath"}:
            cache[equation_id] = None
            return None
        cache[equation_id] = root
        return etree.fromstring(etree.tostring(root))

    def _equation_paragraph(self, equation_node: Any) -> Any:
        p = self._w("p")
        p_pr = self._paragraph_properties(role="equation")
        if len(p_pr):
            p.append(p_pr)
        self._append_math_to_paragraph(p, equation_node)
        return p

    def _append_math_to_paragraph(self, paragraph: Any, equation_node: Any) -> None:
        node = etree.fromstring(etree.tostring(equation_node))
        paragraph.append(node)

    def _template_table_format(self) -> dict[str, Any]:
        table_profile = getattr(self, "_table_style_profile", {}) if isinstance(getattr(self, "_table_style_profile", {}), dict) else {}
        table_format = table_profile.get("table") if isinstance(table_profile.get("table"), dict) else {}
        return table_format

    def _table_borders(self, template_borders: dict[str, Any]) -> Any:
        borders = self._w("tblBorders")
        defaults = {
            "top": {"val": "single", "sz": "12", "space": "0", "color": "000000"},
            "left": {"val": "nil"},
            "bottom": {"val": "single", "sz": "12", "space": "0", "color": "000000"},
            "right": {"val": "nil"},
            "insideH": {"val": "nil"},
            "insideV": {"val": "nil"},
        }
        for name, fallback in defaults.items():
            value = template_borders.get(name) if isinstance(template_borders.get(name), dict) else fallback
            edge = self._w(name)
            for key, val in value.items():
                if val is not None:
                    edge.set(f"{{{W_NS}}}{key}", str(val))
            if not edge.attrib:
                for key, val in fallback.items():
                    edge.set(f"{{{W_NS}}}{key}", str(val))
            borders.append(edge)
        return borders

    def _cell_margin(self, margin: dict[str, Any]) -> Any:
        tc_mar = self._w("tcMar")
        for edge_name in ("top", "left", "bottom", "right"):
            value = margin.get(edge_name)
            if not isinstance(value, dict):
                continue
            edge = self._w(edge_name)
            if value.get("w") is not None:
                edge.set(f"{{{W_NS}}}w", str(value.get("w")))
            if value.get("type") is not None:
                edge.set(f"{{{W_NS}}}type", str(value.get("type")))
            if edge.attrib:
                tc_mar.append(edge)
        return tc_mar

    def _column_widths_for_rows(self, rows: list[list[str]], table_format: dict[str, Any]) -> list[int]:
        max_columns = max([len(row) for row in rows] or [0])
        raw_widths = table_format.get("column_widths") if isinstance(table_format.get("column_widths"), list) else []
        widths = []
        for value in raw_widths:
            try:
                widths.append(int(value))
            except Exception:
                continue
        total_width = 8500
        width_payload = table_format.get("width") if isinstance(table_format.get("width"), dict) else {}
        if str(width_payload.get("type") or "").lower() == "dxa":
            try:
                total_width = int(width_payload.get("value") or total_width)
            except Exception:
                pass
        elif widths:
            total_width = max(sum(widths), 1)
        if max_columns <= 0:
            return []
        if widths:
            pattern = [widths[index % len(widths)] for index in range(max_columns)]
            template_total = sum(pattern)
            if template_total > 0:
                scaled = [max(int(round(value * total_width / template_total)), 1) for value in pattern]
                drift = total_width - sum(scaled)
                if scaled:
                    scaled[-1] = max(scaled[-1] + drift, 1)
                return scaled[:max_columns]
        base = max(total_width // max_columns, 1)
        result = [base for _ in range(max_columns)]
        result[-1] += max(total_width - sum(result), 0)
        return result

    def _image_paragraph(self, rel_id: str, name: str, context: dict[str, Any], *, keep_with_next: bool = False) -> Any:
        p = self._w("p")
        p_pr = self._w("pPr")
        if keep_with_next:
            p_pr.append(self._w("keepNext"))
        jc = self._w("jc")
        jc.set(f"{{{W_NS}}}val", "center")
        spacing = self._w("spacing")
        spacing.set(f"{{{W_NS}}}before", "120")
        spacing.set(f"{{{W_NS}}}after", "120")
        p_pr.append(jc)
        p_pr.append(spacing)
        p.append(p_pr)
        r = self._w("r")
        drawing = self._w("drawing")
        inline = etree.Element(f"{{{WP_NS}}}inline", nsmap={"wp": WP_NS, "a": A_NS, "pic": PIC_NS, "r": R_NS})
        cx, cy = self._image_extent(rel_id, context)
        extent = etree.SubElement(inline, f"{{{WP_NS}}}extent")
        extent.set("cx", str(cx))
        extent.set("cy", str(cy))
        doc_pr = etree.SubElement(inline, f"{{{WP_NS}}}docPr")
        doc_pr.set("id", "1")
        doc_pr.set("name", name or "Phase111Image")
        graphic = etree.SubElement(inline, f"{{{A_NS}}}graphic")
        graphic_data = etree.SubElement(graphic, f"{{{A_NS}}}graphicData")
        graphic_data.set("uri", "http://schemas.openxmlformats.org/drawingml/2006/picture")
        pic = etree.SubElement(graphic_data, f"{{{PIC_NS}}}pic")
        nv_pic_pr = etree.SubElement(pic, f"{{{PIC_NS}}}nvPicPr")
        c_nv_pr = etree.SubElement(nv_pic_pr, f"{{{PIC_NS}}}cNvPr")
        c_nv_pr.set("id", "0")
        c_nv_pr.set("name", name or "image")
        etree.SubElement(nv_pic_pr, f"{{{PIC_NS}}}cNvPicPr")
        blip_fill = etree.SubElement(pic, f"{{{PIC_NS}}}blipFill")
        blip = etree.SubElement(blip_fill, f"{{{A_NS}}}blip")
        blip.set(f"{{{R_NS}}}embed", rel_id)
        stretch = etree.SubElement(blip_fill, f"{{{A_NS}}}stretch")
        etree.SubElement(stretch, f"{{{A_NS}}}fillRect")
        sp_pr = etree.SubElement(pic, f"{{{PIC_NS}}}spPr")
        xfrm = etree.SubElement(sp_pr, f"{{{A_NS}}}xfrm")
        etree.SubElement(xfrm, f"{{{A_NS}}}off").attrib.update({"x": "0", "y": "0"})
        etree.SubElement(xfrm, f"{{{A_NS}}}ext").attrib.update({"cx": str(cx), "cy": str(cy)})
        prst_geom = etree.SubElement(sp_pr, f"{{{A_NS}}}prstGeom")
        prst_geom.set("prst", "rect")
        etree.SubElement(prst_geom, f"{{{A_NS}}}avLst")
        drawing.append(inline)
        r.append(drawing)
        p.append(r)
        return p

    def _figure_caption_paragraph(self, caption: str, *, keep_with_previous: bool = True) -> Any:
        p = self._paragraph(caption, role="figure_caption")
        p_pr = p.find("w:pPr", namespaces=NSMAP)
        if p_pr is None:
            p_pr = self._w("pPr")
            p.insert(0, p_pr)
        if keep_with_previous and not p_pr.xpath("./w:keepLines", namespaces=NSMAP):
            p_pr.append(self._w("keepLines"))
        profile = self._style_profile_for_role("figure_caption")
        explicit_alignment = ((profile.get("paragraph") or {}) if isinstance(profile.get("paragraph"), dict) else {}).get("alignment")
        if explicit_alignment is None:
            for existing in p_pr.xpath("./w:jc", namespaces=NSMAP):
                p_pr.remove(existing)
            jc = self._w("jc")
            jc.set(f"{{{W_NS}}}val", "center")
            p_pr.append(jc)
        return p

    def _table_caption_paragraph(self, caption: str) -> Any:
        p = self._paragraph(caption, role="table_caption", keep_with_next=True)
        p_pr = p.find("w:pPr", namespaces=NSMAP)
        if p_pr is None:
            p_pr = self._w("pPr")
            p.insert(0, p_pr)
        profile = self._style_profile_for_role("table_caption")
        explicit_alignment = ((profile.get("paragraph") or {}) if isinstance(profile.get("paragraph"), dict) else {}).get("alignment")
        if explicit_alignment is None:
            for existing in p_pr.xpath("./w:jc", namespaces=NSMAP):
                p_pr.remove(existing)
            jc = self._w("jc")
            jc.set(f"{{{W_NS}}}val", "center")
            p_pr.append(jc)
        if not p_pr.xpath("./w:keepNext", namespaces=NSMAP):
            p_pr.append(self._w("keepNext"))
        return p

    def _append_page_break(self, body: Any) -> None:
        p = self._w("p")
        r = self._w("r")
        br = self._w("br")
        br.set(f"{{{W_NS}}}type", "page")
        r.append(br)
        p.append(r)
        body.append(p)

    def _empty_spacer_paragraph(self) -> Any:
        p = self._w("p")
        p_pr = self._w("pPr")
        spacing = self._w("spacing")
        spacing.set(f"{{{W_NS}}}before", "0")
        spacing.set(f"{{{W_NS}}}after", "0")
        spacing.set(f"{{{W_NS}}}line", "420")
        spacing.set(f"{{{W_NS}}}lineRule", "auto")
        p_pr.append(spacing)
        p.append(p_pr)
        return p

    def _append_section_break(self, body: Any, sect_pr: Any | None) -> None:
        p = self._w("p")
        p_pr = self._w("pPr")
        if sect_pr is not None:
            p_pr.append(etree.fromstring(etree.tostring(sect_pr)))
        p.append(p_pr)
        body.append(p)

    def _append_tail_section(self, body: Any, sect_pr: Any | None) -> None:
        if sect_pr is not None:
            body.append(etree.fromstring(etree.tostring(sect_pr)))

    def _paragraph(
        self,
        text: str,
        *,
        style_id: str | None = None,
        outline_level: int | None = None,
        role: str = "body",
        page_break_before: bool = False,
        keep_with_next: bool = False,
    ) -> Any:
        p = self._w("p")
        p_pr = self._paragraph_properties(role=role, style_id=style_id, outline_level=outline_level)
        if page_break_before:
            p_pr.append(self._w("pageBreakBefore"))
        if keep_with_next:
            p_pr.append(self._w("keepNext"))
        if len(p_pr):
            p.append(p_pr)
        r = self._w("r")
        r_pr = self._run_properties(role=role)
        if len(r_pr):
            r.append(r_pr)
        t = self._w("t")
        if text.startswith(" ") or text.endswith(" "):
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        t.text = text
        r.append(t)
        p.append(r)
        return p

    def _paragraph_properties(self, *, role: str, style_id: str | None = None, outline_level: int | None = None) -> Any:
        p_pr = self._w("pPr")
        normalized_role = self._normalize_style_role(role)
        profile = self._style_profile_for_role(normalized_role)
        effective_style_id = style_id or self._style_id_for_role(normalized_role)
        if effective_style_id:
            p_style = self._w("pStyle")
            p_style.set(f"{{{W_NS}}}val", effective_style_id)
            p_pr.append(p_style)
        if outline_level is not None:
            outline = self._w("outlineLvl")
            outline.set(f"{{{W_NS}}}val", str(outline_level))
            p_pr.append(outline)
        paragraph_format = (profile or {}).get("paragraph") if isinstance(profile, dict) else None
        if isinstance(paragraph_format, dict) and self._has_format_value(paragraph_format):
            self._apply_paragraph_format(p_pr, paragraph_format)
            return p_pr
        if role == "table_cell":
            spacing = self._w("spacing")
            spacing.set(f"{{{W_NS}}}before", "0")
            spacing.set(f"{{{W_NS}}}after", "0")
            spacing.set(f"{{{W_NS}}}line", "300")
            spacing.set(f"{{{W_NS}}}lineRule", "auto")
            p_pr.append(spacing)
            jc = self._w("jc")
            jc.set(f"{{{W_NS}}}val", "center")
            p_pr.append(jc)
            return p_pr
        if normalized_role.startswith("toc_entry"):
            level = self._toc_entry_level_from_role(normalized_role)
            spacing = self._w("spacing")
            spacing.set(f"{{{W_NS}}}before", "0")
            spacing.set(f"{{{W_NS}}}after", "80")
            spacing.set(f"{{{W_NS}}}line", "300")
            spacing.set(f"{{{W_NS}}}lineRule", "auto")
            p_pr.append(spacing)
            ind = self._w("ind")
            ind.set(f"{{{W_NS}}}left", str(420 + (level - 1) * 420))
            p_pr.append(ind)
            return p_pr
        if self._normalize_style_role(role).startswith("heading_"):
            normalized_heading_role = self._normalize_style_role(role)
            spacing = self._w("spacing")
            spacing.set(f"{{{W_NS}}}before", "240" if normalized_heading_role == "heading_1" else "120")
            spacing.set(f"{{{W_NS}}}after", "240" if normalized_heading_role == "heading_1" else "120")
            spacing.set(f"{{{W_NS}}}line", "360")
            spacing.set(f"{{{W_NS}}}lineRule", "auto")
            p_pr.append(spacing)
            if normalized_heading_role == "heading_1":
                jc = self._w("jc")
                jc.set(f"{{{W_NS}}}val", "center")
                p_pr.append(jc)
                keep = self._w("keepNext")
                p_pr.append(keep)
            return p_pr
        if role == "equation":
            spacing = self._w("spacing")
            spacing.set(f"{{{W_NS}}}before", "120")
            spacing.set(f"{{{W_NS}}}after", "120")
            p_pr.append(spacing)
            jc = self._w("jc")
            jc.set(f"{{{W_NS}}}val", "center")
            p_pr.append(jc)
            r_pr = self._w("rPr")
            r_fonts = self._w("rFonts")
            r_fonts.set(f"{{{W_NS}}}ascii", "Cambria Math")
            r_fonts.set(f"{{{W_NS}}}hAnsi", "Cambria Math")
            r_pr.append(r_fonts)
            r_pr.append(self._w("oMath"))
            p_pr.append(r_pr)
            return p_pr
        spacing = self._w("spacing")
        spacing.set(f"{{{W_NS}}}before", "0")
        spacing.set(f"{{{W_NS}}}after", "0")
        spacing.set(f"{{{W_NS}}}line", "420")
        spacing.set(f"{{{W_NS}}}lineRule", "auto")
        p_pr.append(spacing)
        ind = self._w("ind")
        ind.set(f"{{{W_NS}}}firstLine", "560")
        p_pr.append(ind)
        jc = self._w("jc")
        jc.set(f"{{{W_NS}}}val", "both")
        p_pr.append(jc)
        return p_pr

    def _run_properties(self, *, role: str) -> Any:
        r_pr = self._w("rPr")
        normalized_role = self._normalize_style_role(role)
        profile = self._style_profile_for_role(normalized_role)
        if normalized_role.startswith("toc_entry") and profile.get("style_id"):
            return r_pr
        run_format = (profile or {}).get("run") if isinstance(profile, dict) else None
        if isinstance(run_format, dict) and self._has_format_value(run_format):
            self._apply_run_format(r_pr, run_format)
            return r_pr
        fonts = self._w("rFonts")
        fonts.set(f"{{{W_NS}}}ascii", "Times New Roman")
        fonts.set(f"{{{W_NS}}}hAnsi", "Times New Roman")
        fonts.set(f"{{{W_NS}}}eastAsia", "宋体")
        fonts.set(f"{{{W_NS}}}hint", "eastAsia")
        r_pr.append(fonts)
        sz = self._w("sz")
        sz_cs = self._w("szCs")
        if normalized_role.startswith("heading_"):
            size = "32" if normalized_role == "heading_1" else "28" if normalized_role == "heading_2" else "24"
            bold = self._w("b")
            r_pr.append(bold)
        elif role == "table_cell":
            size = "21"
        elif role == "equation":
            fonts.set(f"{{{W_NS}}}ascii", "Cambria Math")
            fonts.set(f"{{{W_NS}}}hAnsi", "Cambria Math")
            fonts.set(f"{{{W_NS}}}eastAsia", "Cambria Math")
            size = "24"
        elif normalized_role.startswith("toc_entry"):
            size = "24"
        else:
            size = "24"
        sz.set(f"{{{W_NS}}}val", size)
        sz_cs.set(f"{{{W_NS}}}val", size)
        r_pr.append(sz)
        r_pr.append(sz_cs)
        return r_pr

    def _toc_entry_level_from_role(self, role: str) -> int:
        match = re.search(r"toc_entry_([1-3])$", role)
        return int(match.group(1)) if match else 1

    def _field_char(self, kind: str, *, dirty: bool = False) -> Any:
        r = self._w("r")
        fld = self._w("fldChar")
        fld.set(f"{{{W_NS}}}fldCharType", kind)
        if dirty:
            fld.set(f"{{{W_NS}}}dirty", "true")
        r.append(fld)
        return r

    def _ensure_update_fields(self, settings_xml: bytes | None) -> bytes:
        if settings_xml:
            root = etree.fromstring(settings_xml)
        else:
            root = etree.Element(f"{{{W_NS}}}settings", nsmap={"w": W_NS})
        for existing in root.xpath("./w:updateFields", namespaces=NSMAP):
            root.remove(existing)
        update = self._w("updateFields")
        update.set(f"{{{W_NS}}}val", "true")
        root.insert(0, update)
        return etree.tostring(root, encoding="utf-8", xml_declaration=True)

    def _prepare_render_context(self, package_root: Path) -> dict[str, Any]:
        figures = {
            str(item.get("id")): item
            for item in self._read_json(package_root / "figure_index.json").get("figures", [])
            if isinstance(item, dict) and item.get("id")
        }
        return {
            "package_root": package_root,
            "tables": {
                str(item.get("id")): item
                for item in self._read_json(package_root / "table_index.json").get("tables", [])
                if isinstance(item, dict) and item.get("id")
            },
            "figures": figures,
            "figures_by_path": self._figures_by_path(figures.values()),
            "equations": {
                str(item.get("id")): item
                for item in self._read_json(package_root / "equation_index.json").get("equations", [])
                if isinstance(item, dict) and item.get("id")
            },
            "used_figure_ids": set(),
            "rendered_figure_captions": set(),
            "references_by_number": self._references_by_number(package_root),
            "reference_bookmarks": {},
            "image_relationships": [],
            "image_parts": {},
            "image_metadata": {},
                "rendered_counts": {
                    "tables": 0,
                    "table_captions": 0,
                    "images": 0,
                    "figure_captions": 0,
                    "equations": 0,
                    "equation_placeholders": 0,
                    "references": 0,
                    "reference_bookmarks": 0,
                    "inline_citation_ref_fields": 0,
                "inline_citation_superscripts": 0,
            },
        }

    def _references_by_number(self, package_root: Path) -> dict[int, dict[str, Any]]:
        payload = self._read_json(package_root / "reference_index.json")
        result: dict[int, dict[str, Any]] = {}
        for item in payload.get("references", []) if isinstance(payload.get("references"), list) else []:
            if not isinstance(item, dict):
                continue
            try:
                number = int(item.get("number"))
            except Exception:
                continue
            result[number] = item
        return result

    def _figures_by_path(self, figures: Any) -> dict[str, list[dict[str, Any]]]:
        result: dict[str, list[dict[str, Any]]] = {}
        for item in figures:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").replace("\\", "/").strip()
            if path:
                result.setdefault(path, []).append(item)
        return result

    def _figure_for_markdown_image(self, context: dict[str, Any], *, alt: str, path: str) -> dict[str, Any]:
        alt_text = str(alt or "").strip()
        normalized_path = str(path or "").replace("\\", "/").strip()
        figures = context.get("figures") if isinstance(context.get("figures"), dict) else {}
        used = context.setdefault("used_figure_ids", set())
        if alt_text in figures and alt_text not in used:
            used.add(alt_text)
            return dict(figures[alt_text])
        for candidate in (context.get("figures_by_path") or {}).get(normalized_path, []):
            figure_id = str(candidate.get("id") or "")
            if figure_id and figure_id not in used:
                used.add(figure_id)
                return dict(candidate)
        return {"id": alt_text, "path": normalized_path, "caption": alt_text, "keep_with_caption": True}

    def _should_skip_rendered_figure_caption(self, line: str, context: dict[str, Any]) -> bool:
        text = str(line or "").strip()
        if not text or not self._is_figure_caption_text(text):
            return False
        return self._compact_text(text) in context.get("rendered_figure_captions", set())

    def _line_is_caption_before_image(self, lines: list[str], index: int, context: dict[str, Any]) -> bool:
        text = str(lines[index] or "").strip()
        if not self._is_figure_caption_text(text):
            return False
        next_index = index + 1
        while next_index < len(lines) and not str(lines[next_index]).strip():
            next_index += 1
        if next_index >= len(lines):
            return False
        match = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)$", str(lines[next_index]).strip())
        if not match:
            return False
        figure = self._peek_figure_for_markdown_image(context, alt=match.group(1), path=match.group(2))
        return self._compact_text(str(figure.get("caption") or match.group(1) or "")) == self._compact_text(text)

    def _line_is_table_caption_before_table(self, lines: list[str], index: int, context: dict[str, Any]) -> bool:
        text = str(lines[index] or "").strip()
        if not self._is_table_caption_text(text):
            return False
        next_index = index + 1
        while next_index < len(lines) and not str(lines[next_index]).strip():
            next_index += 1
        if next_index >= len(lines):
            return False
        match = re.match(r"^\[\[TABLE:([A-Za-z0-9_.-]+)\]\]$", str(lines[next_index]).strip())
        if not match:
            return False
        return True

    def _table_caption_for(
        self,
        table_payload: dict[str, Any],
        table_id: str,
        context: dict[str, Any],
        *,
        lines: list[str] | None = None,
        index: int | None = None,
    ) -> str:
        if lines is not None and index is not None:
            previous_index = index - 1
            while previous_index >= 0 and not str(lines[previous_index]).strip():
                previous_index -= 1
            if previous_index >= 0:
                previous = str(lines[previous_index] or "").strip()
                if self._is_table_caption_text(previous):
                    return previous
        return str(table_payload.get("caption") or "").strip()

    def _peek_figure_for_markdown_image(self, context: dict[str, Any], *, alt: str, path: str) -> dict[str, Any]:
        alt_text = str(alt or "").strip()
        normalized_path = str(path or "").replace("\\", "/").strip()
        figures = context.get("figures") if isinstance(context.get("figures"), dict) else {}
        if alt_text in figures:
            return dict(figures[alt_text])
        candidates = (context.get("figures_by_path") or {}).get(normalized_path, [])
        if candidates:
            return dict(candidates[0])
        return {"path": normalized_path, "caption": alt_text}

    def _is_figure_caption_text(self, text: str) -> bool:
        value = str(text or "").strip()
        if re.match(r"^图\s*\d+(?:[.\-．]\d+)?\s+\S", value):
            return True
        match = re.match(r"^图\s*\d+(?:[.\-．]\d+)?(?P<title>\S.+)$", value)
        if not match:
            return False
        title = match.group("title").strip()
        if not title or title[0].isspace() or len(value) > 60:
            return False
        if re.search(r"[，,。；;：:！!？?]", title):
            return False
        return not re.match(r"^(显示|所示|可以看出|可见|给出|展示|说明)", title)

    def _is_table_caption_text(self, text: str) -> bool:
        value = str(text or "").strip()
        if re.match(r"^表\s*\d+(?:[.\-．]\d+)?\s+\S", value):
            return True
        if re.match(r"^[（(]\s*续\s*[）)]\s*表\s*\d+(?:[.\-．]\d+)?\s+\S", value):
            return True
        match = re.match(r"^(?:[（(]\s*续\s*[）)]\s*)?表\s*\d+(?:[.\-．]\d+)?(?P<title>\S.+)$", value)
        if not match:
            return False
        title = match.group("title").strip()
        if not title or title[0].isspace() or len(value) > 60:
            return False
        if re.search(r"[，,。；;：:！!？?]", title):
            return False
        return not re.match(r"^(显示|所示|可以看出|可见|给出|给出了|列出|汇总|展示|说明|和|与|则)", title)

    def _read_json(self, path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def _register_image(self, context: dict[str, Any], image_path: str) -> str | None:
        package_root: Path = context["package_root"]
        source = (package_root / image_path).resolve()
        if not source.is_file():
            return None
        existing = [item for item in context["image_relationships"] if item["source"] == str(source)]
        if existing:
            return str(existing[0]["rel_id"])
        rel_id = f"rIdPhase111Image{len(context['image_relationships']) + 1}"
        suffix = source.suffix.lower() or ".bin"
        target_name = f"phase111_image_{len(context['image_relationships']) + 1}{suffix}"
        target_part = f"word/media/{target_name}"
        context["image_relationships"].append(
            {
                "rel_id": rel_id,
                "source": str(source),
                "target": f"media/{target_name}",
                "target_part": target_part,
                "extension": suffix.lstrip("."),
            }
        )
        context["image_parts"][target_part] = source.read_bytes()
        context["image_metadata"][rel_id] = {
            "source": str(source),
            "size": self._image_pixel_size(source),
        }
        return rel_id

    def _image_extent(self, rel_id: str, context: dict[str, Any]) -> tuple[int, int]:
        size = ((context.get("image_metadata") or {}).get(rel_id) or {}).get("size") or (4, 3)
        width_px, height_px = size
        if width_px <= 0 or height_px <= 0:
            width_px, height_px = 4, 3
        cx = CONTENT_WIDTH_EMU
        cy = int(cx * (height_px / width_px))
        if cy > MAX_IMAGE_HEIGHT_EMU:
            cy = MAX_IMAGE_HEIGHT_EMU
            cx = int(cy * (width_px / height_px))
        return max(cx, int(3.5 * EMU_PER_INCH)), max(cy, int(2.2 * EMU_PER_INCH))

    def _image_pixel_size(self, path: Path) -> tuple[int, int]:
        data = path.read_bytes()[:65536]
        if len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n"):
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if len(data) >= 10 and data[:3] == b"\xff\xd8\xff":
            i = 2
            full = path.read_bytes()
            while i + 9 < len(full):
                if full[i] != 0xFF:
                    i += 1
                    continue
                marker = full[i + 1]
                i += 2
                if marker in {0xD8, 0xD9}:
                    continue
                if i + 2 > len(full):
                    break
                length = int.from_bytes(full[i:i + 2], "big")
                if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF} and i + 7 < len(full):
                    height = int.from_bytes(full[i + 3:i + 5], "big")
                    width = int.from_bytes(full[i + 5:i + 7], "big")
                    return width, height
                i += max(length, 2)
        return (4, 3)

    def _merge_render_context_package_parts(self, entries: dict[str, bytes], context: dict[str, Any]) -> None:
        for part_name, data in context.get("image_parts", {}).items():
            entries[part_name] = data
        if context.get("image_relationships"):
            entries["word/_rels/document.xml.rels"] = self._merge_document_relationships(
                entries.get("word/_rels/document.xml.rels"),
                context["image_relationships"],
            )
            entries["[Content_Types].xml"] = self._merge_content_types(
                entries.get("[Content_Types].xml"),
                context["image_relationships"],
            )

    def _merge_document_relationships(self, rels_xml: bytes | None, image_relationships: list[dict[str, str]]) -> bytes:
        if rels_xml:
            root = etree.fromstring(rels_xml)
        else:
            root = etree.Element(f"{{{REL_NS}}}Relationships", nsmap={None: REL_NS})
        existing_ids = {rel.get("Id") for rel in root.xpath(".//rel:Relationship", namespaces=NSMAP)}
        for item in image_relationships:
            rel_id = item["rel_id"]
            if rel_id in existing_ids:
                continue
            rel = etree.SubElement(root, f"{{{REL_NS}}}Relationship")
            rel.set("Id", rel_id)
            rel.set("Type", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image")
            rel.set("Target", item["target"])
        return etree.tostring(root, encoding="utf-8", xml_declaration=True)

    def _merge_content_types(self, content_types_xml: bytes | None, image_relationships: list[dict[str, str]]) -> bytes:
        if content_types_xml:
            root = etree.fromstring(content_types_xml)
        else:
            root = etree.Element(f"{{{CT_NS}}}Types", nsmap={None: CT_NS})
        existing = {str(node.get("Extension") or "").lower() for node in root.xpath(".//ct:Default", namespaces=NSMAP)}
        content_type_by_ext = {
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "gif": "image/gif",
            "bmp": "image/bmp",
            "webp": "image/webp",
        }
        for item in image_relationships:
            ext = str(item.get("extension") or "").lower()
            if not ext or ext in existing:
                continue
            default = etree.SubElement(root, f"{{{CT_NS}}}Default")
            default.set("Extension", ext)
            default.set("ContentType", content_type_by_ext.get(ext, "application/octet-stream"))
            existing.add(ext)
        return etree.tostring(root, encoding="utf-8", xml_declaration=True)

    def _extract_tail_section(self, body: Any, profile: dict[str, Any], entries: dict[str, bytes]) -> tuple[Any | None, dict[str, Any]]:
        donor_path = Path(str(((profile.get("section_profiles") or {}).get("body") or {}).get("donor_path") or ""))
        if donor_path.is_file():
            donor_result = Phase111SectionDonorApplier().apply(entries=entries, donor_json=donor_path)
            if donor_result.section is not None and donor_result.status in {"PASS", "WARN"}:
                return donor_result.section, donor_result.to_dict()
        for child in reversed(list(body)):
            if etree.QName(child).localname == "sectPr":
                return child, {"status": "BASE_SECTION", "summary": {"source": "front_template_tail"}}
            sect_pr = child.find(".//w:sectPr", namespaces=NSMAP)
            if sect_pr is not None:
                return sect_pr, {"status": "BASE_SECTION", "summary": {"source": "front_template_embedded"}}
        return None, {"status": "SKIP", "summary": {"reason": "no_section_available"}}

    def _apply_content_overrides(self, entries: dict[str, bytes], profile: dict[str, Any]) -> dict[str, Any]:
        overrides = profile.get("content_overrides") if isinstance(profile.get("content_overrides"), dict) else {}
        replacements = overrides.get("text_replacements") if isinstance(overrides.get("text_replacements"), list) else []
        normalized: list[dict[str, str]] = []
        for item in replacements:
            if not isinstance(item, dict):
                continue
            old_text = str(item.get("old_text") or "").strip()
            new_text = str(item.get("new_text") or "").strip()
            if old_text and new_text and old_text != new_text:
                normalized.append({"old_text": old_text, "new_text": new_text})
        if not normalized:
            return {"status": "SKIP", "applied_count": 0}

        applied_count = 0
        target_names = [
            name
            for name in sorted(entries)
            if name == "word/document.xml" or re.fullmatch(r"word/(header|footer)[^/]*\.xml", name)
        ]
        for name in target_names:
            replaced_xml, count = self._apply_text_replacements_to_xml(entries[name], normalized)
            if count:
                entries[name] = replaced_xml
                applied_count += count
        return {"status": "PASS" if applied_count else "WARN", "applied_count": applied_count}

    def _apply_text_replacements_to_xml(self, xml_bytes: bytes, replacements: list[dict[str, str]]) -> tuple[bytes, int]:
        try:
            root = etree.fromstring(xml_bytes)
        except Exception:
            return xml_bytes, 0
        applied_count = 0
        containers = root.xpath(".//w:p | .//w:tc", namespaces=NSMAP)
        for container in containers:
            text_nodes = container.xpath(".//w:t", namespaces=NSMAP)
            if not text_nodes:
                continue
            combined = "".join(str(node.text or "") for node in text_nodes)
            updated = combined
            for item in replacements:
                old_text = item["old_text"]
                new_text = item["new_text"]
                compact_updated = re.sub(r"\s+", "", updated)
                compact_old = re.sub(r"\s+", "", old_text)
                if old_text in updated:
                    updated = updated.replace(old_text, new_text)
                elif compact_old and compact_old in compact_updated:
                    updated = compact_updated.replace(compact_old, new_text)
                else:
                    continue
            if updated != combined:
                text_nodes[0].text = updated
                for node in text_nodes[1:]:
                    node.text = ""
                applied_count += 1
        if applied_count:
            return etree.tostring(root, encoding="utf-8", xml_declaration=True), applied_count
        return xml_bytes, 0

    def _w(self, local: str) -> Any:
        return etree.Element(f"{{{W_NS}}}{local}", nsmap={"w": W_NS, "r": R_NS})
