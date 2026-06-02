"""Phase 110 PDF refresh/page-rule deliverability gate.

The gate consumes the DOCX->PDF preview result and, when a PDF exists, performs
deterministic checks that are specific to the new template-skeleton pipeline:
the refreshed PDF must exist, be text-extractable/page-countable, must not show
the generated TOC placeholder, and should contain source chapter headings.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from tools.core.pdf_preview import PdfPreviewResult
from tools.db.repositories import sha256_file

PHASE110_PDF_GATE_SCHEMA_VERSION = "phase110_pdf_gate.v1"
TOC_PLACEHOLDER_TEXT = "目录将在打开文档或导出 PDF 时自动更新"


@dataclass(frozen=True)
class Phase110PdfGateResult:
    schema_version: str
    status: str
    checks: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Phase110PdfGateResult":
        if data.get("schema_version") != PHASE110_PDF_GATE_SCHEMA_VERSION:
            raise ValueError("unsupported phase110 pdf gate schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "Phase110PdfGateResult":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class Phase110PdfGate:
    """Validate PDF export/refresh evidence for Phase110 outputs."""

    def check(
        self,
        *,
        formatted_docx: str | Path,
        preview_result: PdfPreviewResult | dict[str, Any],
        source_semantic_model: dict[str, Any] | str | Path | None = None,
        report_json: str | Path | None = None,
    ) -> Phase110PdfGateResult:
        docx_path = Path(formatted_docx)
        preview = _preview_to_dict(preview_result)
        model = _read_json(source_semantic_model) if source_semantic_model is not None else {}
        pdf_path = Path(str(preview.get("pdf_path"))) if preview.get("pdf_path") else None
        checks = [
            _check(
                "pdf_export_available",
                "PASS" if preview.get("ok") and pdf_path and pdf_path.is_file() else "WARNING",
                _pdf_export_message(preview, pdf_path),
            )
        ]
        text = ""
        page_count: int | None = None
        if preview.get("ok") and pdf_path and pdf_path.is_file():
            page_count, page_message = _pdf_page_count(pdf_path)
            checks.append(
                _check(
                    "pdf_page_count_positive",
                    "PASS" if page_count and page_count > 0 else "BLOCKING",
                    page_message,
                )
            )
            text, text_message = _pdf_text(pdf_path)
            checks.append(
                _check(
                    "pdf_text_extractable",
                    "PASS" if text else "WARNING",
                    text_message,
                )
            )
            checks.append(
                _check(
                    "pdf_toc_placeholder_absent",
                    "PASS" if TOC_PLACEHOLDER_TEXT not in text else "BLOCKING",
                    "TOC placeholder absent from PDF text"
                    if TOC_PLACEHOLDER_TEXT not in text
                    else "TOC placeholder remains in PDF text",
                )
            )
            checks.append(_pdf_heading_presence_check(model, text))
            checks.append(_pdf_toc_heading_number_check(model, text))
        blocking = sum(1 for item in checks if item["status"] == "BLOCKING")
        warnings = sum(1 for item in checks if item["status"] == "WARNING")
        status = "BLOCKING" if blocking else ("WARNING" if warnings else "PASS")
        artifacts = {
            "formatted_docx": str(docx_path),
            "formatted_hash": sha256_file(docx_path) if docx_path.is_file() else None,
            "preview_pdf": str(pdf_path) if pdf_path else None,
        }
        if pdf_path and pdf_path.is_file():
            artifacts["preview_pdf_hash"] = sha256_file(pdf_path)
        result = Phase110PdfGateResult(
            schema_version=PHASE110_PDF_GATE_SCHEMA_VERSION,
            status=status,
            checks=checks,
            summary={
                "status": status,
                "blocking_count": blocking,
                "warning_count": warnings,
                "check_count": len(checks),
                "pdf_export_ok": bool(preview.get("ok")),
                "pdf_export_skipped": bool(preview.get("skipped")),
                "pdf_export_provider": preview.get("provider"),
                "pdf_export_error_type": preview.get("error_type"),
                "page_count": page_count,
                "pdf_text_char_count": len(text),
                "toc_placeholder_present": TOC_PLACEHOLDER_TEXT in text if text else None,
                "ready_for_delivery_pdf": status == "PASS",
                "preview_result": preview,
            },
            artifacts=artifacts,
        )
        if report_json:
            result.write_json(report_json)
        return result


def _preview_to_dict(value: PdfPreviewResult | dict[str, Any]) -> dict[str, Any]:
    if isinstance(value, PdfPreviewResult):
        return value.to_dict()
    return dict(value)


def _pdf_export_message(preview: dict[str, Any], pdf_path: Path | None) -> str:
    if preview.get("ok") and pdf_path and pdf_path.is_file():
        return f"PDF exported by {preview.get('provider') or 'unknown'}: {pdf_path}"
    return str(preview.get("message") or preview.get("error_type") or "PDF export unavailable")


def _pdf_page_count(pdf_path: Path) -> tuple[int | None, str]:
    exe = shutil.which("pdfinfo") or shutil.which("pdfinfo.exe")
    if not exe:
        return None, "pdfinfo executable unavailable"
    try:
        completed = subprocess.run(
            [exe, str(pdf_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"pdfinfo failed: {exc}"
    match = re.search(r"^Pages:\s*(\d+)\s*$", completed.stdout, re.MULTILINE)
    if match:
        return int(match.group(1)), f"PDF page count={match.group(1)}"
    return None, (completed.stderr or completed.stdout or "pdfinfo did not report page count")[:300]


def _pdf_text(pdf_path: Path) -> tuple[str, str]:
    exe = shutil.which("pdftotext") or shutil.which("pdftotext.exe")
    if not exe:
        return "", "pdftotext executable unavailable"
    try:
        completed = subprocess.run(
            [exe, "-layout", "-enc", "UTF-8", str(pdf_path), "-"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", f"pdftotext failed: {exc}"
    if completed.returncode == 0 and completed.stdout:
        return completed.stdout, f"PDF text extracted chars={len(completed.stdout)}"
    return "", (completed.stderr or "pdftotext returned no text")[:300]


def _pdf_heading_presence_check(model: dict[str, Any], text: str) -> dict[str, Any]:
    chapters = (model.get("body") or {}).get("chapters", [])
    titles = [str(item.get("title") or "").strip() for item in chapters if str(item.get("title") or "").strip()]
    if not titles or not text:
        return _check("pdf_source_heading_presence", "WARNING", f"chapter titles unavailable or no PDF text; titles={len(titles)}")
    matched = [title for title in titles if _heading_title_present(title, text)]
    status = "PASS" if matched else "WARNING"
    return _check(
        "pdf_source_heading_presence",
        status,
        f"chapters={len(titles)}; matched={len(matched)}; first_matched={matched[:3]}",
    )


def _pdf_toc_heading_number_check(model: dict[str, Any], text: str) -> dict[str, Any]:
    chapters = (model.get("body") or {}).get("chapters", [])
    expected = [_chapter_number_and_title(str(item.get("title") or "")) for item in chapters]
    expected = [item for item in expected if item]
    if not expected or not text:
        return _check("pdf_toc_heading_number_parity", "WARNING", f"chapter numbering unavailable; chapters={len(chapters)}")
    toc_text = _pdf_toc_region(text)
    mismatches: list[str] = []
    matched = 0
    for expected_number, title in expected:
        observed = _toc_number_for_title(toc_text, title)
        if observed is None:
            observed = _toc_number_for_title(text, title)
        if observed is None:
            mismatches.append(f"{title}: missing")
            continue
        matched += 1
        if observed != expected_number:
            mismatches.append(f"{title}: toc chapter {observed}!={expected_number}")
    status = "PASS" if matched == len(expected) and not mismatches else "BLOCKING"
    message = f"chapters={len(expected)}; matched={matched}; mismatches={mismatches[:5]}"
    return _check("pdf_toc_heading_number_parity", status, message)


def _chapter_number_and_title(value: str) -> tuple[int, str] | None:
    text = str(value or "").strip()
    match = re.match(r"^第\s*([一二三四五六七八九十百千万0-9]+)\s*[章节]\s*(.+)$", text)
    if match:
        number = _chapter_number_to_int(match.group(1))
        title = match.group(2).strip()
        return (number, title) if number is not None and title else None
    match = re.match(r"^(\d+)\s+(.+)$", text)
    if match:
        return int(match.group(1)), match.group(2).strip()
    return None


def _pdf_toc_region(text: str) -> str:
    match = re.search(r"目\s*录(.+?)(?:\f|第\s*\d+\s*章|\n\s*\d+\.\d+\s+)", text or "", re.S)
    if match:
        return match.group(1)
    return text or ""


def _toc_number_for_title(text: str, title: str) -> int | None:
    compact_title = _compact(title)
    for line in (text or "").splitlines():
        compact_line = _compact(line)
        if not compact_title or compact_title not in compact_line:
            continue
        match = re.search(r"第\s*([一二三四五六七八九十百千万0-9]+)\s*章", line)
        if match:
            return _chapter_number_to_int(match.group(1))
    return None


def _chapter_number_to_int(value: str) -> int | None:
    text = str(value or "").strip()
    if text.isdigit():
        return int(text)
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if text in digits:
        return digits[text]
    if "十" in text:
        left, _, right = text.partition("十")
        tens = digits.get(left, 1) if left else 1
        ones = digits.get(right, 0) if right else 0
        return tens * 10 + ones
    return None


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value or "")


def _heading_title_present(title: str, text: str) -> bool:
    if title in text or _compact(title) in _compact(text):
        return True
    stripped = _strip_heading_number(title)
    return bool(stripped and _compact(stripped) in _compact(text))


def _strip_heading_number(value: str) -> str:
    text = str(value or "").strip()
    match = re.match(r"^第\s*[一二三四五六七八九十百千万0-9]+\s*[章节]\s*(.+)$", text)
    if match:
        return match.group(1).strip()
    match = re.match(r"^\d+(?:\.\d+)*\s+(.+)$", text)
    if match:
        return match.group(1).strip()
    return text


def _check(check_id: str, status: str, message: str) -> dict[str, Any]:
    return {"check_id": check_id, "status": status, "message": message}


def _read_json(value: dict[str, Any] | str | Path) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return json.loads(Path(value).read_text(encoding="utf-8"))
