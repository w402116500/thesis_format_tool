"""Phase111 structural QA and restricted repair executor."""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

from .package import Phase111PackageValidator
from .schemas import (
    PHASE111_REPAIR_EXECUTION_SCHEMA_VERSION,
    PHASE111_STRUCTURAL_QA_SCHEMA_VERSION,
    Phase111Manifest,
    Phase111RepairPlan,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
NS = {"w": W_NS, "r": R_NS, "rel": REL_NS, "m": M_NS}

FORBIDDEN_OUTPUT_TEXT_PATTERNS = [
    "目录将在打开文档或导出 PDF 时自动更新",
    "模板演示",
    "ExampleFramework",
    "Template Demo",
]


class Phase111StructuralQaChecker:
    """Check core structural invariants of a Phase111 render round."""

    def check(
        self,
        *,
        package_dir: str | Path,
        formatted_docx: str | Path,
        template_profile_json: str | Path | None = None,
        field_refresh_result_json: str | Path | None = None,
        out_json: str | Path | None = None,
    ) -> dict[str, Any]:
        package_root = Path(package_dir)
        docx_path = Path(formatted_docx)
        issues: list[dict[str, Any]] = []
        package_report = Phase111PackageValidator().validate(package_root, require_audit_artifacts=True)
        if package_report.status == "FAIL":
            issues.append(
                {
                    "severity": "blocking",
                    "code": "package_validation_failed",
                    "message": "normalized Markdown package validation failed",
                    "details": package_report.summary,
                    "repairable": False,
                }
            )

        manifest_payload = self._read_json(package_root / "manifest.json")
        docx_evidence = self._inspect_docx(docx_path)
        template_profile_payload = self._read_json(Path(template_profile_json)) if template_profile_json else {}
        slot_expectations = self._slot_expectations(template_profile_payload)
        slot_evidence = self._slot_evidence(docx_evidence, slot_expectations)
        package_expectations = self._package_expectations(manifest_payload, package_root)
        self._append_docx_issues(
            docx_evidence,
            issues,
            package_expectations=package_expectations,
            slot_expectations=slot_expectations,
            slot_evidence=slot_evidence,
        )
        field_payload = self._read_json(Path(field_refresh_result_json)) if field_refresh_result_json else {}
        if field_payload:
            summary = field_payload.get("summary") or {}
            if not summary.get("toc_field_present"):
                issues.append(
                    {
                        "severity": "blocking",
                        "code": "field_refresh_toc_missing",
                        "message": "field refresh result does not see TOC field",
                        "repairable": True,
                        "suggested_target": "toc.render_mode",
                    }
                )
            if not summary.get("update_fields_on_open"):
                issues.append(
                    {
                        "severity": "warning",
                        "code": "field_refresh_updatefields_missing",
                        "message": "field refresh result does not see updateFields",
                        "repairable": True,
                        "suggested_target": "word_field_refresh_options.update_fields",
                    }
                )

        status = "FAIL" if any(item["severity"] == "blocking" for item in issues) else ("WARN" if issues else "PASS")
        result = {
            "schema_version": PHASE111_STRUCTURAL_QA_SCHEMA_VERSION,
            "status": status,
            "package_dir": str(package_root),
            "formatted_docx": str(docx_path),
            "issues": issues,
            "evidence": {
                "package_validation": package_report.to_dict(),
                "docx": docx_evidence,
                "front_slots": slot_evidence,
                "field_refresh": field_payload.get("summary") if field_payload else {},
                "package_expectations": package_expectations,
                "slot_expectations": slot_expectations,
            },
            "summary": {
                "issue_count": len(issues),
                "blocking_count": sum(1 for item in issues if item["severity"] == "blocking"),
                "warning_count": sum(1 for item in issues if item["severity"] == "warning"),
                "toc_field_present": docx_evidence.get("toc_field_present", False),
                "update_fields_on_open": docx_evidence.get("update_fields_on_open", False),
                "heading_count": docx_evidence.get("heading_count", 0),
                "page_break_count": docx_evidence.get("page_break_count", 0),
                "page_break_before_count": docx_evidence.get("page_break_before_count", 0),
                "page_boundary_count": docx_evidence.get("page_boundary_count", 0),
                "toc_static_entry_count": docx_evidence.get("toc_static_entry_count", 0),
                "toc_static_pageref_count": docx_evidence.get("toc_static_pageref_count", 0),
                "toc_pageref_all_visible_pages_are_one": docx_evidence.get("toc_pageref_all_visible_pages_are_one", False),
                "toc_bookmark_target_count": docx_evidence.get("toc_bookmark_target_count", 0),
                "front_slot_expected_count": slot_evidence.get("expected_count", 0),
                "front_slot_roles_expected": slot_evidence.get("expected_roles", []),
                "front_slot_roles_rendered": slot_evidence.get("rendered_roles", []),
                "front_slot_boundary_pass": slot_evidence.get("boundary_pass", False),
                "front_slot_missing_roles": slot_evidence.get("missing_roles", []),
                "chapter_heading_count": docx_evidence.get("chapter_heading_count", 0),
                "table_count": docx_evidence.get("table_count", 0),
                "image_count": docx_evidence.get("image_count", 0),
                "rendered_source_table_count": docx_evidence.get("rendered_source_table_count", 0),
                "rendered_source_image_count": docx_evidence.get("rendered_source_image_count", 0),
                "rendered_equation_count": docx_evidence.get("rendered_equation_count", 0),
                "equation_placeholder_count": docx_evidence.get("equation_placeholder_count", 0),
                "reference_item_count": docx_evidence.get("reference_item_count", 0),
                "reference_bookmark_count": docx_evidence.get("reference_bookmark_count", 0),
                "inline_citation_count": docx_evidence.get("inline_citation_count", 0),
                "inline_citation_ref_field_count": docx_evidence.get("inline_citation_ref_field_count", 0),
                "inline_citation_superscript_count": docx_evidence.get("inline_citation_superscript_count", 0),
            },
        }
        if out_json is not None:
            Path(out_json).parent.mkdir(parents=True, exist_ok=True)
            Path(out_json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _append_docx_issues(
        self,
        evidence: dict[str, Any],
        issues: list[dict[str, Any]],
        *,
        package_expectations: dict[str, Any] | None = None,
        slot_expectations: dict[str, Any] | None = None,
        slot_evidence: dict[str, Any] | None = None,
    ) -> None:
        package_expectations = package_expectations or {}
        slot_expectations = slot_expectations or {}
        slot_evidence = slot_evidence or {}
        checks = [
            ("toc_field_present", "toc_field_missing", "TOC field is missing", "toc.render_mode", "blocking"),
            ("update_fields_on_open", "updatefields_missing", "settings.xml updateFields is missing", "word_field_refresh_options.update_fields", "warning"),
            ("dirty_field_present", "dirty_field_missing", "TOC dirty field marker is missing", "toc.render_mode", "warning"),
            ("section_break_present", "body_section_break_missing", "body section break is missing", "section_policy.body.start_break", "blocking"),
        ]
        for key, code, message, target, severity in checks:
            if not evidence.get(key):
                issues.append(
                    {
                        "severity": severity,
                        "code": code,
                        "message": message,
                        "repairable": True,
                        "suggested_target": target,
                    }
                )

        min_boundaries = int(package_expectations.get("min_page_boundary_count", 0) or 0)
        if min_boundaries and evidence.get("page_boundary_count", 0) < min_boundaries:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "pagination_boundaries_insufficient",
                    "message": f"page boundary count is below manifest-derived minimum: {evidence.get('page_boundary_count', 0)} < {min_boundaries}",
                    "repairable": True,
                    "suggested_target": "pagination_policy.between_chapters",
                }
            )
        expected_chapters = int(package_expectations.get("chapter_heading_count", package_expectations.get("chapter_count", 0)) or 0)
        if expected_chapters and evidence.get("chapter_heading_count", 0) < expected_chapters:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "chapter_heading_count_mismatch",
                    "message": f"rendered chapter heading count is below manifest chapter count: {evidence.get('chapter_heading_count', 0)} < {expected_chapters}",
                    "repairable": True,
                    "suggested_target": "heading_style_profile",
                }
            )
        if evidence.get("toc_field_present") and evidence.get("toc_static_entry_count", 0) < 1:
            issues.append(
                {
                    "severity": "warning",
                    "code": "toc_static_fallback_missing",
                    "message": "TOC field exists but deterministic visible TOC fallback entries are missing",
                    "repairable": True,
                    "suggested_target": "toc.render_mode",
                }
            )
        if evidence.get("toc_static_entry_count", 0) and evidence.get("toc_static_pageref_count", 0) < evidence.get("toc_static_entry_count", 0):
            issues.append(
                {
                    "severity": "warning",
                    "code": "toc_static_pageref_missing",
                    "message": "visible TOC fallback entries do not all use PAGEREF fields; page numbers may be stale if field refresh is unavailable",
                    "repairable": True,
                    "suggested_target": "toc.render_mode",
                }
            )
        if evidence.get("toc_static_pageref_count", 0) and evidence.get("toc_bookmark_target_count", 0) < evidence.get("toc_static_pageref_count", 0):
            issues.append(
                {
                    "severity": "blocking",
                    "code": "toc_pageref_bookmark_missing",
                    "message": "TOC PAGEREF fallback entries target bookmarks that are missing from rendered headings",
                    "repairable": True,
                    "suggested_target": "toc.render_mode",
                }
            )
        if evidence.get("toc_static_pageref_count", 0) >= 3 and evidence.get("toc_pageref_all_visible_pages_are_one"):
            issues.append(
                {
                    "severity": "warning",
                    "code": "toc_pageref_visible_results_stale",
                    "message": "TOC PAGEREF visible page results are all '1' before Word refresh; direct Word PDF export can refresh them, and explicit page-result materialization is optional",
                    "repairable": True,
                    "suggested_target": "word_field_refresh_options.materialize_toc_page_results",
                }
            )
        if expected_chapters and not evidence.get("first_chapter_after_section_break"):
            issues.append(
                {
                    "severity": "blocking",
                    "code": "first_chapter_section_boundary_missing",
                    "message": "first chapter heading is not preceded by a body section break",
                    "repairable": True,
                    "suggested_target": "section_policy.body.start_break",
                }
            )
        for item in evidence.get("chapter_boundary_missing", []):
            issues.append(
                {
                    "severity": "blocking",
                    "code": "chapter_page_boundary_missing",
                    "message": f"chapter heading is not preceded by a page/section boundary: {item.get('text')}",
                    "repairable": True,
                    "suggested_target": "pagination_policy.between_chapters",
                }
            )

        if slot_expectations.get("expected_roles"):
            if slot_evidence.get("missing_roles"):
                issues.append(
                    {
                        "severity": "blocking",
                        "code": "front_slot_render_missing",
                        "message": "rendered DOCX is missing expected front/body logical slots: "
                        + ", ".join(slot_evidence.get("missing_roles", [])),
                        "repairable": True,
                        "suggested_target": "section_policy.front_slots",
                    }
                )
            if not slot_evidence.get("boundary_pass"):
                issues.append(
                    {
                        "severity": "blocking",
                        "code": "front_slot_boundary_order_invalid",
                        "message": "rendered front/body logical slots are not in template-profile order or lack required page/section boundaries",
                        "repairable": True,
                        "suggested_target": "pagination_policy.front_matter",
                    }
                )

        expected_tables = int(package_expectations.get("expected_table_count", 0) or 0)
        if expected_tables and evidence.get("rendered_source_table_count", 0) < expected_tables:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "table_render_count_below_index",
                    "message": f"rendered source table count is below package table index count: {evidence.get('rendered_source_table_count', 0)} < {expected_tables}",
                    "repairable": True,
                    "suggested_target": "table_policy.render",
                }
            )
        expected_images = int(package_expectations.get("expected_image_count", 0) or 0)
        if expected_images and evidence.get("rendered_source_image_count", 0) < expected_images:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "image_render_count_below_index",
                    "message": f"rendered source image count is below package figure index count: {evidence.get('rendered_source_image_count', 0)} < {expected_images}",
                    "repairable": True,
                    "suggested_target": "figure_style_profile.render",
                }
            )
        expected_figure_captions = int(package_expectations.get("expected_figure_caption_count", 0) or 0)
        if expected_figure_captions and evidence.get("rendered_figure_caption_count", 0) < expected_figure_captions:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "figure_caption_render_count_below_index",
                    "message": f"rendered figure caption count is below package caption count: {evidence.get('rendered_figure_caption_count', 0)} < {expected_figure_captions}",
                    "repairable": True,
                    "suggested_target": "figure_style_profile.caption",
                }
            )
        expected_equations = int(package_expectations.get("expected_equation_count", 0) or 0)
        if expected_equations and evidence.get("rendered_equation_count", 0) < expected_equations:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "equation_render_count_below_index",
                    "message": f"rendered equation count is below package equation index count: {evidence.get('rendered_equation_count', 0)} < {expected_equations}",
                    "repairable": True,
                    "suggested_target": "equation_policy.render",
                }
            )
        if evidence.get("equation_placeholder_count", 0):
            issues.append(
                {
                    "severity": "blocking" if expected_equations else "warning",
                    "code": "equation_placeholder_visible",
                    "message": f"visible equation placeholders remain in rendered DOCX: {evidence.get('equation_placeholder_count', 0)}",
                    "repairable": True,
                    "suggested_target": "equation_policy.render",
                }
            )
        expected_references = int(package_expectations.get("expected_reference_count", 0) or 0)
        if expected_references and evidence.get("reference_item_count", 0) < expected_references:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "reference_count_below_index",
                    "message": f"rendered reference item count is below package reference index count: {evidence.get('reference_item_count', 0)} < {expected_references}",
                    "repairable": True,
                    "suggested_target": "reference_style_profile.render",
                }
            )
        if expected_references and evidence.get("reference_bookmark_count", 0) < expected_references:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "reference_bookmark_count_below_index",
                    "message": f"rendered reference bookmark count is below package reference index count: {evidence.get('reference_bookmark_count', 0)} < {expected_references}",
                    "repairable": True,
                    "suggested_target": "reference_style_profile.render",
                }
            )
        expected_citations = int(package_expectations.get("expected_inline_citation_count", 0) or 0)
        if expected_citations and evidence.get("inline_citation_count", 0) < expected_citations:
            issues.append(
                {
                    "severity": "warning",
                    "code": "inline_citation_count_below_index",
                    "message": f"rendered inline citation count is below package citation index count: {evidence.get('inline_citation_count', 0)} < {expected_citations}",
                    "repairable": True,
                    "suggested_target": "reference_style_profile.render",
                }
            )
        if expected_citations and evidence.get("inline_citation_superscript_count", 0) < expected_citations:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "inline_citation_superscript_count_below_index",
                    "message": f"rendered superscript citation count is below package citation index count: {evidence.get('inline_citation_superscript_count', 0)} < {expected_citations}",
                    "repairable": True,
                    "suggested_target": "reference_style_profile.render",
                }
            )
        if expected_citations and expected_references and evidence.get("inline_citation_ref_field_count", 0) < expected_citations:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "inline_citation_ref_field_count_below_index",
                    "message": f"rendered REF citation field count is below package citation index count: {evidence.get('inline_citation_ref_field_count', 0)} < {expected_citations}",
                    "repairable": True,
                    "suggested_target": "reference_style_profile.render",
                }
            )

        if evidence.get("heading_count", 0) < 1:
            issues.append(
                {
                    "severity": "blocking",
                    "code": "heading_missing",
                    "message": "no heading paragraphs found for TOC",
                    "repairable": True,
                    "suggested_target": "heading_style_profile",
                }
            )
        for pattern in evidence.get("forbidden_text_present", []):
            issues.append(
                {
                    "severity": "blocking",
                    "code": "forbidden_output_text",
                    "message": f"formatted DOCX contains forbidden visible text: {pattern}",
                    "repairable": True,
                    "suggested_target": "renderer_options.forbidden_text_cleanup",
                }
            )
        for rel_id in evidence.get("unresolved_section_reference_ids", []):
            issues.append(
                {
                    "severity": "blocking",
                    "code": "section_reference_unresolved",
                    "message": f"section header/footer reference has no document relationship: {rel_id}",
                    "repairable": True,
                    "suggested_target": "section_policy.body.header_footer_donor",
                }
            )
        for part in evidence.get("missing_section_reference_parts", []):
            issues.append(
                {
                    "severity": "blocking",
                    "code": "section_reference_part_missing",
                    "message": f"section header/footer relationship target is missing from DOCX package: {part}",
                    "repairable": True,
                    "suggested_target": "section_policy.body.header_footer_donor",
                }
            )

    def _inspect_docx(self, docx_path: Path) -> dict[str, Any]:
        if not docx_path.is_file():
            return {"docx_exists": False}
        with zipfile.ZipFile(docx_path, "r") as zf:
            names = set(zf.namelist())
            document_xml = zf.read("word/document.xml")
            settings_xml = zf.read("word/settings.xml") if "word/settings.xml" in names else b""
            rels_xml = zf.read("word/_rels/document.xml.rels") if "word/_rels/document.xml.rels" in names else b""
        root = etree.fromstring(document_xml)
        settings = etree.fromstring(settings_xml) if settings_xml else None
        rel_targets: dict[str, str] = {}
        if rels_xml:
            rels_root = etree.fromstring(rels_xml)
            rel_targets = {
                str(rel.get("Id") or ""): str(rel.get("Target") or "")
                for rel in rels_root.xpath(".//rel:Relationship", namespaces=NS)
            }
        section_refs = root.xpath(".//w:sectPr/w:headerReference | .//w:sectPr/w:footerReference", namespaces=NS)
        unresolved: list[str] = []
        missing_parts: list[str] = []
        for ref in section_refs:
            rel_id = str(ref.get(f"{{{R_NS}}}id") or "")
            target = rel_targets.get(rel_id)
            if not target:
                unresolved.append(rel_id)
                continue
            target_part = target.lstrip("/")
            if not target_part.startswith("word/"):
                target_part = f"word/{target_part}"
            if target_part not in names:
                missing_parts.append(target_part)
        visible_text = "".join(root.xpath(".//w:t/text()", namespaces=NS))
        paragraphs = self._paragraph_evidence(root)
        chapter_paragraphs = [item for item in paragraphs if item.get("is_chapter_heading")]
        heading_paragraphs = root.xpath(".//w:p[w:pPr/w:pStyle[starts-with(@w:val, 'Heading') or @w:val='TOCHeading']]", namespaces=NS)
        heading_count = max(len(heading_paragraphs), len(chapter_paragraphs))
        first_chapter_after_section_break = bool(chapter_paragraphs and self._has_boundary_before(paragraphs, int(chapter_paragraphs[0]["index"]), allow_page_break=False, allow_section_break=True))
        chapter_boundary_missing = []
        for chapter in chapter_paragraphs[1:]:
            if not self._has_boundary_before(paragraphs, int(chapter["index"]), allow_page_break=True, allow_section_break=True):
                chapter_boundary_missing.append({"index": chapter["index"], "text": chapter["text"]})
        toc_static_entry_count = self._toc_static_entry_count(paragraphs)
        toc_static_pageref_count = len(root.xpath(".//w:p[preceding-sibling::w:p[w:pPr/w:pStyle[@w:val='TOCHeading'] or normalize-space(string(.))='目 录' or normalize-space(string(.))='目录'] and .//w:instrText[contains(., 'PAGEREF Phase111TocTarget')]]", namespaces=NS))
        toc_pageref_visible_pages = self._toc_pageref_visible_pages(root)
        toc_bookmark_target_count = len(root.xpath(".//w:bookmarkStart[starts-with(@w:name, 'Phase111TocTarget')]", namespaces=NS))
        page_break_count = len(root.xpath('.//w:br[@w:type="page"]', namespaces=NS))
        page_break_before_count = len(root.xpath(".//w:pPr/w:pageBreakBefore", namespaces=NS))
        section_break_count = len(root.xpath(".//w:pPr/w:sectPr", namespaces=NS))
        rendered_source_table_count = len(root.xpath(".//w:tbl[w:tblPr/w:tblCaption[starts-with(@w:val, 'phase111:table:')]]", namespaces=NS))
        rendered_source_image_count = len(root.xpath(".//a:blip[starts-with(@r:embed, 'rIdPhase111Image')]", namespaces={**NS, "a": "http://schemas.openxmlformats.org/drawingml/2006/main"}))
        rendered_figure_caption_count = len([item for item in paragraphs if self._is_figure_caption(item.get("text", ""))])
        rendered_equation_count = len(root.xpath(".//m:oMath", namespaces=NS))
        equation_placeholder_count = visible_text.count("公式占位：")
        reference_item_count = self._reference_item_count(paragraphs)
        inline_citation_count = self._inline_citation_count(paragraphs)
        reference_bookmark_count = len(root.xpath(".//w:bookmarkStart[starts-with(@w:name, 'Phase111Ref')]", namespaces=NS))
        inline_citation_ref_field_count = len(root.xpath(".//w:instrText[contains(., 'REF Phase111Ref')]", namespaces=NS))
        inline_citation_superscript_count = self._inline_citation_superscript_count(root)
        return {
            "docx_exists": True,
            "toc_field_present": bool(root.xpath(".//w:instrText[contains(., 'TOC')]", namespaces=NS)),
            "dirty_field_present": bool(root.xpath(".//w:fldChar[@w:dirty='true']", namespaces=NS)),
            "update_fields_on_open": bool(settings is not None and settings.xpath("./w:updateFields[@w:val='true' or @w:val='1']", namespaces=NS)),
            "section_break_present": bool(section_break_count),
            "section_break_count": section_break_count,
            "page_break_count": page_break_count,
            "page_break_before_count": page_break_before_count,
            "page_boundary_count": page_break_count + page_break_before_count + section_break_count,
            "heading_count": heading_count,
            "chapter_heading_count": len(chapter_paragraphs),
            "first_chapter_after_section_break": first_chapter_after_section_break,
            "chapter_boundary_missing": chapter_boundary_missing,
            "toc_static_entry_count": toc_static_entry_count,
            "toc_static_pageref_count": toc_static_pageref_count,
            "toc_pageref_visible_pages": toc_pageref_visible_pages,
            "toc_pageref_all_visible_pages_are_one": bool(toc_pageref_visible_pages)
            and len(set(toc_pageref_visible_pages)) == 1
            and toc_pageref_visible_pages[0] == "1",
            "toc_bookmark_target_count": toc_bookmark_target_count,
            "table_count": len(root.xpath(".//w:tbl", namespaces=NS)),
            "image_count": len(root.xpath(".//w:drawing", namespaces=NS)),
            "rendered_source_table_count": rendered_source_table_count,
            "rendered_source_image_count": rendered_source_image_count,
            "rendered_figure_caption_count": rendered_figure_caption_count,
            "rendered_equation_count": rendered_equation_count,
            "equation_placeholder_count": equation_placeholder_count,
            "reference_item_count": reference_item_count,
            "reference_bookmark_count": reference_bookmark_count,
            "inline_citation_count": inline_citation_count,
            "inline_citation_ref_field_count": inline_citation_ref_field_count,
            "inline_citation_superscript_count": inline_citation_superscript_count,
            "section_header_footer_reference_count": len(section_refs),
            "unresolved_section_reference_ids": unresolved,
            "missing_section_reference_parts": missing_parts,
            "forbidden_text_present": [
                pattern for pattern in FORBIDDEN_OUTPUT_TEXT_PATTERNS if pattern in visible_text
            ],
            "paragraphs": paragraphs,
        }

    def _slot_expectations(self, template_profile_payload: dict[str, Any]) -> dict[str, Any]:
        front_slot_profile = (
            template_profile_payload.get("front_slot_profile")
            if isinstance(template_profile_payload.get("front_slot_profile"), dict)
            else {}
        )
        slots = front_slot_profile.get("slots") if isinstance(front_slot_profile.get("slots"), list) else []
        roles = [
            str(slot.get("role"))
            for slot in slots
            if isinstance(slot, dict)
            and str(slot.get("role") or "") in {"cover", "abstract_cn", "abstract_en", "toc", "body"}
        ]
        # Keep the order stable and unique.  Template profile evidence can
        # contain many front-matter implementation details; QA only needs the
        # logical slots that the renderer must preserve.
        ordered_roles: list[str] = []
        for role in roles:
            if role not in ordered_roles:
                ordered_roles.append(role)
        return {
            "expected_count": len(ordered_roles),
            "expected_roles": ordered_roles,
            "profile_summary": front_slot_profile.get("summary") if isinstance(front_slot_profile.get("summary"), dict) else {},
        }

    def _slot_evidence(self, docx_evidence: dict[str, Any], slot_expectations: dict[str, Any]) -> dict[str, Any]:
        expected_roles = list(slot_expectations.get("expected_roles") or [])
        paragraphs = docx_evidence.get("paragraphs") if isinstance(docx_evidence.get("paragraphs"), list) else []
        first_content_index = self._first_content_paragraph_index(paragraphs)
        role_positions: dict[str, int] = {}
        if "cover" in expected_roles and first_content_index is not None:
            role_positions["cover"] = first_content_index
        for item in paragraphs:
            role = self._front_slot_role_for_paragraph(item)
            if role and role not in role_positions:
                candidate_index = int(item.get("index", 0))
                if (
                    role == "abstract_cn"
                    and "cover" in role_positions
                    and candidate_index <= role_positions["cover"]
                    and not item.get("has_page_break_before")
                    and not item.get("has_page_break")
                    and not (candidate_index == role_positions["cover"] and expected_roles and expected_roles[0] == "cover")
                ):
                    continue
                role_positions[role] = candidate_index
        rendered_roles = [role for role in expected_roles if role in role_positions]
        missing_roles = [role for role in expected_roles if role not in role_positions]
        ordered = True
        last = -1
        for role in rendered_roles:
            current = role_positions[role]
            if current < last:
                ordered = False
                break
            last = current
        boundary_issues: list[dict[str, Any]] = []
        for role in rendered_roles:
            if role == "cover":
                continue
            index = role_positions[role]
            previous_role = None
            previous_index = None
            role_order_index = expected_roles.index(role) if role in expected_roles else -1
            for candidate in reversed(expected_roles[:role_order_index]):
                if candidate in role_positions:
                    previous_role = candidate
                    previous_index = role_positions[candidate]
                    break
            if previous_role == "cover" and previous_index == index:
                continue
            boundary_ok = self._has_boundary_before(
                paragraphs,
                index,
                allow_page_break=True,
                allow_section_break=(role == "body"),
            )
            if not boundary_ok:
                boundary_issues.append({"role": role, "index": index, "reason": "missing_page_or_section_boundary"})
        return {
            "expected_count": len(expected_roles),
            "expected_roles": expected_roles,
            "rendered_roles": rendered_roles,
            "missing_roles": missing_roles,
            "role_positions": role_positions,
            "order_pass": ordered,
            "boundary_issues": boundary_issues,
            "boundary_pass": not missing_roles and ordered and not boundary_issues,
        }

    def _first_content_paragraph_index(self, paragraphs: list[dict[str, Any]]) -> int | None:
        for item in paragraphs:
            text = str(item.get("text") or "").strip()
            if text:
                return int(item.get("index", 0))
        return None

    def _front_slot_role_for_paragraph(self, item: dict[str, Any]) -> str | None:
        text = str(item.get("text") or "").strip()
        compact = self._compact(text)
        style = str(item.get("style") or "")
        if compact in {"摘要", "中文摘要", "摘_要"} or re.fullmatch(r"摘\s*要", text):
            return "abstract_cn"
        if compact.lower() == "abstract":
            return "abstract_en"
        if item.get("is_toc_heading") or compact in {"目录"}:
            return "toc"
        if item.get("is_chapter_heading") or self._is_chapter_heading(text, style):
            return "body"
        return None


    def _package_expectations(self, manifest_payload: dict[str, Any], package_root: Path | None = None) -> dict[str, Any]:
        chapter_order = manifest_payload.get("chapter_order") if isinstance(manifest_payload.get("chapter_order"), list) else []
        reference_file = str(manifest_payload.get("reference_file") or "REFERENCES.md")
        chapter_files = [str(item) for item in chapter_order if str(item) != reference_file]
        chapter_count = len(chapter_files)
        # Renderer emits page boundaries for: Chinese abstract heading,
        # English abstract heading, TOC start, body section break, chapter gaps,
        # and references start.  Keep this as a lower bound so alternate
        # renderers can add more but not silently collapse major sections.
        min_page_boundary_count = 3 + max(0, chapter_count - 1) + (1 if chapter_count else 0)
        expectations = {
            "chapter_count": chapter_count,
            "min_page_boundary_count": min_page_boundary_count,
        }
        if package_root is not None:
            chapter_heading_count = self._expected_chapter_heading_count(package_root, chapter_files)
            table_payload = self._read_json(package_root / "table_index.json")
            figure_payload = self._read_json(package_root / "figure_index.json")
            equation_payload = self._read_json(package_root / "equation_index.json")
            reference_payload = self._read_json(package_root / "reference_index.json")
            expectations.update(
                {
                    "chapter_heading_count": chapter_heading_count,
                    "expected_table_count": self._count_index_items(table_payload, "tables"),
                    "expected_image_count": self._count_index_items(figure_payload, "figures"),
                    "expected_figure_caption_count": self._count_captioned_figures(figure_payload),
                    "expected_equation_count": self._count_index_items(equation_payload, "equations"),
                    "expected_reference_count": self._count_index_items(reference_payload, "references"),
                    "expected_inline_citation_count": self._count_index_items(reference_payload, "inline_citations"),
                }
            )
        return expectations

    def _count_captioned_figures(self, payload: dict[str, Any]) -> int:
        items = payload.get("figures") if isinstance(payload.get("figures"), list) else []
        return len([item for item in items if isinstance(item, dict) and str(item.get("caption") or "").strip()])

    def _is_figure_caption(self, text: str) -> bool:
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

    def _paragraph_evidence(self, root: Any) -> list[dict[str, Any]]:
        body = root.find(".//w:body", namespaces=NS)
        if body is None:
            return []
        result: list[dict[str, Any]] = []
        for index, child in enumerate(list(body)):
            if etree.QName(child).localname != "p":
                continue
            text = "".join(child.xpath(".//w:t/text()", namespaces=NS)).strip()
            style_nodes = child.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
            style = str(style_nodes[0]) if style_nodes else ""
            has_page_break = bool(child.xpath('.//w:br[@w:type="page"]', namespaces=NS))
            has_page_break_before = bool(child.xpath("./w:pPr/w:pageBreakBefore", namespaces=NS))
            has_section_break = bool(child.xpath("./w:pPr/w:sectPr", namespaces=NS))
            result.append(
                {
                    "index": len(result),
                    "body_index": index,
                    "text": text,
                    "style": style,
                    "has_page_break": has_page_break,
                    "has_page_break_before": has_page_break_before,
                    "has_section_break": has_section_break,
                    "is_chapter_heading": self._is_chapter_heading(text, style),
                    "is_toc_heading": style == "TOCHeading" or re.fullmatch(r"目\s*录", self._compact(text) or "") is not None,
                    "has_instr_text": bool(child.xpath(".//w:instrText", namespaces=NS)),
                    "has_toc_instr": bool(child.xpath(".//w:instrText[contains(., 'TOC')]", namespaces=NS)),
                    "has_pageref_instr": bool(child.xpath(".//w:instrText[contains(., 'PAGEREF Phase111TocTarget')]", namespaces=NS)),
                    "has_reference_bookmark": bool(child.xpath(".//w:bookmarkStart[starts-with(@w:name, 'Phase111Ref')]", namespaces=NS)),
                    "has_ref_instr": bool(child.xpath(".//w:instrText[contains(., 'REF Phase111Ref')]", namespaces=NS)),
                    "superscript_citation_count": self._paragraph_superscript_citation_count(child),
                }
            )
        return result

    def _toc_pageref_visible_pages(self, root: Any) -> list[str]:
        pages: list[str] = []
        for paragraph in root.xpath(".//w:body/w:p[.//w:instrText[contains(., 'PAGEREF Phase111TocTarget')]]", namespaces=NS):
            children = list(paragraph)
            for index, child in enumerate(children):
                instr = " ".join(child.xpath(".//w:instrText/text()", namespaces=NS))
                if "PAGEREF Phase111TocTarget" not in instr:
                    continue
                separate = -1
                end = -1
                for cursor in range(index + 1, len(children)):
                    fld_type = self._field_char_type(children[cursor])
                    if fld_type == "separate":
                        separate = cursor
                    elif separate >= 0 and fld_type == "end":
                        end = cursor
                        break
                if separate >= 0 and end >= 0:
                    text = "".join(
                        node.text or ""
                        for item in children[separate + 1 : end]
                        for node in item.xpath(".//w:t", namespaces=NS)
                    ).strip()
                    if text:
                        pages.append(text)
                break
        return pages

    def _field_char_type(self, run: Any) -> str:
        values = run.xpath(".//w:fldChar/@w:fldCharType", namespaces=NS)
        return str(values[0]) if values else ""

    def _expected_chapter_heading_count(self, package_root: Path, chapter_files: list[str]) -> int:
        expected = 0
        inspected = 0
        for rel in chapter_files:
            path = package_root / rel
            if not path.is_file():
                continue
            inspected += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            heading = self._first_markdown_heading(text)
            if heading and self._is_chapter_heading(heading, "Heading1"):
                expected += 1
        # If files could not be inspected, keep the legacy manifest-derived
        # expectation.  If they were inspected, exclude non-chapter back matter
        # such as 致谢 from the chapter-heading invariant.
        return expected if inspected else len(chapter_files)

    def _first_markdown_heading(self, text: str) -> str:
        for line in text.splitlines():
            match = re.match(r"^\s*#\s+(.+?)\s*$", line)
            if match:
                return match.group(1).strip()
        return ""

    def _is_chapter_heading(self, text: str, style: str) -> bool:
        if style not in {"Heading1", "1", "标题1"} and not style.startswith("Heading1"):
            return False
        compact = re.sub(r"\s+", "", text or "")
        if re.match(r"^第[一二三四五六七八九十百零〇\d]+章", compact):
            return True
        if re.match(r"^\d+[、.．]?[^\d]", compact) and not re.fullmatch(r"摘要|Abstract|目录|参考文献", compact, flags=re.IGNORECASE):
            return True
        return False

    def _has_boundary_before(
        self,
        paragraphs: list[dict[str, Any]],
        index: int,
        *,
        allow_page_break: bool,
        allow_section_break: bool,
    ) -> bool:
        if index < 0 or index >= len(paragraphs):
            return False
        current = paragraphs[index]
        if allow_page_break and current.get("has_page_break_before"):
            return True
        scan_from = max(0, index - 5)
        for item in reversed(paragraphs[scan_from:index]):
            if allow_page_break and item.get("has_page_break"):
                return True
            if allow_section_break and item.get("has_section_break"):
                return True
            if str(item.get("text") or "").strip():
                # Stop at non-empty content; we only accept a nearby boundary,
                # not one from the previous logical section.
                break
        return False

    def _toc_static_entry_count(self, paragraphs: list[dict[str, Any]]) -> int:
        toc_index = next((int(item["index"]) for item in paragraphs if item.get("is_toc_heading")), None)
        if toc_index is None:
            return 0
        count = 0
        for item in paragraphs[toc_index + 1:]:
            if item.get("has_section_break"):
                break
            if item.get("has_toc_instr"):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            if item.get("is_chapter_heading"):
                break
            count += 1
        return count

    def _compact(self, text: str) -> str:
        return re.sub(r"\s+", "", text or "")

    def _reference_item_count(self, paragraphs: list[dict[str, Any]]) -> int:
        in_references = False
        count = 0
        for item in paragraphs:
            text = str(item.get("text") or "").strip()
            compact = re.sub(r"\s+", "", text)
            if re.fullmatch(r"参考文献|References?", compact, flags=re.IGNORECASE):
                in_references = True
                continue
            if not in_references:
                continue
            if item.get("is_chapter_heading") and count:
                break
            if re.match(r"^\[\d+\]", text):
                count += 1
        return count

    def _inline_citation_count(self, paragraphs: list[dict[str, Any]]) -> int:
        count = 0
        for item in paragraphs:
            text = str(item.get("text") or "")
            if item.get("is_toc_heading") or re.match(r"^\s*\[\d+\]", text):
                continue
            count += len(re.findall(r"\[(\d+)\]", text))
        return count

    def _inline_citation_superscript_count(self, root: Any) -> int:
        count = 0
        for run in root.xpath(".//w:r[w:rPr/w:vertAlign[@w:val='superscript']]", namespaces=NS):
            text = "".join(run.xpath(".//w:t/text()", namespaces=NS)).strip()
            if re.fullmatch(r"\[\d+\]", text):
                count += 1
        return count

    def _paragraph_superscript_citation_count(self, paragraph: Any) -> int:
        count = 0
        for run in paragraph.xpath(".//w:r[w:rPr/w:vertAlign[@w:val='superscript']]", namespaces=NS):
            text = "".join(run.xpath(".//w:t/text()", namespaces=NS)).strip()
            if re.fullmatch(r"\[\d+\]", text):
                count += 1
        return count

    def _count_index_items(self, payload: dict[str, Any], key: str) -> int:
        items = payload.get(key)
        if not isinstance(items, list):
            return 0
        return sum(1 for item in items if isinstance(item, dict))

    def _read_json(self, path: Path) -> dict[str, Any]:
        if not path or not path.is_file():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))


