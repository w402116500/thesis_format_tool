import json
from pathlib import Path
import zipfile

from lxml import etree

from tests.fixtures.docx_factory import create_minimal_docx
from tools.phase111.pipeline import run_phase111_pipeline

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


def test_phase111_pipeline_runs_end_to_end_and_writes_latest_output(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "摘要原文。", "Normal"),
            ("p", "Abstract", None),
            ("p", "Abstract original.", "Normal"),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文原文。", "Normal"),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )

    result = run_phase111_pipeline(
        source_docx=source,
        template_docx=template,
        output_dir=tmp_path / "phase111",
        task_id="task_unit",
        refresh_fields=False,
        export_pdf=False,
        visual_qa=False,
    )
    latest = json.loads((tmp_path / "phase111" / "latest-output.json").read_text(encoding="utf-8"))

    assert result.status == "WARN"
    assert result.summary["official_gate_status"] == "VISUAL_QA_SKIPPED"
    assert result.summary["visual_qa_required_for_pass"] is True
    assert result.summary["content_lock_status"] == "PASS"
    assert result.summary["structure_index_recorded"] is True
    assert result.summary["front_section_evidence_recorded"] is True
    assert result.summary["repair_plan_source"] == "deterministic_qa_issue_mapping"
    assert result.summary["structural_qa_status"] == "PASS"
    assert Path(result.artifacts["formatted_docx"]).is_file()
    assert Path(result.artifacts["template_profile"]).is_file()
    assert Path(result.artifacts["structural_qa"]).is_file()
    assert Path(result.artifacts["normalized_md"]).is_dir()
    assert latest["task_id"] == "task_unit"
    assert latest["summary"]["package_validation_status"] == "PASS"
    assert latest["summary"]["visual_qa_status"] == "SKIP"
    assert latest["summary"]["official_gate_status"] == "VISUAL_QA_SKIPPED"
    assert latest["summary"]["ai_mode"] == "deterministic_fallback"
    assert latest["summary"]["vision_evidence_collected"] is False
    assert latest["summary"]["front_matter_boundary_policy"] == "page_break"
    assert latest["summary"]["body_start_break_policy"] == "section_break_next_page"


def test_phase111_pipeline_uses_source_front_matter_not_template_sample_cover(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "基于示例技术的论文格式处理系统设计与实现", None),
            ("p", "摘  要", None),
            ("p", "摘要原文。", "Normal"),
            ("p", "Abstract", None),
            ("p", "Abstract original.", "Normal"),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文原文。", "Normal"),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "基于示例框架的模板演示系统设计与实现", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )

    result = run_phase111_pipeline(
        source_docx=source,
        template_docx=template,
        output_dir=tmp_path / "phase111-front",
        task_id="task_front",
        export_pdf=False,
        visual_qa=False,
    )

    with zipfile.ZipFile(result.artifacts["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    text = "".join(root.xpath(".//w:t/text()", namespaces=NS))
    profile = json.loads(Path(result.artifacts["template_profile"]).read_text(encoding="utf-8"))

    assert result.status == "WARN"
    assert "基于示例技术的论文格式处理系统设计与实现" in text
    assert "模板演示" not in text
    assert profile["front_template"]["mode"] == "reference_cover_ai_mapped"
    assert Path(result.artifacts["cover_mapping"]).is_file()
    assert Path(result.artifacts["cover_mapping_result"]).is_file()
    assert result.summary["cover_mapping_status"] in {"PASS", "WARN"}


def test_phase111_pipeline_overrides_template_front_matter_date_from_source_cover(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("table", "毕业论文（设计）\n基于示例技术的论文格式处理系统设计与实现\n二〇二六年四月", None),
            ("p", "摘  要", None),
            ("p", "摘要。", "Normal"),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文。", "Normal"),
        ],
        header_text="源论文学校毕业论文（设计）",
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板学校", None),
            ("p", "基于示例框架的模板演示系统设计与实现", None),
            ("p", "日  期：2025 年 5 月 20 日", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪论", "Heading1"),
        ],
        header_text="模板学校本科毕业设计（论文）",
    )

    result = run_phase111_pipeline(
        source_docx=source,
        template_docx=template,
        output_dir=tmp_path / "phase111-date",
        task_id="task_date",
        export_pdf=False,
        visual_qa=False,
    )

    with zipfile.ZipFile(result.artifacts["formatted_docx"]) as zf:
        text = "".join(etree.fromstring(zf.read("word/document.xml")).xpath(".//w:t/text()", namespaces=NS))
    profile = json.loads(Path(result.artifacts["template_profile"]).read_text(encoding="utf-8"))

    assert result.status == "WARN"
    assert "二〇二六年四月" in text
    assert "2025 年 5 月 20 日" not in text
    assert any(item["old_text"] == "2025 年 5 月 20 日" for item in profile["content_overrides"]["text_replacements"])


def test_phase111_pipeline_cli_command(tmp_path: Path, capsys):
    from tools.cli import main

    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "摘要。", "Normal"),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文。", "Normal"),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )

    code = main(
        [
            "phase111-pipeline",
            "--template",
            str(template),
            "--input",
            str(source),
            "--output-dir",
            str(tmp_path / "phase111-cli"),
            "--task-id",
            "task_cli",
            "--no-pdf",
            "--no-visual-qa",
        ]
    )
    captured = capsys.readouterr()

    assert code == 0
    assert "PHASE111_PIPELINE_OK" in captured.out
    assert (tmp_path / "phase111-cli" / "latest-output.json").is_file()


