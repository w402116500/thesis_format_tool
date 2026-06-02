from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.fixtures.docx_factory import create_minimal_docx
from tools.windows.word_fields import DEFAULT_SCRIPT_PATH, RESULT_MARKER, refresh_docx_fields


def test_refresh_docx_fields_skips_when_disabled(tmp_path: Path):
    docx = create_minimal_docx(tmp_path / "output.docx")

    result = refresh_docx_fields(docx, enabled=False)

    assert result.ok is False
    assert result.skipped is True
    assert result.error_type == "DISABLED"
    assert result.target_path == str(docx)


def test_refresh_docx_fields_handles_missing_script_as_optional_skip(tmp_path: Path):
    docx = create_minimal_docx(tmp_path / "output.docx")

    result = refresh_docx_fields(docx, script_path=tmp_path / "missing.ps1")

    assert result.ok is False
    assert result.skipped is True
    assert result.error_type == "SCRIPT_MISSING"
    assert "已跳过" in result.message


def test_refresh_docx_fields_parses_powershell_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    docx = create_minimal_docx(tmp_path / "output.docx")
    script = tmp_path / "fake-refresh.ps1"
    script.write_text("# fake", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        payload = '{"ok":true,"skipped":false,"message":"fake ok","updated_fields":4}'
        return subprocess.CompletedProcess(command, 0, stdout=f"{RESULT_MARKER}{payload}\n", stderr="")

    monkeypatch.setattr("tools.windows.word_fields.subprocess.run", fake_run)

    result = refresh_docx_fields(docx, script_path=script)

    assert result.ok is True
    assert result.skipped is False
    assert result.message == "fake ok"
    assert result.updated_fields == 4
    assert calls and "-File" in calls[0]
    assert str(script) in calls[0]
    assert str(docx) in calls[0]


def test_refresh_docx_fields_converts_timeout_to_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    docx = create_minimal_docx(tmp_path / "output.docx")
    script = tmp_path / "fake-refresh.ps1"
    script.write_text("# fake", encoding="utf-8")

    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, timeout=kwargs.get("timeout", 1))

    monkeypatch.setattr("tools.windows.word_fields.subprocess.run", fake_run)

    result = refresh_docx_fields(docx, script_path=script, timeout_seconds=1)

    assert result.ok is False
    assert result.skipped is True
    assert result.error_type == "TIMEOUT"


def test_word_refresh_script_exists_and_uses_word_com():
    text = DEFAULT_SCRIPT_PATH.read_text(encoding="utf-8")
    spec_text = Path("tools/packaging/thesis_format_tool.spec").read_text(encoding="utf-8")

    assert DEFAULT_SCRIPT_PATH.is_file()
    assert "New-Object -ComObject Word.Application" in text
    assert RESULT_MARKER in text
    assert "TablesOfContents" in text
    assert "ReleaseComObject" in text
    assert "word_refresh_fields.ps1" in spec_text


def test_packaging_includes_docx2pdf_and_word_pdf_fallback_script():
    spec_text = Path("tools/packaging/thesis_format_tool.spec").read_text(encoding="utf-8")

    assert "docx2pdf" in spec_text
    assert "word_export_pdf.ps1" in spec_text
