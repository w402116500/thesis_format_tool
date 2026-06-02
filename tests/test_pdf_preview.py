from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import pytest

from tests.fixtures.docx_factory import create_minimal_docx
from tools.core.pdf_preview import (
    _libreoffice_python_for_soffice,
    convert_docx_to_pdf,
    find_soffice_executable,
)
from tools.windows.word_pdf import WordPdfExportResult


def _disable_docx2pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "docx2pdf", None)


def _disable_word(monkeypatch: pytest.MonkeyPatch, docx: Path) -> None:
    monkeypatch.setattr(
        "tools.core.pdf_preview.export_docx_to_pdf_with_word",
        lambda *args, **kwargs: WordPdfExportResult(
            ok=False,
            skipped=True,
            source_docx=str(docx),
            pdf_path=None,
            message="未检测到 Word",
            error_type="WORD_COM_UNAVAILABLE",
        ),
    )


def test_convert_docx_to_pdf_skips_when_libreoffice_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    _disable_docx2pdf(monkeypatch)
    monkeypatch.setattr("tools.core.pdf_preview.shutil.which", lambda _name: None)
    monkeypatch.setattr("tools.core.pdf_preview._candidate_soffice_paths", lambda: [])
    _disable_word(monkeypatch, docx)

    result = convert_docx_to_pdf(docx)

    assert result.ok is False
    assert result.skipped is True
    assert result.error_type == "WORD_COM_UNAVAILABLE+DOCX2PDF_UNAVAILABLE+LIBREOFFICE_UNAVAILABLE"
    assert result.pdf_path is None
    assert result.provider == "none"
    assert [attempt["provider"] for attempt in result.attempts or []] == ["word_com", "docx2pdf", "libreoffice"]


def test_find_soffice_executable_uses_common_windows_install_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    soffice = tmp_path / "LibreOffice" / "program" / "soffice.exe"
    soffice.parent.mkdir(parents=True)
    soffice.write_text("fake", encoding="utf-8")
    monkeypatch.setattr("tools.core.pdf_preview.shutil.which", lambda _name: None)
    monkeypatch.setattr("tools.core.pdf_preview._candidate_soffice_paths", lambda: [soffice])

    assert find_soffice_executable() == str(soffice)


def test_find_soffice_executable_uses_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    soffice = tmp_path / "custom-soffice.exe"
    soffice.write_text("fake", encoding="utf-8")
    monkeypatch.setenv("THESIS_FORMAT_TOOL_SOFFICE_PATH", str(soffice))
    monkeypatch.setattr("tools.core.pdf_preview.shutil.which", lambda _name: None)
    monkeypatch.setattr("tools.core.pdf_preview._candidate_soffice_paths", lambda: [])

    assert find_soffice_executable() == str(soffice)


def test_convert_docx_to_pdf_uses_word_export_as_fixed_format_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    out_dir = tmp_path / "preview"
    word_pdf = out_dir / "formatted.pdf"

    def fake_word(path, *, output_dir=None, **_kwargs):
        word_pdf.parent.mkdir(parents=True, exist_ok=True)
        word_pdf.write_bytes(b"%PDF-1.4\n% word\n")
        return WordPdfExportResult(
            ok=True,
            skipped=False,
            source_docx=str(path),
            pdf_path=str(word_pdf),
            message="Word COM PDF 导出成功",
            returncode=0,
        )

    def fail_if_fallback_runs(*_args, **_kwargs):
        raise AssertionError("fallback providers should not run when Word ExportAsFixedFormat succeeds")

    monkeypatch.setattr("tools.core.pdf_preview.export_docx_to_pdf_with_word", fake_word)
    monkeypatch.setitem(sys.modules, "docx2pdf", types.SimpleNamespace(convert=fail_if_fallback_runs))
    monkeypatch.setattr("tools.core.pdf_preview.subprocess.run", fail_if_fallback_runs)

    result = convert_docx_to_pdf(docx, output_dir=out_dir)

    assert result.ok is True
    assert result.provider == "word_com"
    assert result.pdf_path == str(word_pdf)
    assert [attempt["provider"] for attempt in result.attempts or []] == ["word_com"]


def test_convert_docx_to_pdf_falls_back_to_docx2pdf_when_word_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    out_dir = tmp_path / "preview"
    expected_pdf = out_dir / "formatted.pdf"

    def fake_convert(input_path: str, output_path: str) -> None:
        assert input_path == str(docx)
        assert output_path == str(expected_pdf)
        expected_pdf.parent.mkdir(parents=True, exist_ok=True)
        expected_pdf.write_bytes(b"%PDF-1.4\n% docx2pdf\n")

    fake_docx2pdf = types.SimpleNamespace(convert=fake_convert)

    def fail_if_fallback_runs(*_args, **_kwargs):
        raise AssertionError("LibreOffice should not run when docx2pdf succeeds")

    _disable_word(monkeypatch, docx)
    monkeypatch.setitem(sys.modules, "docx2pdf", fake_docx2pdf)
    monkeypatch.setattr("tools.core.pdf_preview.subprocess.run", fail_if_fallback_runs)

    result = convert_docx_to_pdf(docx, output_dir=out_dir)

    assert result.ok is True
    assert result.provider == "docx2pdf"
    assert result.pdf_path == str(expected_pdf)
    assert [attempt["provider"] for attempt in result.attempts or []] == ["word_com", "docx2pdf"]


