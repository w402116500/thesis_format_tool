"""PDF export deliverability gate for Template-First Rebuild outputs."""

from __future__ import annotations

from pathlib import Path

from tools.core.pdf_preview import PdfPreviewResult, convert_docx_to_pdf
from tools.rebuild.schemas import RebuildArtifact, RebuildResult, RebuildStepResult


class RebuildPdfGate:
    """Convert rebuilt DOCX to PDF and return a schema-versioned gate result.

    The gate does not mutate the DOCX. It prefers Word COM on Windows, falls
    back to LibreOffice, and represents missing export capability as a
    non-deliverable WARNING so the GUI can keep the DOCX artifact while asking
    for environment repair or manual PDF review.
    """

    def check(
        self,
        *,
        task_id: str,
        formatted_docx: str | Path,
        output_dir: str | Path | None = None,
        result_json: str | Path | None = None,
        prefer_word: bool = True,
        word_script_path: str | Path | None = None,
        soffice_path: str | Path | None = None,
        timeout_seconds: int = 120,
    ) -> RebuildResult:
        docx = Path(formatted_docx)
        output = Path(output_dir) if output_dir is not None else docx.parent / "preview"
        preview = convert_docx_to_pdf(
            docx,
            output_dir=output,
            prefer_word=prefer_word,
            word_script_path=word_script_path,
            soffice_path=soffice_path,
            timeout_seconds=timeout_seconds,
        )
        result = _result_from_preview(task_id=task_id, docx=docx, preview=preview)
        if result_json:
            result.write_json(result_json)
        return result


def _result_from_preview(*, task_id: str, docx: Path, preview: PdfPreviewResult) -> RebuildResult:
    artifacts = [RebuildArtifact("formatted_docx", str(docx))]
    if preview.pdf_path:
        artifacts.append(RebuildArtifact("formatted_pdf", preview.pdf_path))
    if preview.ok:
        status = "PASS"
        deliverable = True
        step_status = "applied"
        message = "PDF 导出成功，输出可进入视觉审核"
    else:
        status = "WARNING" if preview.skipped else "BLOCKING"
        deliverable = False
        step_status = "skipped" if preview.skipped else "failed"
        message = preview.message
    return RebuildResult.create(
        task_id=task_id,
        migration_plan_path=None,
        status=status,
        deliverable=deliverable,
        artifacts=artifacts,
        steps=[
            RebuildStepResult(
                action_id="pdf-export-gate",
                source_block_id=None,
                target_slot_id=None,
                status=step_status,
                message=message,
                metadata={
                    "source_docx": preview.source_docx,
                    "pdf_path": preview.pdf_path,
                    "returncode": preview.returncode,
                    "error_type": preview.error_type,
                    "skipped": preview.skipped,
                    "provider": preview.provider,
                    "attempts": preview.attempts,
                },
            )
        ],
        summary={
            "gate": "RebuildPdfGate",
            "pdf_export_ok": preview.ok,
            "pdf_export_skipped": preview.skipped,
            "pdf_export_error_type": preview.error_type,
            "pdf_export_provider": preview.provider,
            "pdf_export_attempts": preview.attempts or [],
            "ready_for_visual_qa": preview.ok and bool(preview.pdf_path),
        },
    )
