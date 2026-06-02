import subprocess
import sys
from pathlib import Path

import pytest

from tests.fixtures.docx_factory import create_minimal_docx
from tools.rebuild import RebuildPdfGate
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


def test_rebuild_pdf_gate_returns_warning_when_libreoffice_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    _disable_docx2pdf(monkeypatch)
    monkeypatch.setattr("tools.core.pdf_preview.shutil.which", lambda _name: None)
    monkeypatch.setattr("tools.core.pdf_preview._candidate_soffice_paths", lambda: [])
    _disable_word(monkeypatch, docx)

    result = RebuildPdfGate().check(task_id="task-pdf", formatted_docx=docx, result_json=tmp_path / "pdf_gate.json")

    assert result.status == "WARNING"
    assert result.deliverable is False
    assert result.summary["pdf_export_ok"] is False
    assert result.summary["pdf_export_skipped"] is True
    assert result.summary["ready_for_visual_qa"] is False
    assert result.summary["pdf_export_provider"] == "none"
    assert [attempt["provider"] for attempt in result.summary["pdf_export_attempts"]] == ["word_com", "docx2pdf", "libreoffice"]
    assert result.steps[0].status == "skipped"
    assert result.steps[0].metadata["error_type"] == "WORD_COM_UNAVAILABLE+DOCX2PDF_UNAVAILABLE+LIBREOFFICE_UNAVAILABLE"
    assert (tmp_path / "pdf_gate.json").exists()


def test_rebuild_pdf_gate_prefers_word_com_and_returns_pass_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    out_dir = tmp_path / "preview"
    pdf = out_dir / "formatted.pdf"

    def fake_word(path, *, output_dir=None, **_kwargs):
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.4\n% word\n")
        return WordPdfExportResult(
            ok=True,
            skipped=False,
            source_docx=str(path),
            pdf_path=str(pdf),
            message="Word COM PDF 导出成功",
            returncode=0,
        )

    def fail_if_libreoffice_runs(*_args, **_kwargs):
        raise AssertionError("LibreOffice should not run when Word COM succeeds")

    monkeypatch.setitem(sys.modules, "docx2pdf", None)
    monkeypatch.setattr("tools.core.pdf_preview.export_docx_to_pdf_with_word", fake_word)
    monkeypatch.setattr("tools.core.pdf_preview.subprocess.run", fail_if_libreoffice_runs)

    result = RebuildPdfGate().check(task_id="task-pdf", formatted_docx=docx, output_dir=out_dir)

    assert result.status == "PASS"
    assert result.deliverable is True
    assert result.summary["pdf_export_provider"] == "word_com"
    assert result.steps[0].metadata["provider"] == "word_com"
    assert {artifact.artifact_type: artifact.path for artifact in result.artifacts}["formatted_pdf"] == str(pdf)


def test_rebuild_pdf_gate_falls_back_to_libreoffice_and_returns_pass_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    soffice = tmp_path / "soffice.exe"
    soffice.write_text("fake", encoding="utf-8")
    out_dir = tmp_path / "preview"

    def fake_run(command, **kwargs):
        pdf = out_dir / "formatted.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.4\n")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    _disable_docx2pdf(monkeypatch)
    _disable_word(monkeypatch, docx)
    monkeypatch.setattr("tools.core.pdf_preview.subprocess.run", fake_run)

    result = RebuildPdfGate().check(
        task_id="task-pdf",
        formatted_docx=docx,
        output_dir=out_dir,
        soffice_path=soffice,
    )

    assert result.status == "PASS"
    assert result.deliverable is True
    assert result.summary["ready_for_visual_qa"] is True
    assert result.summary["pdf_export_provider"] == "libreoffice"
    assert [attempt["provider"] for attempt in result.summary["pdf_export_attempts"]] == ["word_com", "docx2pdf", "libreoffice"]
    assert result.steps[0].status == "applied"
    artifacts = {artifact.artifact_type: artifact.path for artifact in result.artifacts}
    assert artifacts["formatted_docx"] == str(docx)
    assert artifacts["formatted_pdf"] == str(out_dir / "formatted.pdf")


def test_rebuild_pdf_gate_timeout_is_not_deliverable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    docx = create_minimal_docx(tmp_path / "formatted.docx")
    soffice = tmp_path / "soffice.exe"
    soffice.write_text("fake", encoding="utf-8")

    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, timeout=kwargs.get("timeout", 1))

    _disable_docx2pdf(monkeypatch)
    _disable_word(monkeypatch, docx)
    monkeypatch.setattr("tools.core.pdf_preview.subprocess.run", fake_run)

    result = RebuildPdfGate().check(task_id="task-pdf", formatted_docx=docx, soffice_path=soffice, timeout_seconds=1)

    assert result.status == "WARNING"
    assert result.deliverable is False
    assert result.steps[0].status == "skipped"
    assert result.summary["pdf_export_error_type"] == "WORD_COM_UNAVAILABLE+DOCX2PDF_UNAVAILABLE+TIMEOUT"
