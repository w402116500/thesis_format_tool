import json
from pathlib import Path
import zipfile

from lxml import etree

from tests.fixtures.docx_factory import create_minimal_docx
from tools.phase111 import (
    PHASE111_FIELD_REFRESH_RESULT_SCHEMA_VERSION,
    Phase111AiPackageGenerator,
    Phase111Extractor,
    Phase111FieldRefreshOptions,
    Phase111FieldRefresher,
    Phase111Renderer,
    Phase111TemplateAnalyzer,
)
from tools.core.pdf_preview import PdfPreviewResult
from tools.phase111.field_refresher import TocPageMaterializationResult, TocPageResultMaterializer
from tools.windows.word_fields import WordRefreshResult

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


def _render_phase111_docx(tmp_path: Path) -> Path:
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "摘要。", "Normal"),
            ("p", "Abstract", None),
            ("p", "Abstract.", "Normal"),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文。", "Normal"),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )
    Phase111Renderer().render(
        package_dir=tmp_path / "normalized_md",
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )
    return tmp_path / "render_round_1" / "formatted.docx"


def test_phase111_field_refresher_disabled_contract_preserves_field_evidence(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)

    result = Phase111FieldRefresher().refresh_and_export(
        formatted,
        tmp_path / "field_refresh",
        options=Phase111FieldRefreshOptions(refresh_fields=False, export_pdf=False),
    )
    saved = json.loads((tmp_path / "field_refresh" / "field_refresh_result.json").read_text(encoding="utf-8"))

    assert result["schema_version"] == PHASE111_FIELD_REFRESH_RESULT_SCHEMA_VERSION
    assert result["status"] == "PASS"
    assert result["summary"]["toc_field_present"] is True
    assert result["summary"]["dirty_field_present"] is True
    assert result["summary"]["update_fields_on_open"] is True
    assert result["word_refresh"]["skipped"] is True
    assert result["pdf_export"]["skipped"] is True
    assert saved["summary"]["pdf_export_ok"] is False


def test_phase111_field_refresher_pdf_disabled_but_refresh_skipped_is_warn(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)

    result = Phase111FieldRefresher().refresh_and_export(
        formatted,
        tmp_path / "field_refresh",
        options=Phase111FieldRefreshOptions(refresh_fields=True, export_pdf=False, timeout_seconds=1),
    )

    assert result["schema_version"] == PHASE111_FIELD_REFRESH_RESULT_SCHEMA_VERSION
    assert result["summary"]["toc_field_present"] is True
    assert "word_refresh_ok" in result["summary"]
    assert result["pdf_export"]["error_type"] == "DISABLED"
    assert Path(tmp_path / "field_refresh" / "field_refresh_result.json").is_file()


def test_phase111_field_refresher_exports_pdf_once_by_default_without_toc_materialization(tmp_path: Path, monkeypatch):
    formatted = _render_phase111_docx(tmp_path)
    output_dir = tmp_path / "field_refresh"
    convert_calls: list[Path] = []

    def fake_refresh(docx_path, **_kwargs):
        return WordRefreshResult(
            ok=True,
            skipped=False,
            target_path=str(docx_path),
            message="fake refresh",
            returncode=0,
        )

    def fake_convert(docx_path, *, output_dir, **_kwargs):
        convert_calls.append(Path(docx_path))
        pdf = Path(output_dir) / "formatted.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.4\n% fake word pdf\n")
        return PdfPreviewResult(
            ok=True,
            skipped=False,
            source_docx=str(docx_path),
            pdf_path=str(pdf),
            message="fake Word ExportAsFixedFormat",
            returncode=0,
            provider="word_com",
            attempts=[{"provider": "word_com", "ok": True}],
        )

    def fail_if_materializer_runs(*_args, **_kwargs):
        raise AssertionError("TOC page materialization must be explicit")

    monkeypatch.setattr("tools.phase111.field_refresher.refresh_docx_fields", fake_refresh)
    monkeypatch.setattr("tools.phase111.field_refresher.convert_docx_to_pdf", fake_convert)
    monkeypatch.setattr("tools.phase111.field_refresher.TocPageResultMaterializer.materialize", fail_if_materializer_runs)

    result = Phase111FieldRefresher().refresh_and_export(
        formatted,
        output_dir,
        options=Phase111FieldRefreshOptions(refresh_fields=True, export_pdf=True),
    )

    assert result["status"] == "PASS"
    assert len(convert_calls) == 1
    assert "pre_materialization_export" not in result["pdf_export"]
    assert result["summary"]["toc_page_materialization_status"] == "SKIP"
    assert result["summary"]["toc_page_materialization_changed"] is False
    assert not (output_dir / "toc_page_materialization.json").exists()


