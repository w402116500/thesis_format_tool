"""Optional Microsoft Word COM PDF export integration.

The export targets generated DOCX copies only. Missing PowerShell, missing
script, missing Word COM, conversion failures, and timeouts are returned as
structured skipped results so the deterministic workflow can safely fall back
to LibreOffice or manual review.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

RESULT_MARKER = "WORD_EXPORT_PDF_RESULT "
DEFAULT_SCRIPT_PATH = Path(__file__).with_name("word_export_pdf.ps1")


@dataclass(frozen=True)
class WordPdfExportResult:
    ok: bool
    skipped: bool
    source_docx: str
    pdf_path: str | None
    message: str
    returncode: int | None = None
    error_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value is not None}


def export_docx_to_pdf_with_word(
    docx_path: str | Path,
    *,
    output_dir: str | Path | None = None,
    script_path: str | Path | None = None,
    timeout_seconds: int = 120,
) -> WordPdfExportResult:
    """Export a generated DOCX to PDF through Microsoft Word COM when available."""

    source = Path(docx_path)
    if not source.is_file():
        raise FileNotFoundError(f"DOCX not found: {source}")
    if source.suffix.lower() != ".docx":
        raise ValueError("Word PDF export only supports .docx files")

    output = Path(output_dir) if output_dir is not None else source.parent / "preview"
    output.mkdir(parents=True, exist_ok=True)
    expected_pdf = output / f"{source.stem}.pdf"
    if expected_pdf.exists():
        expected_pdf.unlink()

    script = Path(script_path) if script_path is not None else DEFAULT_SCRIPT_PATH
    if not script.is_file():
        return WordPdfExportResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message="Word PDF 导出脚本不可用，已尝试降级",
            error_type="SCRIPT_MISSING",
        )

    command = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-DocxPath",
        str(source),
        "-PdfPath",
        str(expected_pdf),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError:
        return WordPdfExportResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message="PowerShell 不可用，已跳过 Word COM PDF 导出",
            error_type="POWERSHELL_UNAVAILABLE",
        )
    except subprocess.TimeoutExpired:
        return WordPdfExportResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message=f"Word COM PDF 导出超时（{timeout_seconds} 秒），已尝试降级",
            error_type="TIMEOUT",
        )

    payload = _parse_result_payload(completed.stdout, completed.stderr)
    if payload is not None:
        return _result_from_payload(source, expected_pdf, payload, completed.returncode)

    if completed.returncode == 0 and expected_pdf.is_file():
        return WordPdfExportResult(
            ok=True,
            skipped=False,
            source_docx=str(source),
            pdf_path=str(expected_pdf),
            message="Word COM PDF 导出成功",
            returncode=completed.returncode,
        )
    return WordPdfExportResult(
        ok=False,
        skipped=True,
        source_docx=str(source),
        pdf_path=str(expected_pdf) if expected_pdf.exists() else None,
        message="Word COM PDF 导出未完成，已尝试降级",
        returncode=completed.returncode,
        error_type="WORD_EXPORT_FAILED",
    )


def _parse_result_payload(stdout: str, stderr: str) -> dict[str, Any] | None:
    for line in [*stdout.splitlines(), *stderr.splitlines()]:
        if RESULT_MARKER not in line:
            continue
        _, payload_text = line.split(RESULT_MARKER, 1)
        try:
            payload = json.loads(payload_text.strip())
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def _result_from_payload(
    source: Path,
    expected_pdf: Path,
    payload: dict[str, Any],
    returncode: int,
) -> WordPdfExportResult:
    ok = bool(payload.get("ok"))
    skipped = bool(payload.get("skipped", not ok))
    pdf_path = payload.get("pdf_path")
    if not pdf_path and expected_pdf.exists():
        pdf_path = str(expected_pdf)
    message = str(payload.get("message") or ("Word COM PDF 导出成功" if ok else "Word COM PDF 导出未完成，已尝试降级"))
    error_type = payload.get("error_type")
    return WordPdfExportResult(
        ok=ok,
        skipped=skipped,
        source_docx=str(source),
        pdf_path=str(pdf_path) if pdf_path else None,
        message=message,
        returncode=returncode,
        error_type=str(error_type) if error_type else None,
    )
