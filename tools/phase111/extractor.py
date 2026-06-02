"""Phase111 DOCX/PDF evidence extractor.

This module implements Phase111-A2 from the AI-first Markdown plan.  It does
not decide final formatting and it does not rewrite thesis content.  Its job is
to create deterministic, auditable evidence for the later AI Markdown package:

* raw DOCX text/items in document order;
* table cell text snapshots;
* extracted package images;
* extracted Office Math XML snippets;
* optional DOCX -> PDF conversion and page text/image evidence.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from tools.core.pdf_preview import convert_docx_to_pdf

from .schemas import (
    PHASE111_DOCX_RAW_TEXT_SCHEMA_VERSION,
    PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
    Phase111ExtractionResult,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
V_NS = "urn:schemas-microsoft-com:vml"

NS = {
    "w": W_NS,
    "m": M_NS,
    "r": R_NS,
    "rel": REL_NS,
    "ct": CT_NS,
    "a": A_NS,
    "v": V_NS,
}


@dataclass(frozen=True)
class Phase111ExtractorOptions:
    """Options for the neutral extraction step."""

    document_id: str = "source"
    convert_pdf: bool = False
    render_pages: bool = False
    prefer_word: bool = True
    timeout_seconds: int = 120
    soffice_path: str | Path | None = None


class Phase111Extractor:
    """Extract neutral DOCX/PDF evidence for Phase111."""

    def extract_docx(
        self,
        docx_path: str | Path,
        output_dir: str | Path,
        *,
        document_id: str = "source",
        convert_pdf: bool = False,
        render_pages: bool = False,
        prefer_word: bool = True,
        timeout_seconds: int = 120,
        soffice_path: str | Path | None = None,
    ) -> Phase111ExtractionResult:
        options = Phase111ExtractorOptions(
            document_id=document_id,
            convert_pdf=convert_pdf,
            render_pages=render_pages,
            prefer_word=prefer_word,
            timeout_seconds=timeout_seconds,
            soffice_path=soffice_path,
        )
        return self.extract(docx_path, output_dir, options=options)

    def extract(
        self,
        docx_path: str | Path,
        output_dir: str | Path,
        *,
        options: Phase111ExtractorOptions | None = None,
    ) -> Phase111ExtractionResult:
        options = options or Phase111ExtractorOptions()
        source = Path(docx_path)
        if not source.is_file():
            raise FileNotFoundError(f"DOCX not found: {source}")
        if source.suffix.lower() != ".docx":
            raise ValueError("Phase111Extractor only supports .docx input")

        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "pages").mkdir(parents=True, exist_ok=True)
        (out / "assets" / "images").mkdir(parents=True, exist_ok=True)
        (out / "assets" / "tables").mkdir(parents=True, exist_ok=True)
        (out / "assets" / "equations").mkdir(parents=True, exist_ok=True)

        warnings: list[str] = []
        images = self._extract_images(source, out / "assets" / "images")
        equations = self._extract_equations(source, out / "assets" / "equations")
        raw_docx_path = out / f"{options.document_id}_docx_raw_text.json"
        raw_payload = self._extract_docx_raw_text(
            source,
            document_id=options.document_id,
            images=images,
            equations=equations,
        )
        self._write_json(raw_docx_path, raw_payload)

        pdf_payload = self._extract_optional_pdf(source, out, options, warnings)

        summary = {
            **raw_payload.get("summary", {}),
            "image_count": len(images),
            "equation_count": len(equations),
            "pdf_converted": bool(pdf_payload.get("conversion", {}).get("ok")),
            "pdf_page_count": int(pdf_payload.get("page_text", {}).get("summary", {}).get("page_count", 0) or 0),
        }
        artifacts = {
            "docx_raw_text": str(raw_docx_path),
            "images_dir": str(out / "assets" / "images"),
            "equations_dir": str(out / "assets" / "equations"),
            "images": images,
            "equations": equations,
            "pdf": pdf_payload,
        }
        status = "WARN" if warnings else "PASS"
        result = Phase111ExtractionResult(
            status=status,
            document_id=options.document_id,
            source_docx=str(source),
            output_dir=str(out),
            artifacts=artifacts,
            summary=summary,
            warnings=warnings,
        )
        result.write_json(out / "extraction_result.json")
        return result

    def _extract_docx_raw_text(
        self,
        source: Path,
        *,
        document_id: str,
        images: list[dict[str, Any]],
        equations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        document_xml = self._read_zip_bytes(source, "word/document.xml")
        root = etree.fromstring(document_xml)
        body = root.find(".//w:body", namespaces=NS)
        style_names = self._read_paragraph_style_names(source)
        document_image_rels = self._read_document_image_relationships(source)
        image_by_part = {str(image.get("original_part") or ""): image for image in images}
        items: list[dict[str, Any]] = []
        paragraphs: list[dict[str, Any]] = []
        tables: list[dict[str, Any]] = []
        paragraph_index = 0
        table_index = 0
        equation_queues = self._equation_queues(equations)

        if body is None:
            body_children: list[Any] = []
        else:
            body_children = list(body)

        for body_index, child in enumerate(body_children):
            local_name = etree.QName(child).localname
            if local_name == "p":
                text = self._text_content(child)
                xml_bytes = etree.tostring(child, encoding="utf-8")
                style_id = self._first_xpath(child, "./w:pPr/w:pStyle/@w:val")
                style_name = style_names.get(style_id or "", style_id)
                alignment = self._first_xpath(child, "./w:pPr/w:jc/@w:val")
                drawing_image_refs = self._drawing_image_refs(child, document_image_rels, image_by_part)
                numbering = self._paragraph_numbering(child)
                field_instructions = self._field_instructions(child)
                run_evidence = self._run_evidence(child)
                equation_refs = self._equation_refs(child, equation_queues)
                entry = {
                    "type": "paragraph",
                    "body_index": body_index,
                    "paragraph_index": paragraph_index,
                    "text": text,
                    "text_without_math": self._word_text_content(child),
                    "style_name": style_name,
                    "style_id": style_id,
                    "alignment": alignment,
                    "role_hint": self._role_hint(text, style_name or style_id or ""),
                    "numbering": numbering,
                    "field_instructions": field_instructions,
                    "bookmark_starts": self._bookmark_starts(child),
                    "runs": run_evidence,
                    "citation_markers": self._citation_markers(text, run_evidence),
                    "has_reference_field": any(" REF " in f" {instr} " for instr in field_instructions),
                    "has_superscript": any(run.get("vert_align") == "superscript" for run in run_evidence),
                    "contains_math": bool(child.xpath(".//m:oMath | .//m:oMathPara", namespaces=NS)),
                    "equation_refs": equation_refs,
                    "equation_ids": [ref["id"] for ref in equation_refs if ref.get("id")],
                    "contains_drawing": bool(child.xpath(".//w:drawing | .//w:pict", namespaces=NS)),
                    "drawing_image_refs": drawing_image_refs,
                    "drawing_image_ids": [ref["image_id"] for ref in drawing_image_refs if ref.get("image_id")],
                    "has_page_break": bool(child.xpath('.//w:br[@w:type="page"] | .//w:lastRenderedPageBreak', namespaces=NS)),
                    "has_section_properties": bool(child.xpath(".//w:sectPr", namespaces=NS)),
                }
                paragraphs.append(entry)
                items.append(entry)
                paragraph_index += 1
            elif local_name == "tbl":
                rows: list[list[str]] = []
                cell_equations: list[list[list[dict[str, Any]]]] = []
                for row in child.xpath("./w:tr", namespaces=NS):
                    row_values: list[str] = []
                    row_equations: list[list[dict[str, Any]]] = []
                    for cell in row.xpath("./w:tc", namespaces=NS):
                        row_values.append(self._text_content(cell))
                        row_equations.append(self._equation_refs(cell, equation_queues))
                    rows.append(row_values)
                    cell_equations.append(row_equations)
                entry = {
                    "type": "table",
                    "body_index": body_index,
                    "table_index": table_index,
                    "rows": rows,
                    "cell_equations": cell_equations,
                    "row_count": len(rows),
                    "column_count": max((len(row) for row in rows), default=0),
                    "text": "\n".join("\t".join(row) for row in rows),
                }
                tables.append(entry)
                items.append(entry)
                table_index += 1

        self._mark_contextual_figure_captions(items)
        figure_candidates = self._figure_candidates(items)

        return {
            "schema_version": PHASE111_DOCX_RAW_TEXT_SCHEMA_VERSION,
            "document_id": document_id,
            "source_docx": str(source),
            "items": items,
            "paragraphs": paragraphs,
            "tables": tables,
            "images": images,
            "equations": equations,
            "figure_candidates": figure_candidates,
            "summary": {
                "item_count": len(items),
                "paragraph_count": len(paragraphs),
                "table_count": len(tables),
                "image_count": len(images),
                "figure_candidate_count": len(figure_candidates),
                "equation_count": len(equations),
            },
        }

    def _extract_images(self, source: Path, image_dir: Path) -> list[dict[str, Any]]:
        image_dir.mkdir(parents=True, exist_ok=True)
        content_types = self._read_content_types(source)
        images: list[dict[str, Any]] = []
        with zipfile.ZipFile(source) as zf:
            image_names = [
                name
                for name in zf.namelist()
                if name.startswith("word/media/") and not name.endswith("/")
            ]
            for index, name in enumerate(sorted(image_names), start=1):
                data = zf.read(name)
                suffix = Path(name).suffix.lower() or ".bin"
                image_id = f"img_{index:03d}"
                target = image_dir / f"{image_id}{suffix}"
                target.write_bytes(data)
                images.append(
                    {
                        "id": image_id,
                        "original_part": name,
                        "path": str(target),
                        "filename": target.name,
                        "content_type": content_types.get(suffix.lstrip(".")),
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "size_bytes": len(data),
                    }
                )
        return images

    def _read_document_image_relationships(self, source: Path) -> dict[str, dict[str, str]]:
        try:
            raw = self._read_zip_bytes(source, "word/_rels/document.xml.rels")
        except KeyError:
            return {}
        root = etree.fromstring(raw)
        result: dict[str, dict[str, str]] = {}
        for rel in root.xpath(".//rel:Relationship", namespaces=NS):
            rel_id = str(rel.get("Id") or "")
            rel_type = str(rel.get("Type") or "")
            target = str(rel.get("Target") or "")
            if not rel_id or not target or not rel_type.endswith("/image"):
                continue
            result[rel_id] = {
                "relationship_id": rel_id,
                "target": target,
                "original_part": self._relationship_target_part(target),
            }
        return result

    def _relationship_target_part(self, target: str) -> str:
        value = str(target or "").replace("\\", "/")
        if not value:
            return ""
        if value.startswith("/"):
            return posixpath.normpath(value.lstrip("/"))
        return posixpath.normpath(posixpath.join("word", value))

    def _drawing_image_refs(
        self,
        paragraph: Any,
        image_rels: dict[str, dict[str, str]],
        image_by_part: dict[str, dict[str, Any]],
    ) -> list[dict[str, str]]:
        rel_ids: list[str] = []
        for value in paragraph.xpath(".//a:blip/@r:embed | .//v:imagedata/@r:id", namespaces=NS):
            rel_id = str(value or "")
            if rel_id and rel_id not in rel_ids:
                rel_ids.append(rel_id)
        refs: list[dict[str, str]] = []
        for rel_id in rel_ids:
            rel = image_rels.get(rel_id) or {}
            original_part = str(rel.get("original_part") or "")
            image = image_by_part.get(original_part) or {}
            refs.append(
                {
                    "relationship_id": rel_id,
                    "target": str(rel.get("target") or ""),
                    "original_part": original_part,
                    "image_id": str(image.get("id") or ""),
                    "filename": str(image.get("filename") or ""),
                    "sha256": str(image.get("sha256") or ""),
                }
            )
        return refs

    def _figure_candidates(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        candidates: list[dict[str, Any]] = []
        current_chapter: dict[str, Any] | None = None
        for index, item in enumerate(items):
            text = str(item.get("text") or "").strip()
            if item.get("role_hint") == "chapter_heading_candidate" and text:
                current_chapter = {
                    "body_index": item.get("body_index"),
                    "paragraph_index": item.get("paragraph_index"),
                    "text": text,
                }
            if not item.get("contains_drawing"):
                continue
            image_refs = [
                ref
                for ref in item.get("drawing_image_refs", [])
                if isinstance(ref, dict) and str(ref.get("image_id") or "").strip()
            ]
            if not image_refs:
                continue
            caption_after = self._nearby_caption(items, index, direction=1)
            caption_before = self._nearby_caption(items, index, direction=-1)
            caption = caption_after or caption_before
            for ref in image_refs:
                figure_id = f"figure_candidate_{len(candidates) + 1:03d}"
                candidates.append(
                    {
                        "id": figure_id,
                        "image_id": str(ref.get("image_id") or ""),
                        "path": str(ref.get("filename") or ""),
                        "original_part": str(ref.get("original_part") or ""),
                        "relationship_id": str(ref.get("relationship_id") or ""),
                        "sha256": str(ref.get("sha256") or ""),
                        "body_index": item.get("body_index"),
                        "paragraph_index": item.get("paragraph_index"),
                        "order": len(candidates) + 1,
                        "caption": caption.get("text") if caption else "",
                        "caption_position": caption.get("position") if caption else "",
                        "caption_body_index": caption.get("body_index") if caption else None,
                        "caption_paragraph_index": caption.get("paragraph_index") if caption else None,
                        "chapter_hint": current_chapter or {},
                    }
                )
        return candidates

    def _nearby_caption(self, items: list[dict[str, Any]], index: int, *, direction: int) -> dict[str, Any] | None:
        for offset in range(1, 4):
            candidate_index = index + direction * offset
            if candidate_index < 0 or candidate_index >= len(items):
                return None
            item = items[candidate_index]
            if item.get("type") != "paragraph":
                return None
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            if self._looks_like_contextual_figure_caption(text):
                return {
                    "text": text,
                    "position": "after" if direction > 0 else "before",
                    "body_index": item.get("body_index"),
                    "paragraph_index": item.get("paragraph_index"),
                }
            if item.get("contains_drawing"):
                return None
            if len(text) > 80 or re.search(r"[。；;]", text):
                return None
            return None
        return None

    def _extract_equations(self, source: Path, equations_dir: Path) -> list[dict[str, Any]]:
        equations_dir.mkdir(parents=True, exist_ok=True)
        try:
            document_xml = self._read_zip_bytes(source, "word/document.xml")
        except KeyError:
            return []
        root = etree.fromstring(document_xml)
        nodes = root.xpath(".//m:oMathPara | .//m:oMath[not(ancestor::m:oMathPara)]", namespaces=NS)
        equations: list[dict[str, Any]] = []
        for index, node in enumerate(nodes, start=1):
            equation_id = f"eq_{index:03d}"
            target = equations_dir / f"{equation_id}.xml"
            xml_bytes = etree.tostring(node, encoding="utf-8", pretty_print=True, xml_declaration=True)
            target.write_bytes(xml_bytes)
            math_text = "".join(str(item) for item in node.xpath(".//m:t/text()", namespaces=NS)).strip()
            equations.append(
                {
                    "id": equation_id,
                    "source_type": "omml_xml",
                    "path": str(target),
                    "filename": target.name,
                    "text": math_text,
                    "sha256": hashlib.sha256(xml_bytes).hexdigest(),
                    "size_bytes": len(xml_bytes),
                }
            )
        return equations

    def _equation_queues(self, equations: list[dict[str, Any]]) -> dict[str, Any]:
        by_sha: dict[str, list[dict[str, Any]]] = {}
        by_text: dict[str, list[dict[str, Any]]] = {}
        for equation in equations:
            if not isinstance(equation, dict):
                continue
            sha = str(equation.get("sha256") or "")
            text = str(equation.get("text") or "")
            if sha:
                by_sha.setdefault(sha, []).append(equation)
            if text:
                by_text.setdefault(text, []).append(equation)
        return {"by_sha": by_sha, "by_text": by_text, "used_ids": set()}

    def _equation_refs(self, node: Any, equation_queues: dict[str, Any]) -> list[dict[str, Any]]:
        refs: list[dict[str, Any]] = []
        for math_node in node.xpath(".//m:oMathPara | .//m:oMath[not(ancestor::m:oMathPara)]", namespaces=NS):
            equation = self._match_equation_node(math_node, equation_queues)
            if not equation:
                continue
            refs.append(
                {
                    "id": str(equation.get("id") or ""),
                    "source_type": str(equation.get("source_type") or "omml_xml"),
                    "path": str(equation.get("path") or ""),
                    "filename": str(equation.get("filename") or ""),
                    "text": str(equation.get("text") or ""),
                    "sha256": str(equation.get("sha256") or ""),
                }
            )
        return refs

    def _match_equation_node(self, math_node: Any, equation_queues: dict[str, Any]) -> dict[str, Any] | None:
        sha = self._equation_node_sha(math_node)
        text = "".join(str(item) for item in math_node.xpath(".//m:t/text()", namespaces=NS)).strip()
        by_sha = equation_queues.get("by_sha") if isinstance(equation_queues.get("by_sha"), dict) else {}
        by_text = equation_queues.get("by_text") if isinstance(equation_queues.get("by_text"), dict) else {}
        used_ids = equation_queues.get("used_ids")
        if not isinstance(used_ids, set):
            used_ids = set()
            equation_queues["used_ids"] = used_ids
        for queue in (by_sha.get(sha), by_text.get(text)):
            equation = self._pop_unused_equation(queue, used_ids)
            if equation is not None:
                return equation
        return None

    def _pop_unused_equation(self, queue: list[dict[str, Any]] | None, used_ids: set[str]) -> dict[str, Any] | None:
        if not queue:
            return None
        while queue:
            equation = queue.pop(0)
            equation_id = str(equation.get("id") or "")
            if equation_id and equation_id in used_ids:
                continue
            if equation_id:
                used_ids.add(equation_id)
            return equation
        return None

    def _equation_node_sha(self, node: Any) -> str:
        xml_bytes = etree.tostring(node, encoding="utf-8", pretty_print=True, xml_declaration=True)
        return hashlib.sha256(xml_bytes).hexdigest()

    def _extract_optional_pdf(
        self,
        source: Path,
        output_dir: Path,
        options: Phase111ExtractorOptions,
        warnings: list[str],
    ) -> dict[str, Any]:
        pdf_json = output_dir / f"{options.document_id}_pdf_page_text.json"
        if not options.convert_pdf:
            payload = {
                "conversion": {
                    "ok": False,
                    "skipped": True,
                    "message": "PDF conversion disabled for extraction",
                },
                "page_text": {
                    "schema_version": PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
                    "ok": False,
                    "skipped": True,
                    "pages": [],
                    "summary": {"page_count": 0},
                },
            }
            self._write_json(pdf_json, payload["page_text"])
            return {**payload, "page_text_json": str(pdf_json)}

        conversion = convert_docx_to_pdf(
            source,
            output_dir=output_dir / "pdf",
            prefer_word=options.prefer_word,
            soffice_path=options.soffice_path,
            timeout_seconds=options.timeout_seconds,
        )
        page_text_payload = self._extract_pdf_page_text(
            Path(conversion.pdf_path) if conversion.pdf_path else None,
            output_dir / "pages",
            render_pages=options.render_pages,
        )
        self._write_json(pdf_json, page_text_payload)
        if not conversion.ok:
            warnings.append(conversion.message)
        elif page_text_payload.get("skipped"):
            warnings.append(str(page_text_payload.get("message") or "PDF page text extraction skipped"))
        return {
            "conversion": conversion.to_dict(),
            "page_text": page_text_payload,
            "page_text_json": str(pdf_json),
        }

    def _extract_pdf_page_text(
        self,
        pdf_path: Path | None,
        pages_dir: Path,
        *,
        render_pages: bool,
    ) -> dict[str, Any]:
        if pdf_path is None or not pdf_path.is_file():
            return {
                "schema_version": PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
                "ok": False,
                "skipped": True,
                "message": "PDF file unavailable; page text extraction skipped",
                "pages": [],
                "summary": {"page_count": 0},
            }
        try:
            import fitz  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001 - optional dependency.
            return self._extract_pdf_page_text_with_poppler(
                pdf_path,
                pages_dir,
                render_pages=render_pages,
                pymupdf_error=exc,
            )

        pages_dir.mkdir(parents=True, exist_ok=True)
        pages: list[dict[str, Any]] = []
        with fitz.open(str(pdf_path)) as pdf_doc:
            for index in range(pdf_doc.page_count):
                page = pdf_doc.load_page(index)
                page_entry: dict[str, Any] = {
                    "page": index + 1,
                    "text": page.get_text("text"),
                }
                if render_pages:
                    png_path = pages_dir / f"page_{index + 1:03d}.png"
                    pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                    pixmap.save(str(png_path))
                    page_entry["image"] = str(png_path)
                pages.append(page_entry)
        return {
            "schema_version": PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
            "ok": True,
            "skipped": False,
            "provider": "pymupdf",
            "pdf_path": str(pdf_path),
            "pages": pages,
            "summary": {"page_count": len(pages)},
        }

    def _extract_pdf_page_text_with_poppler(
        self,
        pdf_path: Path,
        pages_dir: Path,
        *,
        render_pages: bool,
        pymupdf_error: Exception,
    ) -> dict[str, Any]:
        pdftotext = shutil.which("pdftotext")
        pdfinfo = shutil.which("pdfinfo")
        pdftoppm = shutil.which("pdftoppm") if render_pages else None
        if not pdftotext:
            return {
                "schema_version": PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
                "ok": False,
                "skipped": True,
                "provider": "none",
                "message": f"PyMuPDF unavailable and pdftotext unavailable; page text extraction skipped: {pymupdf_error}",
                "error_type": "PDF_TEXT_EXTRACTOR_UNAVAILABLE",
                "pdf_path": str(pdf_path),
                "pages": [],
                "summary": {"page_count": 0},
            }

        pages_dir.mkdir(parents=True, exist_ok=True)
        text_path = pages_dir / "pdftotext_layout.txt"
        try:
            completed = subprocess.run(
                [pdftotext, "-layout", str(pdf_path), str(text_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001 - fallback must report structured diagnostics.
            return {
                "schema_version": PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
                "ok": False,
                "skipped": True,
                "provider": "poppler",
                "message": f"pdftotext failed; page text extraction skipped: {exc}",
                "error_type": type(exc).__name__,
                "pdf_path": str(pdf_path),
                "pages": [],
                "summary": {"page_count": 0},
            }
        if completed.returncode != 0 or not text_path.is_file():
            return {
                "schema_version": PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
                "ok": False,
                "skipped": True,
                "provider": "poppler",
                "message": "pdftotext did not produce page text",
                "error_type": "PDFTOTEXT_FAILED",
                "pdf_path": str(pdf_path),
                "pages": [],
                "summary": {"page_count": 0},
            }

        page_texts = text_path.read_text(encoding="utf-8", errors="ignore").split("")
        if page_texts and page_texts[-1].strip() == "":
            page_texts.pop()
        page_count = self._poppler_pdf_page_count(pdf_path, pdfinfo)
        if page_count <= 0:
            page_count = len(page_texts)
        image_map: dict[int, str] = {}
        render_warning = None
        if render_pages:
            if pdftoppm:
                try:
                    subprocess.run(
                        [pdftoppm, "-png", "-r", "144", str(pdf_path), str(pages_dir / "page")],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=180,
                        check=False,
                    )
                    for image_path in sorted(pages_dir.glob("page-*.png")):
                        match = re.search(r"-(\d+)\.png$", image_path.name)
                        if match:
                            image_map[int(match.group(1))] = str(image_path)
                except Exception as exc:  # noqa: BLE001 - text evidence is still useful.
                    render_warning = f"pdftoppm failed: {exc}"
            else:
                render_warning = "pdftoppm unavailable; page image rendering skipped"

        pages: list[dict[str, Any]] = []
        total = max(page_count, len(page_texts))
        for index in range(total):
            page_entry: dict[str, Any] = {
                "page": index + 1,
                "text": page_texts[index] if index < len(page_texts) else "",
            }
            if index + 1 in image_map:
                page_entry["image"] = image_map[index + 1]
            pages.append(page_entry)
        return {
            "schema_version": PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
            "ok": True,
            "skipped": False,
            "provider": "poppler",
            "message": "PyMuPDF unavailable; extracted page evidence with Poppler",
            "pymupdf_error": str(pymupdf_error),
            **({"warning": render_warning} if render_warning else {}),
            "pdf_path": str(pdf_path),
            "pages": pages,
            "summary": {"page_count": len(pages)},
        }

    def _poppler_pdf_page_count(self, pdf_path: Path, pdfinfo: str | None) -> int:
        if not pdfinfo:
            return 0
        try:
            completed = subprocess.run(
                [pdfinfo, str(pdf_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
        except Exception:
            return 0
        match = re.search(r"^Pages:\s+(\d+)", completed.stdout, flags=re.MULTILINE)
        return int(match.group(1)) if match else 0

    def _read_content_types(self, source: Path) -> dict[str, str]:
        try:
            raw = self._read_zip_bytes(source, "[Content_Types].xml")
        except KeyError:
            return {}
        root = etree.fromstring(raw)
        result: dict[str, str] = {}
        for default in root.xpath(".//ct:Default", namespaces=NS):
            extension = str(default.get("Extension") or "").lower()
            content_type = str(default.get("ContentType") or "")
            if extension and content_type:
                result[extension] = content_type
        return result

    def _read_paragraph_style_names(self, source: Path) -> dict[str, str]:
        try:
            raw = self._read_zip_bytes(source, "word/styles.xml")
        except KeyError:
            return {}
        root = etree.fromstring(raw)
        mapping: dict[str, str] = {}
        for style in root.xpath(".//w:style[@w:type='paragraph']", namespaces=NS):
            style_id = str(style.get(f"{{{W_NS}}}styleId") or "")
            names = style.xpath("./w:name/@w:val", namespaces=NS)
            if style_id and names:
                mapping[style_id] = str(names[0])
        return mapping

    def _read_zip_bytes(self, source: Path, part_name: str) -> bytes:
        with zipfile.ZipFile(source) as zf:
            return zf.read(part_name)

    def _text_content(self, node: Any) -> str:
        return "".join(str(item) for item in node.xpath(".//w:t/text() | .//m:t/text()", namespaces=NS))

    def _word_text_content(self, node: Any) -> str:
        return "".join(str(item) for item in node.xpath(".//w:t/text()", namespaces=NS))

    def _first_xpath(self, node: Any, expression: str) -> str | None:
        values = node.xpath(expression, namespaces=NS)
        if not values:
            return None
        return str(values[0])

    def _paragraph_numbering(self, paragraph: Any) -> dict[str, str] | None:
        num_id = self._first_xpath(paragraph, "./w:pPr/w:numPr/w:numId/@w:val")
        ilvl = self._first_xpath(paragraph, "./w:pPr/w:numPr/w:ilvl/@w:val")
        if not num_id and not ilvl:
            return None
        return {
            "num_id": str(num_id or ""),
            "ilvl": str(ilvl or "0"),
        }

    def _field_instructions(self, paragraph: Any) -> list[str]:
        values = paragraph.xpath(".//w:instrText/text() | .//w:fldSimple/@w:instr", namespaces=NS)
        result: list[str] = []
        for value in values:
            text = re.sub(r"\s+", " ", str(value or "")).strip()
            if text:
                result.append(text)
        return result

    def _bookmark_starts(self, paragraph: Any) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        for node in paragraph.xpath(".//w:bookmarkStart", namespaces=NS):
            bookmark_id = str(node.get(f"{{{W_NS}}}id") or "")
            name = str(node.get(f"{{{W_NS}}}name") or "")
            if bookmark_id or name:
                result.append({"id": bookmark_id, "name": name})
        return result

    def _run_evidence(self, paragraph: Any) -> list[dict[str, str]]:
        runs: list[dict[str, str]] = []
        for run in paragraph.xpath("./w:r", namespaces=NS):
            text = "".join(str(item) for item in run.xpath(".//w:t/text()", namespaces=NS))
            instr = "".join(str(item) for item in run.xpath(".//w:instrText/text()", namespaces=NS))
            vert_align = self._first_xpath(run, "./w:rPr/w:vertAlign/@w:val") or ""
            style = self._first_xpath(run, "./w:rPr/w:rStyle/@w:val") or ""
            if text or instr or vert_align or style:
                runs.append(
                    {
                        "text": text,
                        "instr": re.sub(r"\s+", " ", instr).strip() if instr else "",
                        "vert_align": vert_align,
                        "style": style,
                    }
                )
        return runs

    def _citation_markers(self, paragraph_text: str, runs: list[dict[str, str]]) -> list[dict[str, Any]]:
        superscript_markers: set[str] = set()
        for run in runs:
            if run.get("vert_align") != "superscript":
                continue
            for match in re.finditer(r"\[(\d+)\]", str(run.get("text") or "")):
                superscript_markers.add(match.group(0))
        markers: list[dict[str, Any]] = []
        for match in re.finditer(r"\[(\d+)\]", paragraph_text or ""):
            marker = match.group(0)
            markers.append(
                {
                    "text": marker,
                    "number": int(match.group(1)),
                    "is_superscript": marker in superscript_markers,
                    "start": match.start(),
                    "end": match.end(),
                }
            )
        return markers

    def _role_hint(self, text: str, style_name: str) -> str:
        compact = re.sub(r"\s+", "", text or "")
        style_lower = (style_name or "").lower()
        if compact in {"摘要", "中文摘要", "摘□□要"} or compact.replace(" ", "") == "摘要":
            return "cn_abstract_title"
        if compact.lower() == "abstract":
            return "en_abstract_title"
        if compact in {"目录", "目□□录"}:
            return "toc_title"
        if compact == "参考文献":
            return "references_title"
        if self._looks_like_figure_caption(text):
            return "figure_caption"
        if self._looks_like_table_caption(text):
            return "table_caption"
        if re.match(r"^第[一二三四五六七八九十百零〇\d]+章", compact) and "。" not in text and len(compact) <= 40:
            return "chapter_heading_candidate"
        if self._looks_like_numeric_chapter_heading(text, style_lower):
            return "chapter_heading_candidate"
        if re.match(r"^\d+(?:\.\d+)+", compact):
            return "subheading_candidate"
        if re.search(r"\bheading\s*1\b", style_lower) or re.search(r"(^|[^0-9])标题\s*1([^0-9]|$)", style_lower):
            return "chapter_heading_candidate"
        if re.search(r"\bheading\s*2\b", style_lower) or re.search(r"(^|[^0-9])标题\s*2([^0-9]|$)", style_lower):
            return "subheading_candidate"
        if re.match(r"^\[\d+\]", compact):
            return "reference_entry_candidate"
        return "body_or_front_text"

    def _looks_like_figure_caption(self, text: str) -> bool:
        value = str(text or "").strip()
        return bool(re.match(r"^图\s*\d+(?:[.\-．]\d+)?\s+\S", value))

    def _looks_like_contextual_figure_caption(self, text: str) -> bool:
        value = str(text or "").strip()
        return self._looks_like_figure_caption(value) or self._looks_like_compact_figure_caption(value)

    def _looks_like_compact_figure_caption(self, text: str) -> bool:
        value = str(text or "").strip()
        match = re.match(r"^图\s*\d+(?:[.\-．]\d+)?(?P<title>\S.+)$", value)
        if not match:
            return False
        title = match.group("title").strip()
        if not title or title[0].isspace() or len(value) > 60:
            return False
        if re.search(r"[，,。；;：:！!？?]", title):
            return False
        return not re.match(r"^(显示|所示|可以看出|可见|给出|展示|说明)", title)

    def _mark_contextual_figure_captions(self, items: list[dict[str, Any]]) -> None:
        for index, item in enumerate(items):
            if item.get("type") != "paragraph" or item.get("role_hint") == "figure_caption":
                continue
            text = str(item.get("text") or "").strip()
            if not self._looks_like_compact_figure_caption(text):
                continue
            if self._nearby_drawing_index(items, index, direction=-1) is not None or self._nearby_drawing_index(items, index, direction=1) is not None:
                item["role_hint"] = "figure_caption"

    def _nearby_drawing_index(self, items: list[dict[str, Any]], index: int, *, direction: int) -> int | None:
        for offset in range(1, 4):
            candidate_index = index + direction * offset
            if candidate_index < 0 or candidate_index >= len(items):
                return None
            item = items[candidate_index]
            if item.get("type") != "paragraph":
                return None
            text = str(item.get("text") or "").strip()
            if item.get("contains_drawing"):
                return candidate_index
            if text:
                return None
        return None

    def _looks_like_table_caption(self, text: str) -> bool:
        value = str(text or "").strip()
        return bool(re.match(r"^表\s*\d+(?:[.\-．]\d+)?\s+\S", value))

    def _looks_like_numeric_chapter_heading(self, text: str, style_lower: str = "") -> bool:
        value = str(text or "").strip()
        compact = re.sub(r"\s+", "", value)
        if not value or "toc" in (style_lower or "") or compact.lower().startswith("toc"):
            return False
        if len(compact) > 60 or "。" in value or "：" in value or ":" in value:
            return False
        if not re.match(r"^\d+[\s\u3000]+[^\d\s]", value):
            return False
        # TOC lines commonly append a page number without a tab/leader, e.g. "1 绪论1".
        if re.search(r"[\u4e00-\u9fffA-Za-z]\d+$", compact):
            return False
        return True

    def _write_json(self, path: Path, payload: dict[str, Any]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