def test_phase111_pipeline_runs_bounded_repair_loop(tmp_path: Path, monkeypatch):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "摘要。", "Normal"),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文。", "Normal"),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )
    call_count = {"count": 0}

    class FakeStructuralQa:
        def check(self, **kwargs):
            call_count["count"] += 1
            out_json = Path(kwargs["out_json"])
            if call_count["count"] == 1:
                payload = {
                    "schema_version": "phase111_structural_qa.v1",
                    "status": "FAIL",
                    "issues": [
                        {
                            "severity": "blocking",
                            "code": "body_section_break_missing",
                            "message": "body section break is missing",
                            "repairable": True,
                            "suggested_target": "section_policy.body.start_break",
                        }
                    ],
                    "summary": {"blocking_count": 1, "warning_count": 0},
                }
            else:
                payload = {
                    "schema_version": "phase111_structural_qa.v1",
                    "status": "PASS",
                    "issues": [],
                    "summary": {"blocking_count": 0, "warning_count": 0},
                }
            out_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            return payload

    import tools.phase111.pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "Phase111StructuralQaChecker", lambda: FakeStructuralQa())

    result = run_phase111_pipeline(
        source_docx=source,
        template_docx=template,
        output_dir=tmp_path / "phase111-repair",
        task_id="task_repair",
        export_pdf=False,
        visual_qa=False,
        max_repair_rounds=1,
    )

    latest = json.loads((tmp_path / "phase111-repair" / "latest-output.json").read_text(encoding="utf-8"))
    round_1 = tmp_path / "phase111-repair" / "task_repair" / "render_rounds" / "round_1"

    assert result.status == "WARN"
    assert call_count["count"] == 2
    assert result.summary["repair_loop_enabled"] is True
    assert result.summary["render_round_count"] == 2
    assert result.summary["repair_execution_count"] == 1
    assert result.summary["repair_applied_count"] == 1
    assert result.summary["repair_plan_source"] == "deterministic_qa_issue_mapping"
    assert result.summary["gemini_repair_plan_enabled"] is False
    assert (round_1 / "repair_plan.json").is_file()
    assert (round_1 / "repair_execution.json").is_file()
    assert latest["artifacts"]["rounds"][0]["repair_plan_source"] == "deterministic_qa_issue_mapping"
    assert latest["artifacts"]["rounds"][0]["repair_status"] == "PASS"


