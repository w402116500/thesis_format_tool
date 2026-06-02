import json
from pathlib import Path

from tools.phase111 import Phase111VisualQaChecker, Phase111VisualQaOptions


def test_phase111_visual_qa_gemini_repairable_blocking_is_diagnostic_only(tmp_path: Path, monkeypatch):
    formatted_pdf = tmp_path / "formatted.pdf"
    formatted_pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    source_pdf = tmp_path / "source.pdf"
    source_pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    source_docx = tmp_path / "source.docx"
    source_docx.write_bytes(b"dummy")

    monkeypatch.setattr(Phase111VisualQaChecker, "_pdf_page_count", lambda self, path: 10)
    monkeypatch.setattr(
        Phase111VisualQaChecker,
        "_pdftotext",
        lambda self, pdf_path, out_txt, max_pages: _write_probe_text(out_txt),
    )
    monkeypatch.setattr(Phase111VisualQaChecker, "_render_pages", lambda *args, **kwargs: None)

    class FakeConv:
        ok = True
        pdf_path = str(source_pdf)

        def to_dict(self):
            return {"ok": True, "pdf_path": self.pdf_path}

    import tools.phase111.visual_qa as visual_mod

    monkeypatch.setattr(visual_mod, "convert_docx_to_pdf", lambda *args, **kwargs: FakeConv())

    class FakeGemini:
        def generate_json(self, **kwargs):
            return {
                "status": "PASS",
                "model_name": "gemini-test",
                "config": {"api_key": "<redacted>"},
                "parsed": {
                    "schema_version": "phase111_gemini_visual_qa.v1",
                    "issues": [
                        {
                            "severity": "blocking",
                            "code": "chapter_boundary_mixed",
                            "message": "chapter boundary appears mixed",
                            "repairable": True,
                            "suggested_target": "section_policy.body.start_break",
                        }
                    ],
                },
            }

    result = Phase111VisualQaChecker().check(
        formatted_docx=tmp_path / "formatted.docx",
        formatted_pdf=formatted_pdf,
        source_docx=source_docx,
        output_dir=tmp_path / "visual",
        options=Phase111VisualQaOptions(enabled=True, render_pages=False, gemini_enabled=True),
        gemini_client=FakeGemini(),
    )
    saved = json.loads((tmp_path / "visual" / "gemini_visual_qa_response.json").read_text(encoding="utf-8"))

    assert result["status"] == "PASS"
    assert result["issues"] == []
    assert result["artifacts"]["gemini_visual_qa"]["status"] == "PASS"
    assert saved["schema_version"] == "phase111_gemini_visual_qa.v1"
    assert saved["summary"]["blocking_count"] == 1


def test_phase111_visual_qa_gemini_repairable_warning_is_diagnostic_only(tmp_path: Path, monkeypatch):
    formatted_pdf = tmp_path / "formatted.pdf"
    formatted_pdf.write_bytes(b"%PDF-1.4\n%%EOF")

    monkeypatch.setattr(Phase111VisualQaChecker, "_pdf_page_count", lambda self, path: 10)
    monkeypatch.setattr(
        Phase111VisualQaChecker,
        "_pdftotext",
        lambda self, pdf_path, out_txt, max_pages: _write_probe_text(out_txt),
    )
    monkeypatch.setattr(Phase111VisualQaChecker, "_render_pages", lambda *args, **kwargs: None)

    class FakeGemini:
        def generate_json(self, **kwargs):
            return {
                "status": "PASS",
                "model_name": "gemini-test",
                "config": {},
                "parsed": {
                    "schema_version": "phase111_gemini_visual_qa.v1",
                    "issues": [
                        {
                            "severity": "warning",
                            "code": "toc_spacing_issue",
                            "message": "目录项编号和标题之间缺少空格。",
                            "repairable": True,
                            "suggested_target": "toc.entry.text_spacing",
                        }
                    ],
                },
            }

    result = Phase111VisualQaChecker().check(
        formatted_docx=tmp_path / "formatted.docx",
        formatted_pdf=formatted_pdf,
        source_docx=None,
        output_dir=tmp_path / "visual",
        options=Phase111VisualQaOptions(enabled=True, render_pages=False, gemini_enabled=True),
        gemini_client=FakeGemini(),
    )

    assert result["status"] == "PASS"
    assert result["issues"] == []
    assert result["artifacts"]["gemini_visual_qa"]["summary"]["warning_count"] == 1


