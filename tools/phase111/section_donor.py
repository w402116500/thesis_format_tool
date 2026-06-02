"""Relationship-safe section donor application for Phase111.

The template analyzer stores a body ``sectPr`` donor from the reference
document.  That XML cannot be pasted into a different DOCX package as-is when
it contains header/footer relationships, because the referenced rIds belong to
the template package.  This module copies the required header/footer parts into
the output package, creates fresh document relationships, rewrites the donor
``sectPr`` rIds, and returns a safe section property element for the renderer.
"""

from __future__ import annotations

import json
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

NS = {"w": W_NS, "r": R_NS, "rel": REL_NS, "ct": CT_NS}

HEADER_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/header"
FOOTER_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer"


@dataclass
class Phase111SectionDonorResult:
    status: str
    section: Any | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "summary": self.summary,
            "issues": self.issues,
        }


class Phase111SectionDonorApplier:
    """Apply a template section donor to an output DOCX package safely."""

    def apply(
        self,
        *,
        entries: dict[str, bytes],
        donor_json: str | Path,
        prefix: str = "Body",
    ) -> Phase111SectionDonorResult:
        donor_path = Path(donor_json)
        if not donor_path.is_file():
            return Phase111SectionDonorResult("SKIP", issues=[{"code": "donor_missing", "path": str(donor_path)}])
        try:
            donor = json.loads(donor_path.read_text(encoding="utf-8"))
            section_xml = str(donor.get("section_xml") or "")
            template_docx = Path(str(donor.get("source_template_docx") or ""))
            if not section_xml:
                return Phase111SectionDonorResult("SKIP", issues=[{"code": "section_xml_missing"}])
            if not template_docx.is_file():
                return Phase111SectionDonorResult("SKIP", issues=[{"code": "template_docx_missing", "path": str(template_docx)}])
            section = etree.fromstring(section_xml.encode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - structured issue for caller.
            return Phase111SectionDonorResult("FAIL", issues=[{"code": "donor_parse_failed", "message": str(exc)}])

        with zipfile.ZipFile(template_docx, "r") as template_zip:
            template_rels = self._read_rels(template_zip, "word/_rels/document.xml.rels")
            copied_parts: list[str] = []
            new_relationships: list[dict[str, str]] = []
            remapped: dict[str, str] = {}
            issues: list[dict[str, Any]] = []

            refs = section.xpath("./w:headerReference | ./w:footerReference", namespaces=NS)
            existing_parts = set(entries)
            for index, ref in enumerate(refs, start=1):
                old_rid = str(ref.get(f"{{{R_NS}}}id") or "")
                rel = template_rels.get(old_rid)
                if not rel:
                    issues.append({"code": "donor_relationship_missing", "old_rid": old_rid})
                    continue
                rel_type = str(rel.get("Type") or "")
                kind = "header" if rel_type.endswith("/header") else "footer" if rel_type.endswith("/footer") else "part"
                if kind not in {"header", "footer"}:
                    issues.append({"code": "donor_relationship_unsupported", "old_rid": old_rid, "type": rel_type})
                    continue
                source_part = self._resolve_part("word/document.xml", str(rel.get("Target") or ""))
                if source_part not in template_zip.namelist():
                    issues.append({"code": "donor_part_missing", "old_rid": old_rid, "part": source_part})
                    continue
                dest_part = self._unique_part(
                    existing_parts,
                    f"word/{kind}Phase111{prefix}{index}.xml",
                )
                existing_parts.add(dest_part)
                entries[dest_part] = template_zip.read(source_part)
                copied_parts.append(dest_part)
                self._copy_part_rels_and_targets(template_zip, entries, source_part, dest_part, copied_parts, existing_parts)

                new_rid = self._unique_rel_id(entries.get("word/_rels/document.xml.rels"), f"rIdPhase111{prefix}{kind.title()}{index}")
                target = posixpath.relpath(dest_part, "word")
                new_relationships.append({"Id": new_rid, "Type": rel_type, "Target": target})
                ref.set(f"{{{R_NS}}}id", new_rid)
                remapped[old_rid] = new_rid

            entries["word/_rels/document.xml.rels"] = self._merge_document_relationships(
                entries.get("word/_rels/document.xml.rels"),
                new_relationships,
            )
            entries["[Content_Types].xml"] = self._merge_content_types(
                entries.get("[Content_Types].xml"),
                copied_parts,
            )

        status = "PASS" if not issues else ("WARN" if copied_parts else "FAIL")
        return Phase111SectionDonorResult(
            status,
            section=section if copied_parts or not refs else None,
            summary={
                "donor_json": str(donor_path),
                "source_template_docx": str(template_docx),
                "reference_count": len(refs),
                "copied_part_count": len(copied_parts),
                "copied_parts": copied_parts,
                "remapped_relationships": remapped,
                "new_relationship_count": len(new_relationships),
            },
            issues=issues,
        )

    def _copy_part_rels_and_targets(
        self,
        template_zip: zipfile.ZipFile,
        entries: dict[str, bytes],
        source_part: str,
        dest_part: str,
        copied_parts: list[str],
        existing_parts: set[str],
    ) -> None:
        source_rels_part = self._rels_part_name(source_part)
        if source_rels_part not in template_zip.namelist():
            return
        rels_xml = template_zip.read(source_rels_part)
        rels_root = etree.fromstring(rels_xml)
        source_base = posixpath.dirname(source_part)
        dest_base = posixpath.dirname(dest_part)
        for rel in rels_root.xpath(".//rel:Relationship", namespaces=NS):
            if str(rel.get("TargetMode") or "").lower() == "external":
                continue
            target = str(rel.get("Target") or "")
            source_target_part = self._resolve_part(source_part, target)
            if source_target_part in template_zip.namelist():
                dest_target_part = source_target_part
                if dest_target_part in existing_parts and entries.get(dest_target_part) != template_zip.read(source_target_part):
                    dest_target_part = self._unique_part(existing_parts, source_target_part)
                entries[dest_target_part] = template_zip.read(source_target_part)
                existing_parts.add(dest_target_part)
                copied_parts.append(dest_target_part)
                rel.set("Target", posixpath.relpath(dest_target_part, dest_base))
        dest_rels_part = self._rels_part_name(dest_part)
        entries[dest_rels_part] = etree.tostring(rels_root, encoding="utf-8", xml_declaration=True)
        copied_parts.append(dest_rels_part)

    def _read_rels(self, zf: zipfile.ZipFile, rels_part: str) -> dict[str, dict[str, str]]:
        if rels_part not in zf.namelist():
            return {}
        root = etree.fromstring(zf.read(rels_part))
        rels: dict[str, dict[str, str]] = {}
        for rel in root.xpath(".//rel:Relationship", namespaces=NS):
            rel_id = str(rel.get("Id") or "")
            rels[rel_id] = {
                "Id": rel_id,
                "Type": str(rel.get("Type") or ""),
                "Target": str(rel.get("Target") or ""),
                "TargetMode": str(rel.get("TargetMode") or ""),
            }
        return rels

    def _merge_document_relationships(self, rels_xml: bytes | None, relationships: list[dict[str, str]]) -> bytes:
        if rels_xml:
            root = etree.fromstring(rels_xml)
        else:
            root = etree.Element(f"{{{REL_NS}}}Relationships", nsmap={None: REL_NS})
        existing_ids = {str(rel.get("Id") or "") for rel in root.xpath(".//rel:Relationship", namespaces=NS)}
        for item in relationships:
            rel_id = item["Id"]
            if rel_id in existing_ids:
                continue
            rel = etree.SubElement(root, f"{{{REL_NS}}}Relationship")
            rel.set("Id", rel_id)
            rel.set("Type", item["Type"])
            rel.set("Target", item["Target"])
            existing_ids.add(rel_id)
        return etree.tostring(root, encoding="utf-8", xml_declaration=True)

    def _merge_content_types(self, content_types_xml: bytes | None, part_names: list[str]) -> bytes:
        if content_types_xml:
            root = etree.fromstring(content_types_xml)
        else:
            root = etree.Element(f"{{{CT_NS}}}Types", nsmap={None: CT_NS})
        existing_overrides = {
            str(node.get("PartName") or "")
            for node in root.xpath(".//ct:Override", namespaces=NS)
        }
        existing_defaults = {
            str(node.get("Extension") or "").lower()
            for node in root.xpath(".//ct:Default", namespaces=NS)
        }
        for part in part_names:
            if part.startswith("word/_rels/") or part.endswith(".rels"):
                if "rels" not in existing_defaults:
                    default = etree.SubElement(root, f"{{{CT_NS}}}Default")
                    default.set("Extension", "rels")
                    default.set("ContentType", "application/vnd.openxmlformats-package.relationships+xml")
                    existing_defaults.add("rels")
                continue
            content_type = self._content_type_for_part(part)
            if not content_type:
                continue
            part_name = f"/{part}"
            if part_name in existing_overrides:
                continue
            override = etree.SubElement(root, f"{{{CT_NS}}}Override")
            override.set("PartName", part_name)
            override.set("ContentType", content_type)
            existing_overrides.add(part_name)
        return etree.tostring(root, encoding="utf-8", xml_declaration=True)

    def _content_type_for_part(self, part: str) -> str | None:
        if re.fullmatch(r"word/header[^/]*\.xml", part):
            return "application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"
        if re.fullmatch(r"word/footer[^/]*\.xml", part):
            return "application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"
        ext = part.rsplit(".", 1)[-1].lower() if "." in part else ""
        return {
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "gif": "image/gif",
            "bmp": "image/bmp",
            "webp": "image/webp",
            "emf": "image/x-emf",
            "wmf": "image/x-wmf",
            "xml": "application/xml",
        }.get(ext)

    def _resolve_part(self, source_part: str, target: str) -> str:
        if target.startswith("/"):
            return target.lstrip("/")
        base = posixpath.dirname(source_part)
        return posixpath.normpath(posixpath.join(base, target))

    def _rels_part_name(self, part_name: str) -> str:
        directory = posixpath.dirname(part_name)
        filename = posixpath.basename(part_name)
        return posixpath.join(directory, "_rels", f"{filename}.rels")

    def _unique_part(self, existing: set[str], desired: str) -> str:
        if desired not in existing:
            return desired
        stem, dot, ext = desired.rpartition(".")
        stem = stem if dot else desired
        ext = f".{ext}" if dot else ""
        index = 2
        while f"{stem}_{index}{ext}" in existing:
            index += 1
        return f"{stem}_{index}{ext}"

    def _unique_rel_id(self, rels_xml: bytes | None, desired: str) -> str:
        existing: set[str] = set()
        if rels_xml:
            try:
                root = etree.fromstring(rels_xml)
                existing = {str(rel.get("Id") or "") for rel in root.xpath(".//rel:Relationship", namespaces=NS)}
            except Exception:
                existing = set()
        if desired not in existing:
            return desired
        index = 2
        while f"{desired}_{index}" in existing:
            index += 1
        return f"{desired}_{index}"
