"""Reference-cover-first mapper for Phase111.

The mapper applies a validated AI/human cover mapping JSON to a reference
front-matter DOCX.  First implementation scope is intentionally conservative:
ordinary paragraphs and table cells only.  Textboxes, shapes and image text are
reported as unsupported so the pipeline can fallback or fail explicitly.
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lxml import etree

from .schemas import (
    PHASE111_COVER_MAPPING_SCHEMA_VERSION,
    Phase111CoverMapping,
)
from .template_analyzer import NS


PHASE111_COVER_MAPPING_RESULT_SCHEMA_VERSION = "phase111_cover_mapping_result.v1"
SUPPORTED_REPLACE_MODES = {"paragraph_text", "table_cell_text"}


@dataclass(frozen=True)
class Phase111CoverMapperResult:
    schema_version: str = PHASE111_COVER_MAPPING_RESULT_SCHEMA_VERSION
    status: str = "PASS"
    strategy: str = ""
    output_docx: str | None = None
    mapping_json: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "strategy": self.strategy,
            "output_docx": self.output_docx,
            "mapping_json": self.mapping_json,
            "summary": self.summary,
            "issues": self.issues,
        }


class Phase111CoverMapper:
    """Apply reference cover slot replacements while preserving formatting."""

    def apply(
        self,
        *,
        reference_front_docx: str | Path,
        mapping_json: str | Path,
        output_docx: str | Path,
        out_json: str | Path | None = None,
    ) -> dict[str, Any]:
        reference = Path(reference_front_docx)
        mapping_path = Path(mapping_json)
        output = Path(output_docx)
        mapping = Phase111CoverMapping.read_json(mapping_path)
        issues = [issue.to_dict() for issue in mapping.validation_issues()]
        applied: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        if mapping.strategy != "use_reference_cover":
            result = Phase111CoverMapperResult(
                status="SKIP",
                strategy=mapping.strategy,
                output_docx=None,
                mapping_json=str(mapping_path),
                summary={"reason": "strategy_not_reference_cover", "applied_count": 0},
                issues=issues,
            ).to_dict()
            return self._write_result(result, out_json)

        if issues:
            result = Phase111CoverMapperResult(
                status="FAIL",
                strategy=mapping.strategy,
                output_docx=None,
                mapping_json=str(mapping_path),
                summary={"applied_count": 0, "validation_issue_count": len(issues)},
                issues=issues,
            ).to_dict()
            return self._write_result(result, out_json)

        with zipfile.ZipFile(reference, "r") as zf:
            entries = {name: zf.read(name) for name in zf.namelist()}
        document_xml = entries.get("word/document.xml")
        if document_xml is None:
            raise FileNotFoundError("DOCX is missing word/document.xml")
        root = etree.fromstring(document_xml)

        for index, slot in enumerate(mapping.reference_slots):
            if not isinstance(slot, dict):
                continue
            mode = str(slot.get("replace_mode") or "")
            if mode in {"skip", ""}:
                skipped.append({"index": index, "slot_id": slot.get("slot_id"), "reason": "skip"})
                continue
            if mode == "unsupported":
                severity = "blocking" if bool(slot.get("required", False)) else "warning"
                skipped.append({"index": index, "slot_id": slot.get("slot_id"), "reason": "unsupported", "severity": severity})
                continue
            if mode not in SUPPORTED_REPLACE_MODES:
                skipped.append({"index": index, "slot_id": slot.get("slot_id"), "reason": f"unsupported_mode:{mode}"})
                continue
            field_name = str(slot.get("replacement_source_field") or "")
            value = self._source_field_value(mapping, field_name)
            if not value:
                skipped.append({"index": index, "slot_id": slot.get("slot_id"), "reason": "empty_source_value"})
                continue
            current_text = str(slot.get("current_text") or "")
            label = str(slot.get("label") or "")
            changed = self._replace_text(root, current_text=current_text, label=label, value=value, mode=mode)
            if changed:
                applied.append({"index": index, "slot_id": slot.get("slot_id"), "field": field_name, "mode": mode, "replacement_length": len(value)})
            else:
                severity = "blocking" if bool(slot.get("required", False)) else "warning"
                skipped.append({"index": index, "slot_id": slot.get("slot_id"), "reason": "target_not_found", "severity": severity})

        entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries.items():
                zf.writestr(name, data)

        required_missing = [item for item in skipped if item.get("severity") == "blocking"]
        safety_issues = self._safety_issues(root, mapping)
        issues.extend(required_missing)
        issues.extend(safety_issues)
        status = "FAIL" if any(item.get("severity") == "blocking" for item in issues) else ("WARN" if issues or skipped else "PASS")
        result = Phase111CoverMapperResult(
            status=status,
            strategy=mapping.strategy,
            output_docx=str(output),
            mapping_json=str(mapping_path),
            summary={
                "applied_count": len(applied),
                "skipped_count": len(skipped),
                "issue_count": len(issues),
                "schema_version": PHASE111_COVER_MAPPING_SCHEMA_VERSION,
            },
            issues=issues,
        ).to_dict()
        result["applied"] = applied
        result["skipped"] = skipped
        return self._write_result(result, out_json)

    def _source_field_value(self, mapping: Phase111CoverMapping, field_name: str) -> str:
        raw = mapping.source_fields.get(field_name)
        if isinstance(raw, dict):
            return str(raw.get("value") or "")
        return str(raw or "")

    def _replace_text(self, root: Any, *, current_text: str, label: str, value: str, mode: str) -> bool:
        if mode == "table_cell_text":
            return self._replace_table_cell(root, current_text=current_text, label=label, value=value)
        containers = root.xpath(".//w:p", namespaces=NS)
        for container in containers:
            text = self._text(container)
            if current_text and current_text in text:
                self._replace_container_text(container, value)
                return True
        if label:
            for container in containers:
                text = self._text(container)
                if label and label in text:
                    self._replace_container_text(container, value)
                return True
        return False

    def _replace_table_cell(self, root: Any, *, current_text: str, label: str, value: str) -> bool:
        cells = root.xpath(".//w:tc", namespaces=NS)
        if current_text:
            for cell in cells:
                text = self._text(cell)
                if current_text in text:
                    self._replace_container_text(cell, value)
                    return True
        if not label:
            return False
        compact_label = self._compact(label)
        rows = root.xpath(".//w:tr", namespaces=NS)
        for row in rows:
            row_cells = row.xpath("./w:tc", namespaces=NS)
            for index, cell in enumerate(row_cells):
                if compact_label and compact_label in self._compact(self._text(cell)):
                    for candidate in row_cells[index + 1 :]:
                        if self._is_value_cell(candidate):
                            self._replace_container_text(candidate, value)
                            return True
                    if len(row_cells) >= 2 and row_cells[-1] is not cell:
                        self._replace_container_text(row_cells[-1], value)
                        return True
        return False

    def _is_value_cell(self, cell: Any) -> bool:
        text = self._compact(self._text(cell))
        if not text:
            return True
        if text in {"：", ":"}:
            return False
        label_markers = ["学院", "专业", "班级", "学号", "学生姓名", "指导教师", "导师职称", "完成日期"]
        return not any(marker in text for marker in label_markers)

    def _compact(self, text: str) -> str:
        return "".join(str(text or "").split())

    def _replace_container_text(self, container: Any, value: str) -> None:
        text_nodes = container.xpath(".//w:t", namespaces=NS)
        if not text_nodes:
            paragraph = etree.SubElement(container, f"{{{NS['w']}}}p")
            run = etree.SubElement(paragraph, f"{{{NS['w']}}}r")
            text = etree.SubElement(run, f"{{{NS['w']}}}t")
            text.text = value
            return
        text_nodes[0].text = value
        for node in text_nodes[1:]:
            node.text = ""

    def _safety_issues(self, root: Any, mapping: Phase111CoverMapping) -> list[dict[str, Any]]:
        text = self._text(root)
        checks = mapping.safety_checks if isinstance(mapping.safety_checks, dict) else {}
        issues: list[dict[str, Any]] = []
        for forbidden in checks.get("forbidden_text_after_replace", []) if isinstance(checks.get("forbidden_text_after_replace"), list) else []:
            if str(forbidden) and str(forbidden) in text:
                issues.append({"severity": "blocking", "code": "cover_forbidden_text_present", "message": f"forbidden cover text remains: {forbidden}"})
        for required in checks.get("required_text_after_replace", []) if isinstance(checks.get("required_text_after_replace"), list) else []:
            if str(required) and str(required) not in text:
                issues.append({"severity": "blocking", "code": "cover_required_text_missing", "message": f"required cover text missing: {required}"})
        return issues

    def _text(self, node: Any) -> str:
        return "".join(str(item) for item in node.xpath(".//w:t/text()", namespaces=NS))

    def _write_result(self, result: dict[str, Any], out_json: str | Path | None) -> dict[str, Any]:
        if out_json is not None:
            path = Path(out_json)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