def test_phase111_visual_qa_gemini_missing_config_does_not_fake_fail_local_gate(tmp_path: Path, monkeypatch):
    formatted_pdf = tmp_path / "formatted.pdf"
    formatted_pdf.write_bytes(b"%PDF-1.4\n%%EOF")

    monkeypatch.setattr(Phase111VisualQaChecker, "_pdf_page_count", lambda self, path: 0)
    monkeypatch.setattr(
        Phase111VisualQaChecker,
        "_pdftotext",
        lambda self, pdf_path, out_txt, max_pages: _write_probe_text(out_txt),
    )
    monkeypatch.setattr(Phase111VisualQaChecker, "_render_pages", lambda *args, **kwargs: None)

    class MissingConfigGemini:
        def generate_json(self, **kwargs):
            return {
                "status": "CONFIG_MISSING",
                "model_name": "",
                "config": {},
                "parsed": None,
                "error": "missing config",
            }

    result = Phase111VisualQaChecker().check(
        formatted_docx=tmp_path / "formatted.docx",
        formatted_pdf=formatted_pdf,
        source_docx=None,
        output_dir=tmp_path / "visual",
        options=Phase111VisualQaOptions(enabled=True, render_pages=False, gemini_enabled=True),
        gemini_client=MissingConfigGemini(),
    )

    assert result["status"] == "PASS"
    assert result["artifacts"]["gemini_visual_qa"]["status"] == "CONFIG_MISSING"
    assert result["summary"]["blocking_count"] == 0


def test_phase111_visual_qa_gemini_exception_is_diagnostic_only(tmp_path: Path, monkeypatch):
    formatted_pdf = tmp_path / "formatted.pdf"
    formatted_pdf.write_bytes(b"%PDF-1.4\n%%EOF")

    monkeypatch.setattr(Phase111VisualQaChecker, "_pdf_page_count", lambda self, path: 10)
    monkeypatch.setattr(
        Phase111VisualQaChecker,
        "_pdftotext",
        lambda self, pdf_path, out_txt, max_pages: _write_probe_text(out_txt),
    )
    monkeypatch.setattr(Phase111VisualQaChecker, "_render_pages", lambda *args, **kwargs: None)

    class RaisingGemini:
        def redacted_config(self):
            return {"configured": True}

        def generate_json(self, **kwargs):
            raise TimeoutError("diagnostic timeout")

    result = Phase111VisualQaChecker().check(
        formatted_docx=tmp_path / "formatted.docx",
        formatted_pdf=formatted_pdf,
        source_docx=None,
        output_dir=tmp_path / "visual",
        options=Phase111VisualQaOptions(enabled=True, render_pages=False, gemini_enabled=True),
        gemini_client=RaisingGemini(),
    )

    assert result["status"] == "PASS"
    assert result["artifacts"]["gemini_visual_qa"]["status"] == "ERROR"
    assert result["artifacts"]["gemini_visual_qa"]["summary"]["raw_status"] == "ERROR"
    assert result["summary"]["blocking_count"] == 0


