from pathlib import Path

from tools.rebuild import PHASE110_PDF_GATE_SCHEMA_VERSION, Phase110PdfGate, Phase110PdfGateResult


def test_phase110_pdf_gate_reports_warning_when_pdf_unavailable(tmp_path: Path):
    docx = tmp_path / "formatted.docx"
    docx.write_bytes(b"not a real docx but hashable")
    result = Phase110PdfGate().check(
        formatted_docx=docx,
        preview_result={
            "ok": False,
            "skipped": True,
            "source_docx": str(docx),
            "pdf_path": None,
            "message": "未检测到 LibreOffice",
            "error_type": "LIBREOFFICE_UNAVAILABLE",
            "provider": "none",
        },
        report_json=tmp_path / "phase110_pdf_gate_report.json",
    )
    reloaded = Phase110PdfGateResult.read_json(tmp_path / "phase110_pdf_gate_report.json")

    assert result.schema_version == PHASE110_PDF_GATE_SCHEMA_VERSION
    assert reloaded.status == "WARNING"
    assert result.summary["pdf_export_ok"] is False
    assert result.summary["ready_for_delivery_pdf"] is False
    assert any(item["check_id"] == "pdf_export_available" and item["status"] == "WARNING" for item in result.checks)
