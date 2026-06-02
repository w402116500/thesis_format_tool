"""Source front-matter donor extraction for Phase111 visual repair.

The Phase111 renderer must never leak example front-matter text from the
format-reference document.  This helper builds a DOCX donor from the source
document before the Chinese abstract landmark so the renderer can preserve the
source cover/declaration pages while still appending normalized abstract/TOC/body
content afterward.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

from .template_analyzer import NS


class Phase111SourceFrontMatterExtractor:
    """Extract source front matter before the Chinese abstract title."""

    def extract(
        self,
        *,
        source_docx: str | Path,
        source_raw_text_json: str | Path,
        output_dir: str | Path,
        out_docx_name: str = "source_front_matter.docx",
    ) -> dict[str, Any]:
        source = Path(source_docx)
        raw_path = Path(source_raw_text_json)
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
        cn_item = next((item for item in raw.get("items", []) if item.get("role_hint") == "cn_abstract_title"), None)
        front_end_body_index = int(cn_item["body_index"]) - 1 if cn_item and cn_item.get("body_index") is not None else -1
        out_docx = out / out_docx_name
        selected_count = self._write_docx_subset(source, out_docx, end_body_index=front_end_body_index)
        result = {
            "status": "PASS" if selected_count > 0 else "WARN",
            "source_docx": str(source),
            "source_raw_text_json": str(raw_path),
            "front_matter_docx": str(out_docx),
            "summary": {
                "cn_abstract_found": cn_item is not None,
                "front_end_body_index": front_end_body_index,
                "selected_body_child_count": selected_count,
            },
        }
        (out / "source_front_matter_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _write_docx_subset(self, source: Path, out_docx: Path, *, end_body_index: int) -> int:
        with zipfile.ZipFile(source, "r") as zf:
            entries = {name: zf.read(name) for name in zf.namelist()}
        document_xml = entries.get("word/document.xml")
        if document_xml is None:
            raise FileNotFoundError("DOCX is missing word/document.xml")
        root = etree.fromstring(document_xml)
        body = root.find(".//w:body", namespaces=NS)
        selected_count = 0
        if body is not None:
            body_children = list(body)
            for child in body_children:
                body.remove(child)
            selected = body_children[: end_body_index + 1] if end_body_index >= 0 else []
            for child in selected:
                body.append(etree.fromstring(etree.tostring(child)))
                selected_count += 1
            tail_sect = self._tail_section(body_children)
            if tail_sect is not None:
                body.append(etree.fromstring(etree.tostring(tail_sect)))
        entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
        with zipfile.ZipFile(out_docx, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries.items():
                zf.writestr(name, data)
        return selected_count

    def _tail_section(self, body_children: list[Any]) -> Any | None:
        for child in reversed(body_children):
            if etree.QName(child).localname == "sectPr":
                return child
            sect_pr = child.find(".//w:sectPr", namespaces=NS)
            if sect_pr is not None:
                return sect_pr
        return None