def test_phase111_visual_qa_reuses_extractor_source_pdf(tmp_path: Path, monkeypatch):
    task_root = tmp_path / "task_real"
    inputs = task_root / "inputs"
    extracted = task_root / "source_extracted"
    inputs.mkdir(parents=True)
    extracted.mkdir(parents=True)
    source_docx = inputs / "source.docx"
    source_docx.write_bytes(b"dummy")
    formatted_docx = task_root / "formatted.docx"
    formatted_docx.write_bytes(b"dummy")
    formatted_pdf = task_root / "formatted.pdf"
    formatted_pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    source_pdf = extracted / "pdf" / "source.pdf"
    source_pdf.parent.mkdir()
    source_pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    (extracted / "source_pdf_page_text.json").write_text(
        json.dumps({"pdf_path": str(source_pdf), "summary": {"page_count": 74}}, ensure_ascii=False),
        encoding="utf-8",
    )

    monkeypatch.setattr(Phase111VisualQaChecker, "_pdf_page_count", lambda self, path: 74 if Path(path).name == "source.pdf" else 80)
    monkeypatch.setattr(
        Phase111VisualQaChecker,
        "_pdftotext",
        lambda self, pdf_path, out_txt, max_pages: _write_probe_text(out_txt),
    )
    monkeypatch.setattr(Phase111VisualQaChecker, "_render_pages", lambda *args, **kwargs: None)

    import tools.phase111.visual_qa as visual_mod

    monkeypatch.setattr(visual_mod, "convert_docx_to_pdf", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("source conversion should be reused")))

    result = Phase111VisualQaChecker().check(
        formatted_docx=formatted_docx,
        formatted_pdf=formatted_pdf,
        source_docx=source_docx,
        output_dir=task_root / "visual",
        options=Phase111VisualQaOptions(enabled=True, render_pages=False, gemini_enabled=False),
    )

    assert result["status"] == "PASS"
    assert result["artifacts"]["source_pdf_path"].endswith("source.pdf")
    assert (task_root / "visual" / "source_pdf" / "source.pdf").is_file()


def test_phase111_visual_qa_derives_required_title_from_current_source(tmp_path: Path, monkeypatch):
    formatted_pdf = tmp_path / "formatted.pdf"
    formatted_pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    source_pdf = tmp_path / "source.pdf"
    source_pdf.write_bytes(b"%PDF-1.4\n%%EOF")
    source_docx = tmp_path / "source.docx"
    source_docx.write_bytes(b"dummy")

    def fake_text(self, pdf_path, out_txt, max_pages):
        if Path(pdf_path).name == "source.pdf":
            text = "毕业论文（设计）\n基于Transformer的机器翻译系统设计与实现\n摘  要\n源摘要"
        else:
            text = "基于Transformer的机器翻译系统设计与实现\n目 录\n1 绪论 1\n1.1 研究背景 2\n参考文献 9"
        out_txt.write_text(text, encoding="utf-8")
        return text

    monkeypatch.setattr(Phase111VisualQaChecker, "_pdf_page_count", lambda self, path: 10)
    monkeypatch.setattr(Phase111VisualQaChecker, "_pdftotext", fake_text)
    monkeypatch.setattr(Phase111VisualQaChecker, "_render_pages", lambda *args, **kwargs: None)

    class FakeConv:
        ok = True
        pdf_path = str(source_pdf)

        def to_dict(self):
            return {"ok": True, "pdf_path": self.pdf_path}

    import tools.phase111.visual_qa as visual_mod

    monkeypatch.setattr(visual_mod, "convert_docx_to_pdf", lambda *args, **kwargs: FakeConv())

    result = Phase111VisualQaChecker().check(
        formatted_docx=tmp_path / "formatted.docx",
        formatted_pdf=formatted_pdf,
        source_docx=source_docx,
        output_dir=tmp_path / "visual",
        options=Phase111VisualQaOptions(enabled=True, render_pages=False, gemini_enabled=False),
    )

    assert result["status"] == "PASS"
    assert not any(issue["code"] == "source_title_missing" for issue in result["issues"])


def test_phase111_visual_qa_prompt_declares_template_style_contract(tmp_path: Path, monkeypatch):
    formatted_pdf = tmp_path / "formatted.pdf"
    formatted_pdf.write_bytes(b"%PDF-1.4\n%%EOF")

    monkeypatch.setattr(Phase111VisualQaChecker, "_pdf_page_count", lambda self, path: 10)
    monkeypatch.setattr(
        Phase111VisualQaChecker,
        "_pdftotext",
        lambda self, pdf_path, out_txt, max_pages: _write_probe_text(out_txt),
    )
    monkeypatch.setattr(Phase111VisualQaChecker, "_render_pages", lambda *args, **kwargs: None)

    captured = {}

    class FakeGemini:
        def generate_json(self, **kwargs):
            captured["prompt"] = kwargs["prompt"]
            return {
                "status": "PASS",
                "model_name": "gemini-test",
                "config": {},
                "parsed": {"schema_version": "phase111_gemini_visual_qa.v1", "issues": []},
            }

    result = Phase111VisualQaChecker().check(
        formatted_docx=tmp_path / "formatted.docx",
        formatted_pdf=formatted_pdf,
        source_docx=None,
        output_dir=tmp_path / "visual",
        options=Phase111VisualQaOptions(enabled=True, render_pages=False, gemini_enabled=True),
        gemini_client=FakeGemini(),
    )

    assert result["status"] == "PASS"
    assert "source thesis provides content; reference template provides layout/style" in captured["prompt"]
    assert "page-number style" in captured["prompt"]