class Phase111RepairExecutor:
    """Execute validated repair plan actions against allowed JSON contracts."""

    def apply(
        self,
        *,
        repair_plan_json: str | Path,
        package_dir: str | Path,
        template_profile_json: str | Path | None = None,
        out_json: str | Path | None = None,
    ) -> dict[str, Any]:
        plan = Phase111RepairPlan.read_json(repair_plan_json)
        validation_issues = [issue.to_dict() for issue in plan.validation_issues()]
        applied: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        package_root = Path(package_dir)
        manifest_path = package_root / "manifest.json"
        manifest_payload = self._read_json(manifest_path)
        profile_path = Path(template_profile_json) if template_profile_json else None
        profile_payload = self._read_json(profile_path) if profile_path else {}

        if not validation_issues:
            for index, repair in enumerate(plan.repairs):
                target = repair.target.strip()
                try:
                    if target.startswith(("pagination_policy", "toc", "toc_policy", "table_policy", "section_policy")):
                        key = target.replace("toc_policy", "toc").split(".")
                        self._set_nested(manifest_payload, key, repair.value, repair.action)
                        applied.append({"index": index, "target": target, "action": repair.action, "file": str(manifest_path)})
                    elif target.startswith(
                        (
                            "heading_style_profile",
                            "figure_style_profile",
                            "reference_style_profile",
                            "equation_policy",
                            "renderer_options",
                            "word_field_refresh_options",
                        )
                    ) and profile_path:
                        key = target.split(".")
                        self._set_nested(profile_payload, key, repair.value, repair.action)
                        applied.append({"index": index, "target": target, "action": repair.action, "file": str(profile_path)})
                    else:
                        skipped.append({"index": index, "target": target, "reason": "no writable target file for repair"})
                except Exception as exc:  # noqa: BLE001 - repair executor reports structured failure.
                    skipped.append({"index": index, "target": target, "reason": str(exc)})
            Phase111Manifest.from_dict(manifest_payload).write_json(manifest_path)
            if profile_path and profile_payload:
                profile_path.write_text(json.dumps(profile_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        status = "FAIL" if validation_issues else ("WARN" if skipped else "PASS")
        result = {
            "schema_version": PHASE111_REPAIR_EXECUTION_SCHEMA_VERSION,
            "status": status,
            "repair_plan_json": str(repair_plan_json),
            "package_dir": str(package_root),
            "template_profile_json": str(profile_path) if profile_path else None,
            "validation_issues": validation_issues,
            "applied": applied,
            "skipped": skipped,
            "summary": {
                "repair_count": len(plan.repairs),
                "applied_count": len(applied),
                "skipped_count": len(skipped),
                "validation_issue_count": len(validation_issues),
            },
        }
        if out_json is not None:
            Path(out_json).parent.mkdir(parents=True, exist_ok=True)
            Path(out_json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _set_nested(self, payload: dict[str, Any], keys: list[str], value: Any, action: str) -> None:
        if not keys:
            return
        target = payload
        for key in keys[:-1]:
            if key not in target or not isinstance(target.get(key), dict):
                target[key] = {}
            target = target[key]
        final_key = keys[-1]
        if action in {"set", "enable"}:
            target[final_key] = True if action == "enable" and value is None else value
        elif action == "disable":
            target[final_key] = False
        elif action == "append":
            target.setdefault(final_key, [])
            if not isinstance(target[final_key], list):
                raise ValueError(f"target is not a list: {'.'.join(keys)}")
            target[final_key].append(value)
        elif action == "remove":
            target.pop(final_key, None)
        elif action == "refresh":
            target[final_key] = value if value is not None else "refresh"
        else:
            raise ValueError(f"unsupported action: {action}")

    def _read_json(self, path: Path | None) -> dict[str, Any]:
        if path is None or not path.is_file():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))