def test_phase111_pipeline_collects_vision_evidence_when_enabled(tmp_path: Path, monkeypatch):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "摘要。", "Normal"), ("p", "第1章 绪论", "Heading1"), ("p", "正文。", "Normal")],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )

    class FakeExtractor:
        def extract_docx(self, docx_path, output_dir, **kwargs):
            from tools.phase111.schemas import Phase111ExtractionResult

            out = Path(output_dir)
            out.mkdir(parents=True, exist_ok=True)
            document_id = kwargs["document_id"]
            raw_path = out / f"{document_id}_docx_raw_text.json"
            raw_path.write_text(
                json.dumps(
                    {
                        "schema_version": "phase111_docx_raw_text.v1",
                        "items": [
                            {"type": "paragraph", "text": "摘  要", "role_hint": "cn_abstract_title", "body_index": 0},
                            {"type": "paragraph", "text": "摘要。", "role_hint": "body_text", "body_index": 1},
                            {"type": "paragraph", "text": "第1章 绪论", "role_hint": "chapter_heading_candidate", "body_index": 2},
                            {"type": "paragraph", "text": "正文。", "role_hint": "body_text", "body_index": 3},
                        ],
                        "images": [],
                        "equations": [],
                        "summary": {"item_count": 4},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            page_json = out / f"{document_id}_pdf_page_text.json"
            page_json.write_text(
                json.dumps(
                    {
                        "schema_version": "phase111_pdf_page_text.v1",
                        "ok": True,
                        "skipped": False,
                        "pdf_path": f"{document_id}.pdf",
                        "pages": [{"page": 1, "text": f"{document_id} page text"}],
                        "summary": {"page_count": 1},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            return Phase111ExtractionResult(
                status="PASS",
                document_id=document_id,
                source_docx=str(docx_path),
                output_dir=str(out),
                artifacts={
                    "docx_raw_text": str(raw_path),
                    "pdf": {"page_text_json": str(page_json)},
                    "images": [],
                    "equations": [],
                },
                summary={"pdf_page_count": 1},
            )

    import tools.phase111.pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "Phase111Extractor", lambda: FakeExtractor())
    result = run_phase111_pipeline(
        source_docx=source,
        template_docx=template,
        output_dir=tmp_path / "phase111-vision",
        task_id="task_vision",
        export_pdf=False,
        visual_qa=False,
        collect_vision_evidence=True,
        render_extraction_pages=False,
    )
    prompt = json.loads((tmp_path / "phase111-vision" / "task_vision" / "ai" / "prompts" / "ai_package_request.json").read_text(encoding="utf-8"))

    assert result.summary["vision_evidence_collected"] is True
    assert result.summary["source_extraction_pdf_page_count"] == 1
    assert prompt["vision_evidence"]["source"]["pages"][0]["text"] == "source page text"
    assert prompt["vision_evidence"]["template"]["pages"][0]["text"] == "template page text"


def test_phase111_pipeline_stops_before_render_when_package_validation_fails(tmp_path: Path, monkeypatch):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "摘要。", "Normal"), ("p", "第1章 绪论", "Heading1")],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )

    class FakeAiPackageGenerator:
        def generate(self, **kwargs):
            out = Path(kwargs["output_dir"])
            out.mkdir(parents=True, exist_ok=True)
            validation_path = out / "package_validation.json"
            validation_path.write_text(
                json.dumps(
                    {
                        "schema_version": "phase111_package_validation.v1",
                        "status": "FAIL",
                        "issues": [
                            {
                                "severity": "blocking",
                                "code": "en_abstract_contains_chapter",
                                "path": "00-Abstract.md",
                                "message": "English abstract contains chapter text.",
                            }
                        ],
                        "summary": {"blocking_count": 1},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            result = {
                "schema_version": "phase111_ai_package_result.v1",
                "status": "FAIL",
                "package_validation": str(validation_path),
                "summary": {
                    "validation_status": "FAIL",
                    "validation_blocking_count": 1,
                    "content_lock_status": "PASS",
                    "structure_index_status": "PASS",
                },
            }
            (out / "ai_package_result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            (out / "content_lock_report.json").write_text(json.dumps({"status": "PASS"}), encoding="utf-8")
            (out / "structure_index.json").write_text(json.dumps({"status": "PASS"}), encoding="utf-8")
            return result

    class ForbiddenRenderer:
        def render(self, **kwargs):
            raise AssertionError("renderer must not run after package validation failure")

    import tools.phase111.pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "Phase111AiPackageGenerator", lambda: FakeAiPackageGenerator())
    monkeypatch.setattr(pipeline_mod, "Phase111Renderer", lambda: ForbiddenRenderer())
    events = []

    result = run_phase111_pipeline(
        source_docx=source,
        template_docx=template,
        output_dir=tmp_path / "phase111-package-fail",
        task_id="task_package_fail",
        export_pdf=False,
        visual_qa=False,
        progress_callback=events.append,
    )

    latest = json.loads((tmp_path / "phase111-package-fail" / "latest-output.json").read_text(encoding="utf-8"))

    assert result.status == "FAIL"
    assert result.summary["failure_stage"] == "package_validation"
    assert result.summary["package_validation_status"] == "FAIL"
    assert result.summary["package_blocking_issues"][0]["code"] == "en_abstract_contains_chapter"
    assert result.summary["render_round_count"] == 0
    assert result.artifacts["formatted_docx"] is None
    assert not (tmp_path / "phase111-package-fail" / "task_package_fail" / "render_rounds" / "round_1" / "formatted.docx").exists()
    assert latest["summary"]["failure_stage"] == "package_validation"
    assert any(event["level"] == "error" and "en_abstract_contains_chapter" in str(event.get("detail")) for event in events)


def test_phase111_pipeline_passes_gemini_visual_qa_flag(tmp_path: Path, monkeypatch):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "摘要。", "Normal"), ("p", "第1章 绪论", "Heading1"), ("p", "正文。", "Normal")],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )
    captured = {}

    class FakeVisualQa:
        def check(self, **kwargs):
            captured["gemini_enabled"] = kwargs["options"].gemini_enabled
            out = Path(kwargs["output_dir"])
            out.mkdir(parents=True, exist_ok=True)
            payload = {
                "schema_version": "phase111_visual_qa.v1",
                "status": "PASS",
                "issues": [],
                "summary": {"blocking_count": 0, "warning_count": 0},
                "artifacts": {"gemini_visual_qa": {"status": "PASS"}},
            }
            (out / "visual_qa.json").write_text(json.dumps(payload), encoding="utf-8")
            return payload

    import tools.phase111.pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "Phase111VisualQaChecker", lambda: FakeVisualQa())

    result = run_phase111_pipeline(
        source_docx=source,
        template_docx=template,
        output_dir=tmp_path / "phase111-gemini-visual",
        task_id="task_gemini_visual",
        export_pdf=False,
        visual_qa=True,
        gemini_visual_qa=True,
    )

    assert captured["gemini_enabled"] is True
    assert result.summary["gemini_visual_qa_enabled"] is True
    assert result.summary["gemini_visual_qa_status"] == "PASS"


def test_phase111_pipeline_uses_gemini_cover_mapping_mode_with_fallback(tmp_path: Path, monkeypatch):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[("p", "源论文题名设计与实现", None), ("p", "摘  要", None), ("p", "摘要。", "Normal"), ("p", "第1章 绪论", "Heading1")],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板题名设计与实现", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )

    class FakeCoverMappingGenerator:
        def generate(self, **kwargs):
            mapping = dict(kwargs["deterministic_mapping"])
            mapping["notes"] = ["fake_gemini_fallback"]
            Path(kwargs["output_json"]).write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
            return {
                "schema_version": "phase111_cover_mapping_ai_result.v1",
                "status": "WARN",
                "mode": kwargs["options"].mode,
                "mapping_source": "deterministic_fallback",
                "ai_status": "CONFIG_MISSING",
                "fallback_used": True,
            }

    import tools.phase111.pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "Phase111CoverMappingGenerator", lambda: FakeCoverMappingGenerator())
    result = run_phase111_pipeline(
        source_docx=source,
        template_docx=template,
        output_dir=tmp_path / "phase111-cover-gemini",
        task_id="task_cover_gemini",
        export_pdf=False,
        visual_qa=False,
        cover_mapping_mode="gemini",
    )

    assert result.status == "WARN"
    assert result.summary["cover_mapping_mode"] == "gemini"
    assert result.summary["cover_mapping_generation_status"] == "WARN"
    assert result.summary["cover_mapping_source"] == "deterministic_fallback"
    assert result.summary["cover_mapping_ai_status"] == "CONFIG_MISSING"
    assert result.artifacts["cover_mapping_generation"]["fallback_used"] is True