def test_phase111_field_refresher_materializes_toc_pages_only_when_explicit(tmp_path: Path, monkeypatch):
    formatted = _render_phase111_docx(tmp_path)
    output_dir = tmp_path / "field_refresh"
    convert_calls: list[Path] = []

    def fake_refresh(docx_path, **_kwargs):
        return WordRefreshResult(
            ok=True,
            skipped=False,
            target_path=str(docx_path),
            message="fake refresh",
            returncode=0,
        )

    def fake_convert(docx_path, *, output_dir, **_kwargs):
        convert_calls.append(Path(docx_path))
        pdf = Path(output_dir) / "formatted.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(f"%PDF-1.4\n% fake word pdf {len(convert_calls)}\n".encode("ascii"))
        return PdfPreviewResult(
            ok=True,
            skipped=False,
            source_docx=str(docx_path),
            pdf_path=str(pdf),
            message=f"fake Word ExportAsFixedFormat {len(convert_calls)}",
            returncode=0,
            provider="word_com",
            attempts=[{"provider": "word_com", "ok": True}],
        )

    def fake_materialize(self, docx_path, pdf_path, *, out_json=None):
        return TocPageMaterializationResult(
            status="PASS",
            changed=True,
            updated_count=2,
            unresolved_count=0,
            skipped=False,
            message="fake materialized",
            mappings=[{"bookmark": "Phase111TocTarget001", "page": "2"}],
            pdf_path=str(pdf_path),
        )

    monkeypatch.setattr("tools.phase111.field_refresher.refresh_docx_fields", fake_refresh)
    monkeypatch.setattr("tools.phase111.field_refresher.convert_docx_to_pdf", fake_convert)
    monkeypatch.setattr("tools.phase111.field_refresher.TocPageResultMaterializer.materialize", fake_materialize)

    result = Phase111FieldRefresher().refresh_and_export(
        formatted,
        output_dir,
        options=Phase111FieldRefreshOptions(refresh_fields=True, export_pdf=True, materialize_toc_page_results=True),
    )

    assert result["status"] == "PASS"
    assert len(convert_calls) == 2
    assert result["pdf_export"]["message"] == "fake Word ExportAsFixedFormat 2"
    assert result["pdf_export"]["pre_materialization_export"]["message"] == "fake Word ExportAsFixedFormat 1"
    assert result["summary"]["toc_page_materialization_status"] == "PASS"
    assert result["summary"]["toc_page_materialization_changed"] is True
    assert result["summary"]["toc_page_materialization_updated_count"] == 2


def test_toc_page_result_materializer_rewrites_docx_pageref_visible_results(tmp_path: Path, monkeypatch):
    formatted = _render_phase111_docx(tmp_path)

    class FakeCompleted:
        returncode = 0
        stdout = (
            "目录\n第1章 绪论................................1\n\f"
            "第1章 绪论\n正文。\n- 3 -\n\f"
            "参考文献\n[1] 张三. 示例文献.\n- 8 -\n"
        )

    monkeypatch.setattr("tools.phase111.field_refresher.shutil.which", lambda name: "pdftotext")
    monkeypatch.setattr("tools.phase111.field_refresher.subprocess.run", lambda *args, **kwargs: FakeCompleted())
    pdf = tmp_path / "formatted.pdf"
    pdf.write_bytes(b"%PDF fake")

    result = TocPageResultMaterializer().materialize(
        formatted,
        pdf,
        out_json=tmp_path / "toc_page_materialization.json",
    )

    assert result.status == "PASS"
    assert result.changed is True
    assert result.updated_count == 2
    assert json.loads((tmp_path / "toc_page_materialization.json").read_text(encoding="utf-8"))["updated_count"] == 2

    with zipfile.ZipFile(formatted) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    pages = []
    for paragraph in root.xpath(".//w:body/w:p[.//w:instrText[contains(., 'PAGEREF Phase111TocTarget')]]", namespaces=NS):
        pages.extend(paragraph.xpath(".//w:fldChar[@w:fldCharType='separate']/following::w:t[1]/text()", namespaces=NS))
    assert "3" in pages
    assert "8" in pages
