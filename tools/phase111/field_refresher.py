"""Phase111 field refresh and PDF export wrapper."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from tools.core.pdf_preview import convert_docx_to_pdf
from tools.windows.word_fields import refresh_docx_fields

from .schemas import PHASE111_FIELD_REFRESH_RESULT_SCHEMA_VERSION

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


@dataclass(frozen=True)
class TocPageMaterializationResult:
    status: str
    changed: bool
    updated_count: int
    unresolved_count: int
    skipped: bool
    message: str
    mappings: list[dict[str, Any]]
    pdf_path: str | None = None
    error_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in {
                "status": self.status,
                "changed": self.changed,
                "updated_count": self.updated_count,
                "unresolved_count": self.unresolved_count,
                "skipped": self.skipped,
                "message": self.message,
                "mappings": self.mappings,
                "pdf_path": self.pdf_path,
                "error_type": self.error_type,
            }.items()
            if value is not None
        }


class TocPageResultMaterializer:
    """Write visible TOC PAGEREF results back into the generated DOCX.

    Word/LibreOffice may refresh field results while exporting PDF without
    saving those results into the DOCX.  Phase111 keeps real PAGEREF fields,
    but the visible fallback result must also be correct for users who open the
    generated DOCX before a field refresh happens.
    """

    def materialize(
        self,
        docx_path: str | Path,
        pdf_path: str | Path,
        *,
        out_json: str | Path | None = None,
    ) -> TocPageMaterializationResult:
        docx = Path(docx_path)
        pdf = Path(pdf_path)
        if not docx.is_file():
            raise FileNotFoundError(f"DOCX not found: {docx}")
        if not pdf.is_file():
            return self._result("SKIP", False, 0, 0, True, "TOC page materialization skipped: PDF not found", [], str(pdf), "PDF_MISSING", out_json)

        try:
            entries = self._toc_entries(docx)
        except Exception as exc:
            return self._result("WARN", False, 0, 0, True, f"TOC page materialization skipped: cannot inspect DOCX ({exc})", [], str(pdf), exc.__class__.__name__, out_json)
        if not entries:
            return self._result("SKIP", False, 0, 0, True, "TOC page materialization skipped: no Phase111 PAGEREF entries", [], str(pdf), None, out_json)

        pages = self._extract_pdf_pages(pdf)
        if not pages:
            return self._result("WARN", False, 0, len(entries), True, "TOC page materialization skipped: PDF text extraction unavailable", entries, str(pdf), "PDF_TEXT_UNAVAILABLE", out_json)

        mappings: list[dict[str, Any]] = []
        updates: dict[str, str] = {}
        unresolved = 0
        for entry in entries:
            page = self._find_target_page(entry, pages)
            mapped = dict(entry)
            if page:
                mapped["resolved_page"] = page["page_label"]
                mapped["resolved_physical_page"] = page["physical_page"]
                updates[str(entry["bookmark_name"])] = str(page["page_label"])
            else:
                unresolved += 1
                mapped["resolved_page"] = None
            mappings.append(mapped)

        changed = False
        updated_count = 0
        if updates:
            changed, updated_count = self._rewrite_docx_pageref_results(docx, updates)
        status = "PASS" if updated_count and unresolved == 0 else ("WARN" if unresolved else "SKIP")
        message = (
            f"TOC PAGEREF visible page results materialized: {updated_count} updated"
            if updated_count
            else "TOC PAGEREF visible page results already current or no mappings found"
        )
        return self._result(status, changed, updated_count, unresolved, False, message, mappings, str(pdf), None, out_json)

    def _result(
        self,
        status: str,
        changed: bool,
        updated_count: int,
        unresolved_count: int,
        skipped: bool,
        message: str,
        mappings: list[dict[str, Any]],
        pdf_path: str | None,
        error_type: str | None,
        out_json: str | Path | None,
    ) -> TocPageMaterializationResult:
        result = TocPageMaterializationResult(
            status=status,
            changed=changed,
            updated_count=updated_count,
            unresolved_count=unresolved_count,
            skipped=skipped,
            message=message,
            mappings=mappings,
            pdf_path=pdf_path,
            error_type=error_type,
        )
        if out_json is not None:
            Path(out_json).write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _toc_entries(self, docx_path: Path) -> list[dict[str, Any]]:
        with zipfile.ZipFile(docx_path, "r") as zf:
            document_xml = zf.read("word/document.xml")
        root = etree.fromstring(document_xml)
        bookmark_text = self._toc_bookmark_text(root)
        entries: list[dict[str, Any]] = []
        for paragraph in root.xpath(".//w:body/w:p[.//w:instrText[contains(., 'PAGEREF Phase111TocTarget')]]", namespaces=NS):
            instr = " ".join(paragraph.xpath(".//w:instrText/text()", namespaces=NS))
            match = re.search(r"PAGEREF\s+(Phase111TocTarget\d+)", instr)
            if not match:
                continue
            bookmark_name = match.group(1)
            label = self._toc_entry_label(paragraph, bookmark_name)
            result_text = self._toc_entry_result_text(paragraph, bookmark_name)
            target_text = bookmark_text.get(bookmark_name) or label
            entries.append(
                {
                    "bookmark_name": bookmark_name,
                    "label": label,
                    "target_text": target_text,
                    "current_page": result_text,
                }
            )
        return entries

    def _toc_bookmark_text(self, root: etree._Element) -> dict[str, str]:
        result: dict[str, str] = {}
        for bookmark in root.xpath(".//w:bookmarkStart[starts-with(@w:name, 'Phase111TocTarget')]", namespaces=NS):
            name = str(bookmark.get(f"{{{W_NS}}}name") or "")
            paragraph = bookmark.getparent()
            while paragraph is not None and etree.QName(paragraph).localname != "p":
                paragraph = paragraph.getparent()
            if name and paragraph is not None:
                result[name] = "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip()
        return result

    def _toc_entry_label(self, paragraph: etree._Element, bookmark_name: str) -> str:
        values: list[str] = []
        for child in list(paragraph):
            if etree.QName(child).localname != "r":
                continue
            instr = " ".join(child.xpath(".//w:instrText/text()", namespaces=NS))
            if bookmark_name in instr:
                break
            values.extend(child.xpath(".//w:t/text()", namespaces=NS))
        return "".join(values).strip()

    def _toc_entry_result_text(self, paragraph: etree._Element, bookmark_name: str) -> str:
        values = self._pageref_result_text_nodes(paragraph, bookmark_name)
        return "".join(node.text or "" for node in values).strip()

    def _extract_pdf_pages(self, pdf_path: Path) -> list[dict[str, Any]]:
        executable = shutil.which("pdftotext") or shutil.which("pdftotext.exe")
        if not executable:
            return []
        try:
            completed = subprocess.run(
                [executable, "-layout", str(pdf_path), "-"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return []
        if completed.returncode != 0 or not completed.stdout:
            return []
        pages: list[dict[str, Any]] = []
        for index, text in enumerate(completed.stdout.split("\f"), start=1):
            if not text.strip():
                continue
            pages.append({"physical_page": index, "page_label": self._page_label(text, index), "text": text})
        return pages

    def _page_label(self, page_text: str, physical_page: int) -> str:
        for line in reversed([item.strip() for item in page_text.splitlines() if item.strip()]):
            if len(line) > 24:
                continue
            match = re.fullmatch(r"[-–—]?\s*([0-9ivxlcdmIVXLCDM]+)\s*[-–—]?", line)
            if match:
                return match.group(1)
        return str(physical_page)

    def _find_target_page(self, entry: dict[str, Any], pages: list[dict[str, Any]]) -> dict[str, Any] | None:
        target = self._compact_text(str(entry.get("target_text") or entry.get("label") or ""))
        if not target:
            return None
        best: tuple[int, int, dict[str, Any]] | None = None
        for page in pages:
            text = str(page.get("text") or "")
            if self._looks_like_toc_page(text):
                continue
            score = self._target_match_score(target, text)
            if score <= 0:
                continue
            candidate = (score, -int(page.get("physical_page", 0) or 0), page)
            if best is None or candidate > best:
                best = candidate
        return best[2] if best else None

    def _target_match_score(self, target: str, page_text: str) -> int:
        page_compact = self._compact_text(page_text)
        if target not in page_compact:
            return 0
        best = 10
        for line in page_text.splitlines():
            line_compact = self._compact_text(line)
            if not line_compact:
                continue
            if line_compact == target:
                best = max(best, 100)
            elif line_compact.startswith(target) and len(line_compact) <= len(target) + 24:
                best = max(best, 80)
        return best

    def _looks_like_toc_page(self, page_text: str) -> bool:
        compact = self._compact_text(page_text)
        if re.search(r"(^|[\s　])目\s*录($|[\s　])", page_text):
            return True
        dot_leader_lines = 0
        for line in page_text.splitlines():
            dot_count = line.count(".") + line.count("·") + line.count("…")
            if dot_count >= 8:
                dot_leader_lines += 1
        return dot_leader_lines >= 3 or ("目录" in compact and dot_leader_lines >= 1)

    def _compact_text(self, text: str) -> str:
        normalized = unicodedata.normalize("NFKC", str(text or "")).lower()
        return re.sub(r"\s+", "", normalized)

    def _rewrite_docx_pageref_results(self, docx_path: Path, updates: dict[str, str]) -> tuple[bool, int]:
        with zipfile.ZipFile(docx_path, "r") as zf:
            entries = {name: zf.read(name) for name in zf.namelist()}
        root = etree.fromstring(entries["word/document.xml"])
        updated_count = 0
        changed = False
        for paragraph in root.xpath(".//w:body/w:p[.//w:instrText[contains(., 'PAGEREF Phase111TocTarget')]]", namespaces=NS):
            instr = " ".join(paragraph.xpath(".//w:instrText/text()", namespaces=NS))
            match = re.search(r"PAGEREF\s+(Phase111TocTarget\d+)", instr)
            if not match:
                continue
            bookmark_name = match.group(1)
            page = updates.get(bookmark_name)
            if not page:
                continue
            nodes = self._pageref_result_text_nodes(paragraph, bookmark_name)
            if not nodes:
                if self._insert_pageref_result_run(paragraph, bookmark_name, page):
                    updated_count += 1
                    changed = True
                continue
            current = "".join(node.text or "" for node in nodes).strip()
            if current == page:
                continue
            nodes[0].text = page
            for extra in nodes[1:]:
                extra.text = ""
            updated_count += 1
            changed = True
        if changed:
            entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
            tmp_path = docx_path.with_name(f"{docx_path.stem}.toc-materialized.tmp.docx")
            with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for name, payload in entries.items():
                    zf.writestr(name, payload)
            tmp_path.replace(docx_path)
        return changed, updated_count

    def _pageref_result_text_nodes(self, paragraph: etree._Element, bookmark_name: str) -> list[etree._Element]:
        children = list(paragraph)
        instr_index = -1
        for index, child in enumerate(children):
            if etree.QName(child).localname != "r":
                continue
            instr = " ".join(child.xpath(".//w:instrText/text()", namespaces=NS))
            if bookmark_name in instr:
                instr_index = index
                break
        if instr_index < 0:
            return []
        separate_index = -1
        end_index = -1
        for index in range(instr_index + 1, len(children)):
            fld_type = self._field_char_type(children[index])
            if fld_type == "separate":
                separate_index = index
                continue
            if separate_index >= 0 and fld_type == "end":
                end_index = index
                break
        if separate_index < 0 or end_index < 0:
            return []
        nodes: list[etree._Element] = []
        for child in children[separate_index + 1 : end_index]:
            nodes.extend(child.xpath(".//w:t", namespaces=NS))
        return nodes

    def _insert_pageref_result_run(self, paragraph: etree._Element, bookmark_name: str, page: str) -> bool:
        children = list(paragraph)
        instr_index = -1
        for index, child in enumerate(children):
            instr = " ".join(child.xpath(".//w:instrText/text()", namespaces=NS))
            if bookmark_name in instr:
                instr_index = index
                break
        if instr_index < 0:
            return False
        end_index = -1
        for index in range(instr_index + 1, len(children)):
            if self._field_char_type(children[index]) == "end":
                end_index = index
                break
        if end_index < 0:
            return False
        run = etree.Element(f"{{{W_NS}}}r")
        text = etree.SubElement(run, f"{{{W_NS}}}t")
        text.text = page
        paragraph.insert(end_index, run)
        return True

    def _field_char_type(self, run: etree._Element) -> str:
        values = run.xpath(".//w:fldChar/@w:fldCharType", namespaces=NS)
        return str(values[0]) if values else ""


@dataclass(frozen=True)
class Phase111FieldRefreshOptions:
    refresh_fields: bool = True
    export_pdf: bool = True
    prefer_word_pdf: bool = True
    materialize_toc_page_results: bool = False
    timeout_seconds: int = 120
    soffice_path: str | Path | None = None


class Phase111FieldRefresher:
    """Best-effort Word field refresh and PDF export for rendered DOCX."""

    def refresh_and_export(
        self,
        docx_path: str | Path,
        output_dir: str | Path,
        *,
        options: Phase111FieldRefreshOptions | None = None,
    ) -> dict[str, Any]:
        options = options or Phase111FieldRefreshOptions()
        source = Path(docx_path)
        if not source.is_file():
            raise FileNotFoundError(f"DOCX not found: {source}")
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)

        structural = self._inspect_field_state(source)
        refresh_result = refresh_docx_fields(
            source,
            enabled=options.refresh_fields,
            timeout_seconds=options.timeout_seconds,
        )
        toc_materialization: dict[str, Any] = {
            "status": "SKIP",
            "changed": False,
            "updated_count": 0,
            "unresolved_count": 0,
            "skipped": True,
            "message": "TOC page result materialization not run",
        }
        if options.export_pdf:
            pdf_result = convert_docx_to_pdf(
                source,
                output_dir=out,
                prefer_word=options.prefer_word_pdf,
                soffice_path=options.soffice_path,
                timeout_seconds=options.timeout_seconds,
            )
            pdf_payload = pdf_result.to_dict()
            pdf_path = pdf_payload.get("pdf_path")
            if options.materialize_toc_page_results and pdf_payload.get("ok") and pdf_path and Path(str(pdf_path)).is_file():
                toc_materialization = TocPageResultMaterializer().materialize(
                    source,
                    Path(str(pdf_path)),
                    out_json=out / "toc_page_materialization.json",
                ).to_dict()
                if toc_materialization.get("changed"):
                    refreshed_pdf_result = convert_docx_to_pdf(
                        source,
                        output_dir=out,
                        prefer_word=options.prefer_word_pdf,
                        soffice_path=options.soffice_path,
                        timeout_seconds=options.timeout_seconds,
                    )
                    refreshed_payload = refreshed_pdf_result.to_dict()
                    pdf_payload = {
                        **refreshed_payload,
                        "pre_materialization_export": pdf_payload,
                    }
        else:
            pdf_payload = {
                "ok": False,
                "skipped": True,
                "source_docx": str(source),
                "pdf_path": None,
                "message": "PDF export disabled",
                "error_type": "DISABLED",
            }

        status = "PASS" if refresh_result.ok and bool(pdf_payload.get("ok")) else "WARN"
        if not options.refresh_fields and not options.export_pdf:
            status = "PASS"
        result = {
            "schema_version": PHASE111_FIELD_REFRESH_RESULT_SCHEMA_VERSION,
            "status": status,
            "docx_path": str(source),
            "output_dir": str(out),
            "field_state": structural,
            "word_refresh": refresh_result.to_dict(),
            "pdf_export": pdf_payload,
            "summary": {
                "toc_field_present": structural.get("toc_field_present", False),
                "dirty_field_present": structural.get("dirty_field_present", False),
                "update_fields_on_open": structural.get("update_fields_on_open", False),
                "word_refresh_ok": refresh_result.ok,
                "word_refresh_skipped": refresh_result.skipped,
                "pdf_export_ok": bool(pdf_payload.get("ok")),
                "pdf_export_skipped": bool(pdf_payload.get("skipped")),
                "pdf_path": pdf_payload.get("pdf_path"),
                "toc_page_materialization_status": toc_materialization.get("status"),
                "toc_page_materialization_changed": bool(toc_materialization.get("changed")),
                "toc_page_materialization_updated_count": int(toc_materialization.get("updated_count", 0) or 0),
                "toc_page_materialization_unresolved_count": int(toc_materialization.get("unresolved_count", 0) or 0),
            },
            "toc_page_materialization": toc_materialization,
        }
        (out / "field_refresh_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _inspect_field_state(self, docx_path: Path) -> dict[str, Any]:
        with zipfile.ZipFile(docx_path, "r") as zf:
            document_xml = zf.read("word/document.xml")
            settings_xml = zf.read("word/settings.xml") if "word/settings.xml" in zf.namelist() else b""
        document = etree.fromstring(document_xml)
        settings = etree.fromstring(settings_xml) if settings_xml else None
        toc_instr = document.xpath(".//w:instrText[contains(., 'TOC')]", namespaces=NS)
        dirty_fields = document.xpath(".//w:fldChar[@w:dirty='true']", namespaces=NS)
        update_fields = []
        if settings is not None:
            update_fields = settings.xpath("./w:updateFields[@w:val='true' or @w:val='1']", namespaces=NS)
        return {
            "toc_field_present": bool(toc_instr),
            "toc_field_count": len(toc_instr),
            "dirty_field_present": bool(dirty_fields),
            "dirty_field_count": len(dirty_fields),
            "update_fields_on_open": bool(update_fields),
        }
