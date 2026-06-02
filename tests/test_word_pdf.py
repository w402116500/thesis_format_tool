from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.fixtures.docx_factory import create_minimal_docx
from tools.windows.word_pdf import DEFAULT_SCRIPT_PATH, export_docx_to_pdf_with_word


def test_word_pdf_export_skips_when_script_missing(tmp_path: Path) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")

    result = export_docx_to_pdf_with_word(docx, script_path=tmp_path / "missing.ps1")

    assert result.ok is False
    assert result.skipped is True
    assert result.error_type == "SCRIPT_MISSING"


def test_word_pdf_export_parses_success_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    script = tmp_path / "word_export_pdf.ps1"
    script.write_text("fake", encoding="utf-8")
    out_dir = tmp_path / "preview"
    pdf = out_dir / "formatted.pdf"
    calls: list[list[str]] = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.4\n")
        payload = '{"ok":true,"skipped":false,"message":"Word COM PDF 导出成功","pdf_path":"' + str(pdf).replace("\\", "\\\\") + '"}'
        return subprocess.CompletedProcess(command, 0, stdout="WORD_EXPORT_PDF_RESULT " + payload, stderr="")

    monkeypatch.setattr("tools.windows.word_pdf.subprocess.run", fake_run)

    result = export_docx_to_pdf_with_word(docx, output_dir=out_dir, script_path=script)

    assert result.ok is True
    assert result.skipped is False
    assert result.pdf_path == str(pdf)
    assert calls
    assert "-File" in calls[0]
    assert str(script) in calls[0]


def test_word_pdf_export_timeout_is_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    script = tmp_path / "word_export_pdf.ps1"
    script.write_text("fake", encoding="utf-8")

    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, timeout=kwargs.get("timeout", 1))

    monkeypatch.setattr("tools.windows.word_pdf.subprocess.run", fake_run)

    result = export_docx_to_pdf_with_word(docx, script_path=script, timeout_seconds=1)

    assert result.ok is False
    assert result.skipped is True
    assert result.error_type == "TIMEOUT"


def test_word_pdf_export_script_uses_export_as_fixed_format_and_ascii_messages() -> None:
    text = DEFAULT_SCRIPT_PATH.read_text(encoding="utf-8")

    assert "ExportAsFixedFormat" in text
    assert "WORD_EXPORT_PDF_RESULT" in text
    assert all(ord(ch) < 128 for ch in text)