def test_convert_docx_to_pdf_does_not_need_docx2pdf_when_word_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    out_dir = tmp_path / "preview"
    word_pdf = out_dir / "formatted.pdf"

    def fake_word(path, *, output_dir=None, **_kwargs):
        word_pdf.parent.mkdir(parents=True, exist_ok=True)
        word_pdf.write_bytes(b"%PDF-1.4\n% word\n")
        return WordPdfExportResult(
            ok=True,
            skipped=False,
            source_docx=str(path),
            pdf_path=str(word_pdf),
            message="Word COM PDF 导出成功",
            returncode=0,
        )

    def fail_if_libreoffice_runs(*_args, **_kwargs):
        raise AssertionError("LibreOffice should not run when Word COM succeeds")

    _disable_docx2pdf(monkeypatch)
    monkeypatch.setattr("tools.core.pdf_preview.export_docx_to_pdf_with_word", fake_word)
    monkeypatch.setattr("tools.core.pdf_preview.subprocess.run", fail_if_libreoffice_runs)

    result = convert_docx_to_pdf(docx, output_dir=out_dir)

    assert result.ok is True
    assert result.provider == "word_com"
    assert result.pdf_path == str(word_pdf)
    assert [attempt["provider"] for attempt in result.attempts or []] == ["word_com"]


def test_convert_docx_to_pdf_falls_back_to_headless_soffice_and_returns_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    soffice = tmp_path / "soffice.exe"
    soffice.write_text("fake", encoding="utf-8")
    out_dir = tmp_path / "preview"
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        pdf = out_dir / "formatted.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.4\n")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    _disable_docx2pdf(monkeypatch)
    _disable_word(monkeypatch, docx)
    monkeypatch.setattr("tools.core.pdf_preview.subprocess.run", fake_run)

    result = convert_docx_to_pdf(docx, output_dir=out_dir, soffice_path=soffice)

    assert result.ok is True
    assert result.skipped is False
    assert result.provider == "libreoffice"
    assert result.pdf_path == str(out_dir / "formatted.pdf")
    assert [attempt["provider"] for attempt in result.attempts or []] == ["word_com", "docx2pdf", "libreoffice"]
    assert calls
    assert str(soffice) == calls[0][0]
    assert "--headless" in calls[0]
    assert "--convert-to" in calls[0]


def test_convert_docx_to_pdf_uses_libreoffice_uno_export_when_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    soffice = tmp_path / "LibreOffice" / "program" / "soffice.exe"
    python_exe = soffice.parent / "python.exe"
    soffice.parent.mkdir(parents=True)
    soffice.write_text("fake", encoding="utf-8")
    python_exe.write_text("fake", encoding="utf-8")
    out_dir = tmp_path / "preview"

    def fake_uno_export(**kwargs):
        pdf = kwargs["expected_pdf"]
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.4\n% uno refreshed\n")
        from tools.core.pdf_preview import PdfPreviewResult

        return PdfPreviewResult(
            ok=True,
            skipped=False,
            source_docx=str(kwargs["source"]),
            pdf_path=str(pdf),
            message="页面预览/PDF 已生成（已刷新目录/域）",
            returncode=0,
            provider="libreoffice",
        )

    def fail_if_plain_soffice_runs(*_args, **_kwargs):
        raise AssertionError("plain soffice conversion should not run when UNO export succeeds")

    _disable_docx2pdf(monkeypatch)
    _disable_word(monkeypatch, docx)
    monkeypatch.setattr("tools.core.pdf_preview._run_libreoffice_uno_pdf_export", fake_uno_export)
    monkeypatch.setattr("tools.core.pdf_preview.subprocess.run", fail_if_plain_soffice_runs)

    result = convert_docx_to_pdf(docx, output_dir=out_dir, soffice_path=soffice)

    assert result.ok is True
    assert result.provider == "libreoffice"
    assert result.pdf_path == str(out_dir / "formatted.pdf")
    assert "已刷新目录/域" in result.message
    assert [attempt["provider"] for attempt in result.attempts or []] == ["word_com", "docx2pdf", "libreoffice"]


def test_libreoffice_python_for_soffice_detects_bundled_python(tmp_path: Path) -> None:
    soffice = tmp_path / "LibreOffice" / "program" / "soffice.exe"
    python_exe = soffice.parent / "python.exe"
    soffice.parent.mkdir(parents=True)
    soffice.write_text("fake", encoding="utf-8")
    python_exe.write_text("fake", encoding="utf-8")

    assert _libreoffice_python_for_soffice(soffice) == python_exe.resolve()


def test_convert_docx_to_pdf_converts_timeout_to_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    soffice = tmp_path / "soffice.exe"
    soffice.write_text("fake", encoding="utf-8")

    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, timeout=kwargs.get("timeout", 1))

    _disable_docx2pdf(monkeypatch)
    _disable_word(monkeypatch, docx)
    monkeypatch.setattr("tools.core.pdf_preview.subprocess.run", fake_run)

    result = convert_docx_to_pdf(docx, soffice_path=soffice, timeout_seconds=1)

    assert result.ok is False
    assert result.skipped is True
    assert result.error_type == "WORD_COM_UNAVAILABLE+DOCX2PDF_UNAVAILABLE+TIMEOUT"
