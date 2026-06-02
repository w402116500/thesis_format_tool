"""Deterministic DOCX format applier.

Phase 9 applies approved structured patches by `position_id`. It writes a new
DOCX package and only changes the fields named by each patch; original files are
never overwritten.
"""

from __future__ import annotations

import json
import shutil
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from tools.core.ooxml_package import OoxmlPackage
from tools.core.patch_builder import PatchSet, StructuredPatch
from tools.core.position_indexer import DocumentPositionIndex, PositionRecord
from tools.core.template_profile import NS, W_NS, _attr, _read_xml
from tools.db.database import utc_now_iso

R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
ET.register_namespace("w", W_NS)
ET.register_namespace("r", R_NS)


class FormatApplyError(RuntimeError):
    pass


@dataclass(frozen=True)
class PatchApplyResult:
    action_id: str
    position_id: str
    status: str
    message: str
    applied_at: str | None = None


@dataclass(frozen=True)
class ApplyResult:
    schema_version: int
    input_path: str
    output_path: str
    patch_results: list[PatchApplyResult] = field(default_factory=list)
    validation: dict[str, Any] | None = None
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["patch_results"] = [asdict(result) for result in self.patch_results]
        return data

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ApplyResult":
        if data.get("schema_version") != 1:
            raise ValueError("unsupported apply result schema_version")
        patch_results = [PatchApplyResult(**dict(item)) for item in data.get("patch_results", [])]
        return cls(
            schema_version=int(data["schema_version"]),
            input_path=str(data["input_path"]),
            output_path=str(data["output_path"]),
            patch_results=patch_results,
            validation=data.get("validation"),
            summary=dict(data.get("summary") or {}),
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "ApplyResult":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def noop(cls, *, input_path: str | Path, reason: str = "check_only") -> "ApplyResult":
        """Create a report-only result that never writes a modified DOCX."""

        path = str(input_path)
        return cls(
            schema_version=1,
            input_path=path,
            output_path=path,
            patch_results=[],
            validation=None,
            summary={
                "total": 0,
                "applied": 0,
                "failed": 0,
                "skipped": 0,
                "mode": reason,
            },
        )


class FormatApplier:
    def apply(
        self,
        *,
        input_docx: str | Path,
        output_docx: str | Path,
        patch_set: PatchSet,
        position_index: DocumentPositionIndex,
        result_json: str | Path | None = None,
        validate_output: bool = False,
    ) -> ApplyResult:
        input_path = Path(input_docx)
        output_path = Path(output_docx)
        if not input_path.is_file():
            raise FileNotFoundError(f"Input DOCX not found: {input_path}")
        if input_path.suffix.lower() != ".docx" or output_path.suffix.lower() != ".docx":
            raise ValueError("FormatApplier only supports .docx files")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if input_path.resolve() == output_path.resolve():
            raise ValueError("FormatApplier must not overwrite the original DOCX")

        position_map = {position.position_id: position for position in position_index.positions}
        with zipfile.ZipFile(input_path, "r") as zf:
            document_xml = _read_xml(zf, "word/document.xml")
            root = ET.fromstring(document_xml)
            paragraph_map = _paragraph_map(root)
            patch_results = self._apply_patches(root, paragraph_map, position_map, patch_set.patches)
            modified_document_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            _write_modified_package(zf, output_path, modified_document_xml)

        validation = None
        if validate_output:
            validation_result = OoxmlPackage().validate(output_path, original_docx=input_path)
            validation = {
                "ok": validation_result.ok,
                "returncode": validation_result.returncode,
                "message": validation_result.message,
            }
        result = ApplyResult(
            schema_version=1,
            input_path=str(input_path),
            output_path=str(output_path),
            patch_results=patch_results,
            validation=validation,
            summary=_summary(patch_results),
        )
        if result_json:
            result.write_json(result_json)
        return result

    def _apply_patches(
        self,
        root: ET.Element,
        paragraph_map: dict[int, ET.Element],
        position_map: dict[str, PositionRecord],
        patches: list[StructuredPatch],
    ) -> list[PatchApplyResult]:
        results: list[PatchApplyResult] = []
        seen_positions: set[tuple[str, str | None]] = set()
        prior_failure = False
        for patch in patches:
            if prior_failure and patch.risk_level in {"medium", "high"}:
                results.append(
                    _result(
                        patch,
                        "skipped",
                        "skipped high-risk patch after previous patch failure",
                    )
                )
                continue
            if patch.apply_status not in {"pending", "planned"}:
                results.append(_result(patch, "skipped", f"patch status is {patch.apply_status}"))
                continue
            if patch.operation != "apply_style" or patch.field != "style":
                results.append(_result(patch, "skipped", "unsupported apply operation"))
                continue
            key = (patch.position_id, patch.field)
            if key in seen_positions:
                results.append(_result(patch, "failed", "duplicate patch for same position and field"))
                prior_failure = True
                continue
            seen_positions.add(key)
            position = position_map.get(patch.position_id)
            if position is None or position.paragraph_index is None:
                results.append(_result(patch, "failed", f"position_id not found: {patch.position_id}"))
                prior_failure = True
                continue
            paragraph = paragraph_map.get(position.paragraph_index)
            if paragraph is None:
                results.append(_result(patch, "failed", f"paragraph index not found: {position.paragraph_index}"))
                prior_failure = True
                continue
            current_style = _paragraph_style(paragraph)
            expected_before = patch.before.get("style_id")
            if current_style != expected_before:
                results.append(
                    _result(
                        patch,
                        "failed",
                        f"before.style_id mismatch: current={current_style!r}, expected={expected_before!r}",
                    )
                )
                prior_failure = True
                continue
            target_style = patch.after.get("style_id")
            if not isinstance(target_style, str) or not target_style:
                results.append(_result(patch, "failed", "after.style_id is required"))
                prior_failure = True
                continue
            _set_paragraph_style(paragraph, target_style)
            results.append(_result(patch, "applied", f"style changed to {target_style}", applied=True))
        return results


def _write_modified_package(input_zip: zipfile.ZipFile, output_path: Path, document_xml: bytes) -> None:
    temp_output = output_path.with_suffix(output_path.suffix + ".tmp")
    try:
        with zipfile.ZipFile(temp_output, "w") as out_zip:
            for info in input_zip.infolist():
                data = document_xml if info.filename == "word/document.xml" else input_zip.read(info.filename)
                out_zip.writestr(info, data)
        shutil.move(str(temp_output), str(output_path))
    finally:
        if temp_output.exists():
            temp_output.unlink()


def _paragraph_map(root: ET.Element) -> dict[int, ET.Element]:
    body = root.find("w:body", NS)
    if body is None:
        return {}
    mapping: dict[int, ET.Element] = {}
    non_empty_index = 0
    for paragraph in body.findall("w:p", NS):
        if _paragraph_text(paragraph).strip():
            mapping[non_empty_index] = paragraph
            non_empty_index += 1
    return mapping


def _paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        if node.tag == _qn("t") and node.text:
            parts.append(node.text)
        elif node.tag == _qn("tab"):
            parts.append("\t")
        elif node.tag == _qn("br"):
            parts.append("\n")
    return "".join(parts).strip()


def _paragraph_style(paragraph: ET.Element) -> str | None:
    p_style = paragraph.find("w:pPr/w:pStyle", NS)
    return _attr(p_style, "val")


def _set_paragraph_style(paragraph: ET.Element, style_id: str) -> None:
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_qn("pPr"))
        paragraph.insert(0, p_pr)
    p_style = p_pr.find("w:pStyle", NS)
    if p_style is None:
        p_style = ET.Element(_qn("pStyle"))
        p_pr.insert(0, p_style)
    p_style.set(_qn("val"), style_id)


def _qn(local: str) -> str:
    return f"{{{W_NS}}}{local}"


def _result(patch: StructuredPatch, status: str, message: str, *, applied: bool = False) -> PatchApplyResult:
    return PatchApplyResult(
        action_id=patch.action_id,
        position_id=patch.position_id,
        status=status,
        message=message,
        applied_at=utc_now_iso() if applied else None,
    )


def _summary(results: list[PatchApplyResult]) -> dict[str, int]:
    summary = {"total": len(results), "applied": 0, "failed": 0, "skipped": 0}
    for result in results:
        summary[result.status] = summary.get(result.status, 0) + 1
    return summary