def test_phase111_visual_qa_filters_empty_gemini_issue(tmp_path: Path, monkeypatch):
    formatted_pdf = tmp_path / "formatted.pdf"
    formatted_pdf.write_bytes(b"%PDF-1.4\n%%EOF")

    monkeypatch.setattr(Phase111VisualQaChecker, "_pdf_page_count", lambda self, path: 10)
    monkeypatch.setattr(
        Phase111VisualQaChecker,
        "_pdftotext",
        lambda self, pdf_path, out_txt, max_pages: _write_probe_text(out_txt),
    )
    monkeypatch.setattr(Phase111VisualQaChecker, "_render_pages", lambda *args, **kwargs: None)

    class FakeGemini:
        def generate_json(self, **kwargs):
            return {
                "status": "PASS",
                "model_name": "gemini-test",
                "config": {},
                "parsed": {"schema_version": "phase111_gemini_visual_qa.v1", "issues": [{}]},
            }

    result = Phase111VisualQaChecker().check(
        formatted_docx=tmp_path / "formatted.docx",
        formatted_pdf=formatted_pdf,
        source_docx=None,
        output_dir=tmp_path / "visual",
        options=Phase111VisualQaOptions(enabled=True, render_pages=False, gemini_enabled=True),
        gemini_client=FakeGemini(),
    )

    assert result["status"] == "PASS"
    assert result["artifacts"]["gemini_visual_qa"]["issues"] == []


def test_phase111_visual_qa_nonrepairable_gemini_blocking_is_diagnostic_only(tmp_path: Path, monkeypatch):
    formatted_pdf = tmp_path / "formatted.pdf"
    formatted_pdf.write_bytes(b"%PDF-1.4\n%%EOF")

    monkeypatch.setattr(Phase111VisualQaChecker, "_pdf_page_count", lambda self, path: 10)
    monkeypatch.setattr(
        Phase111VisualQaChecker,
        "_pdftotext",
        lambda self, pdf_path, out_txt, max_pages: _write_probe_text(out_txt),
    )
    monkeypatch.setattr(Phase111VisualQaChecker, "_render_pages", lambda *args, **kwargs: None)

    class FakeGemini:
        def generate_json(self, **kwargs):
            return {
                "status": "PASS",
                "model_name": "gemini-test",
                "config": {},
                "parsed": {
                    "schema_version": "phase111_gemini_visual_qa.v1",
                    "issues": [
                        {
                            "severity": "blocking",
                            "code": "page_number_style_mismatch",
                            "message": "source/template page-number style differs",
                            "repairable": False,
                        }
                    ],
                },
            }

    result = Phase111VisualQaChecker().check(
        formatted_docx=tmp_path / "formatted.docx",
        formatted_pdf=formatted_pdf,
        source_docx=None,
        output_dir=tmp_path / "visual",
        options=Phase111VisualQaOptions(enabled=True, render_pages=False, gemini_enabled=True),
        gemini_client=FakeGemini(),
    )

    assert result["status"] == "PASS"
    assert result["issues"] == []
    assert result["artifacts"]["gemini_visual_qa"]["summary"]["blocking_count"] == 1


def _write_probe_text(out_txt: Path) -> str:
    text = "示例技术\n跨校课程学分互认\n目 录\n第1章 绪论 1\n1.1 研究背景 2\n参考文献 9"
    out_txt.write_text(text, encoding="utf-8")
    return text
