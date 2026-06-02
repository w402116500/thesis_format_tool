import json
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx
from tests.test_phase111_extractor import (
    TINY_PNG,
    _inject_docx_image_parts_and_relationships,
    _inject_reference_numbering_and_ref_field,
    _inject_table_cell_equation,
)
from tools.phase111 import (
    PHASE111_AI_PACKAGE_REQUEST_SCHEMA_VERSION,
    PHASE111_AI_PACKAGE_RESULT_SCHEMA_VERSION,
    Phase111AiPackageGeneratorOptions,
    Phase111GeminiClient,
    Phase111GeminiClientOptions,
    Phase111AiPackageGenerator,
    Phase111Extractor,
    Phase111PackageValidator,
    Phase111Manifest,
    Phase111TemplateAnalyzer,
)
from tools.rebuild.visual_qa import ZaGeminiConfig


def test_phase111_ai_package_generator_creates_valid_normalized_md_without_rewriting(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "本文研究原文摘要，不应被改写。", "Normal"),
            ("p", "Abstract", None),
            ("p", "Original English abstract sentence.", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "伴随高校间课程共享不断推进，学分互认流程需要保持原文。", "Normal"),
            ("table", "指标", None),
            ("p", "表 1-1 指标说明", None),
            ("equation", "E=mc^2", None),
            ("p", "第2章 系统设计", "Heading1"),
            ("p", "2.1 总体设计", "Heading2"),
            ("p", "系统设计段落保持原文。引用[1]。", "Normal"),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "正文样式样本。", "Normal"),
        ],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        prompt_dir=tmp_path / "ai" / "prompts",
        response_dir=tmp_path / "ai" / "responses",
    )
    validation = Phase111PackageValidator().validate(tmp_path / "normalized_md")
    prompt = json.loads((tmp_path / "ai" / "prompts" / "ai_package_request.json").read_text(encoding="utf-8"))
    manifest = json.loads((tmp_path / "normalized_md" / "manifest.json").read_text(encoding="utf-8"))
    table_index = json.loads((tmp_path / "normalized_md" / "table_index.json").read_text(encoding="utf-8"))
    equation_index = json.loads((tmp_path / "normalized_md" / "equation_index.json").read_text(encoding="utf-8"))
    reference_index = json.loads((tmp_path / "normalized_md" / "reference_index.json").read_text(encoding="utf-8"))

    assert profile.schema_version == "phase111_template_profile.v1"
    assert result["schema_version"] == PHASE111_AI_PACKAGE_RESULT_SCHEMA_VERSION
    assert result["status"] == "PASS"
    assert validation.status == "PASS"
    assert prompt["schema_version"] == PHASE111_AI_PACKAGE_REQUEST_SCHEMA_VERSION
    assert "Do not rewrite" in prompt["hard_rules"][0]
    assert manifest["chapter_order"] == ["01-绪 论.md", "02-系统设计.md", "REFERENCES.md"]
    assert (tmp_path / "normalized_md" / "00-摘要.md").read_text(encoding="utf-8").find("本文研究原文摘要，不应被改写。") >= 0
    assert (tmp_path / "normalized_md" / "01-绪 论.md").read_text(encoding="utf-8").find("伴随高校间课程共享不断推进") >= 0
    assert (tmp_path / "normalized_md" / "02-系统设计.md").read_text(encoding="utf-8").find("系统设计段落保持原文。引用[1]。") >= 0
    assert table_index["tables"][0]["id"] == "table_001"
    assert equation_index["equations"][0]["id"] == "eq_001"
    assert equation_index["equations"][0]["render"] == "omml"
    assert equation_index["equations"][0]["path"] == "assets/equations/eq_001.xml"
    assert "[[EQUATION:eq_001]]" in (tmp_path / "normalized_md" / "01-绪 论.md").read_text(encoding="utf-8")
    assert "E=mc^2" not in (tmp_path / "normalized_md" / "01-绪 论.md").read_text(encoding="utf-8")
    assert reference_index["references"][0]["raw_text"] == "[1] 张三. 示例文献."
    assert reference_index["inline_citations"][0]["number"] == 1


def test_phase111_ai_package_generator_preserves_table_cell_equation_assets(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("table", "指标", None),
        ],
    )
    _inject_table_cell_equation(source, "factor = 0.5")
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "第1章 绪论", "Heading1"), ("table", "指标", None)],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )

    table_index = json.loads((tmp_path / "normalized_md" / "table_index.json").read_text(encoding="utf-8"))
    equation_index = json.loads((tmp_path / "normalized_md" / "equation_index.json").read_text(encoding="utf-8"))

    assert table_index["tables"][0]["rows"][1][1]["equations"][0]["id"] == "eq_001"
    assert equation_index["equations"][0]["id"] == "eq_001"
    assert equation_index["equations"][0]["path"] == "assets/equations/eq_001.xml"
    assert equation_index["equations"][0]["render"] == "omml"
    assert (tmp_path / "normalized_md" / "assets" / "equations" / "eq_001.xml").is_file()


def test_phase111_ai_package_generator_preserves_word_numbered_references(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "摘要。", "Normal"),
            ("p", "1 绪论", "Heading1"),
            ("p", "正文引用[1]。", "Normal"),
            ("p", "参考文献", None),
            ("p", "Vaswani A. Attention Is All You Need[J].", "Normal"),
        ],
    )
    _inject_reference_numbering_and_ref_field(source)
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "1 绪论", "Heading1"), ("p", "正文样式样本。", "Normal")],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )

    references_md = (tmp_path / "normalized_md" / "REFERENCES.md").read_text(encoding="utf-8")
    reference_index = json.loads((tmp_path / "normalized_md" / "reference_index.json").read_text(encoding="utf-8"))

    assert "[1] Vaswani A. Attention Is All You Need[J]." in references_md
    assert reference_index["references"] == [
        {
            "id": "ref_1",
            "number": 1,
            "raw_text": "[1] Vaswani A. Attention Is All You Need[J].",
            "body_text": "Vaswani A. Attention Is All You Need[J].",
            "source": "REFERENCES.md",
            "source_body_index": 5,
            "source_paragraph_index": 5,
            "source_numbering": {"num_id": "7", "ilvl": "0"},
            "source_numbering_kind": "word_numPr",
        }
    ]
    assert reference_index["inline_citations"][0]["number"] == 1


def test_phase111_ai_package_generator_handles_missing_chapters_as_body_file(tmp_path: Path):
    source = create_minimal_docx(tmp_path / "source.docx", body_items=[("p", "只有正文，没有章节标题。", None)])
    template = create_minimal_docx(tmp_path / "template.docx", body_items=[("p", "摘  要", None)])
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )
    manifest = json.loads((tmp_path / "normalized_md" / "manifest.json").read_text(encoding="utf-8"))

    assert result["status"] == "PASS"
    assert manifest["chapter_order"] == ["01-第1章.md", "REFERENCES.md"]
    assert "只有正文，没有章节标题。" in (tmp_path / "normalized_md" / "01-第1章.md").read_text(encoding="utf-8")


def test_phase111_ai_package_generator_splits_source_toc_out_of_english_abstract(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "中文摘要原文。", "Normal"),
            ("p", "关键词：示例技术", "Normal"),
            ("p", "Abstract", None),
            ("p", "English abstract original.", "Normal"),
            ("p", "Key words: blockchain", "Normal"),
            ("p", "目 录", None),
            ("p", "摘  要 IV", None),
            ("p", "Abstract V", None),
            ("p", "1 绪论 1", None),
            ("p", "1.1 研究背景 1", None),
            ("p", "1 绪论", "Heading1"),
            ("p", "正文原文。", "Normal"),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
    )
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True, body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "1 绪论", "Heading1")])
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )
    en_text = (tmp_path / "normalized_md" / "00-Abstract.md").read_text(encoding="utf-8")
    toc_evidence = (tmp_path / "normalized_md" / "toc_source_evidence.md").read_text(encoding="utf-8")
    validation = Phase111PackageValidator().validate(tmp_path / "normalized_md")

    assert result["status"] == "PASS"
    assert "English abstract original." in en_text
    assert "目 录" not in en_text
    assert "1 绪论 1" not in en_text
    assert "TOC Source Evidence" in toc_evidence
    assert "1 绪论 1" in toc_evidence
    assert validation.status == "PASS"


def test_phase111_ai_package_request_includes_template_heading_display_policy(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "1 绪论", "Heading1"),
            ("p", "1.1研究背景", "Heading2"),
            ("p", "1.1.1 研究方法", None),
            ("p", "正文原文。", "Normal"),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "1.1.1研究方法", None),
            ("p", "模板正文。", "Normal"),
        ],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        prompt_dir=tmp_path / "ai" / "prompts",
    )
    prompt = json.loads((tmp_path / "ai" / "prompts" / "ai_package_request.json").read_text(encoding="utf-8"))
    policy = prompt["template_policy"]["heading_display"]

    assert policy["heading_1"]["numbering_style"] == "chapter_prefix"
    assert policy["heading_1"]["examples"] == ["第1章 绪 论"]
    assert policy["heading_1"]["title_spacing"] == "space_between_short_cjk_chars"
    assert policy["heading_2"]["number_title_separator"] == "space"
    assert policy["heading_3"]["number_title_separator"] == "none"
    assert "Do not copy template thesis heading words" in " ".join(policy["rules"])
    assert "1.1-style headings use ##" in " ".join(policy["rules"])
    assert any("Confirm Markdown heading hierarchy" in rule for rule in prompt["hard_rules"])


def test_phase111_ai_package_fallback_imitates_template_heading_display_without_renaming(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "1 绪论", "Heading1"),
            ("p", "1.1研究背景", "Heading2"),
            ("p", "1.1.1 研究方法", None),
            ("p", "绪论正文原文。", "Normal"),
            ("p", "2 系统开发工具及技术介绍", "Heading1"),
            ("p", "第二章正文原文。", "Normal"),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "1.1.1研究方法", None),
            ("p", "第2章 关键技术介绍", "Heading1"),
        ],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )
    manifest = json.loads((tmp_path / "normalized_md" / "manifest.json").read_text(encoding="utf-8"))
    first_chapter = (tmp_path / "normalized_md" / manifest["chapter_order"][0]).read_text(encoding="utf-8")
    second_chapter = (tmp_path / "normalized_md" / manifest["chapter_order"][1]).read_text(encoding="utf-8")

    assert first_chapter.startswith("# 第1章 绪 论")
    assert "## 1.1 研究背景" in first_chapter
    assert "### 1.1.1研究方法" in first_chapter
    assert second_chapter.startswith("# 第2章 系统开发工具及技术介绍")
    assert "关键技术介绍" not in second_chapter


def test_phase111_ai_package_fallback_does_not_hardcode_chapter_prefix(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "1 绪论", "Heading1"),
            ("p", "1.1研究背景", "Heading2"),
            ("p", "正文原文。", "Normal"),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "1 绪论", "Heading1"),
            ("p", "1.1研究背景", "Heading2"),
        ],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        prompt_dir=tmp_path / "ai" / "prompts",
    )
    prompt = json.loads((tmp_path / "ai" / "prompts" / "ai_package_request.json").read_text(encoding="utf-8"))
    manifest = json.loads((tmp_path / "normalized_md" / "manifest.json").read_text(encoding="utf-8"))
    chapter_text = (tmp_path / "normalized_md" / manifest["chapter_order"][0]).read_text(encoding="utf-8")

    assert prompt["template_policy"]["heading_display"]["heading_1"]["numbering_style"] == "leading_number"
    assert chapter_text.startswith("# 1 绪论")
    assert "# 第1章" not in chapter_text


def test_phase111_ai_package_heading_display_keeps_space_before_latin_title_when_template_is_compact():
    generator = Phase111AiPackageGenerator()
    policy = {
        "heading_3": {
            "number_title_separator": "none",
            "latin_title_separator": "space",
        }
    }

    assert generator._format_heading_display("4.5.3BLEU等评价指标", 3, 4, policy) == "4.5.3 BLEU等评价指标"
    assert generator._format_heading_display("4.6.2验证BLEU结果分析", 3, 4, policy) == "4.6.2验证BLEU结果分析"


def test_phase111_ai_package_section_prompt_requires_semantic_heading_levels(tmp_path: Path):
    generator = Phase111AiPackageGenerator()
    prompt_payload = {
        "hard_rules": ["Do not rewrite thesis text."],
        "template_policy": {
            "heading_display": {
                "rules": ["Imitate reference thesis heading display examples."],
                "heading_1": {"numbering_style": "chapter_prefix"},
                "heading_2": {"number_title_separator": "space"},
                "heading_3": {"number_title_separator": "none"},
            }
        },
    }
    fallback_package = {
        "manifest": Phase111Manifest(
            schema_version="phase111_markdown_package.v1",
            package_type="normalized_source",
            input_dir=".",
            abstract_cn_file="00-摘要.md",
            abstract_en_file="00-Abstract.md",
            reference_file="REFERENCES.md",
            chapter_order=["01-绪论.md", "REFERENCES.md"],
        ),
        "markdown_files": {
            "01-绪论.md": "# 1 绪论\n\n# 1.1 研究背景\n\n# 1.1.1 方法\n",
            "REFERENCES.md": "# 参考文献\n\n[1] 张三. 示例文献.\n",
        },
    }

    spec = generator._section_specs_for_package(fallback_package, prompt_payload)[0]
    prompt = generator._section_prompt(spec, prompt_payload)

    assert "1.1 -> ##" in prompt
    assert "Do not change a 1.1 or 1.1.1 semantic subheading into a # chapter heading." in prompt


def test_phase111_ai_package_starts_chapters_after_front_matter_landmarks(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "原创性声明", None),
            ("p", "本人签名：                                     日期：", None),
            ("p", "摘  要", None),
            ("p", "中文摘要原文。", "Normal"),
            ("p", "Abstract", None),
            ("p", "English abstract original.", "Normal"),
            ("p", "目  录", None),
            ("p", "1 绪论1", None),
            ("p", "1 绪论", "Heading1"),
            ("p", "正文原文。", "Normal"),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )
    manifest = json.loads((tmp_path / "normalized_md" / "manifest.json").read_text(encoding="utf-8"))
    chapter_text = (tmp_path / "normalized_md" / manifest["chapter_order"][0]).read_text(encoding="utf-8")
    validation = Phase111PackageValidator().validate(tmp_path / "normalized_md")

    assert result["status"] == "PASS"
    assert "本人签名" not in manifest["chapter_order"][0]
    assert chapter_text.startswith("# 第1章 绪 论")
    assert "摘  要" not in chapter_text
    assert "Abstract" not in chapter_text
    assert validation.status == "PASS"


def test_phase111_ai_package_splits_numeric_top_level_chapters_after_toc(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        body_items=[
            ("p", "摘  要", None),
            ("p", "中文摘要原文。", "Normal"),
            ("p", "目  录", None),
            ("p", "1 绪论1", None),
            ("p", "2 相关技术介绍4", None),
            ("p", "1 绪论", None),
            ("p", "第一章正文。", "Normal"),
            ("p", "2 相关技术介绍", None),
            ("p", "第二章正文。", "Normal"),
            ("p", "3 数据预处理", None),
            ("p", "第三章正文。", "Normal"),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )
    manifest = json.loads((tmp_path / "normalized_md" / "manifest.json").read_text(encoding="utf-8"))
    first_text = (tmp_path / "normalized_md" / manifest["chapter_order"][0]).read_text(encoding="utf-8")
    second_text = (tmp_path / "normalized_md" / manifest["chapter_order"][1]).read_text(encoding="utf-8")
    third_text = (tmp_path / "normalized_md" / manifest["chapter_order"][2]).read_text(encoding="utf-8")

    assert result["status"] == "PASS"
    assert len([name for name in manifest["chapter_order"] if name.endswith(".md") and name != "REFERENCES.md"]) == 3
    assert all("相关技术介绍4" not in name for name in manifest["chapter_order"])
    assert first_text.startswith("# 第1章 绪 论")
    assert second_text.startswith("# 第2章 相关技术介绍")
    assert third_text.startswith("# 第3章 数据预处理")
    assert "2 相关技术介绍4" not in first_text


def test_phase111_ai_package_uses_anchored_body_image_not_front_media_order(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "封面标题", None),
            ("figure", "", None),
            ("p", "摘  要", None),
            ("p", "中文摘要原文。", "Normal"),
            ("p", "目  录", None),
            ("p", "1 绪论1", None),
            ("p", "3 数据预处理", "Heading1"),
            ("p", "图3.1显示，WMT14语料进入模型训练之前。", "Normal"),
            ("figure", "", None),
            ("p", "图3.1 WMT14语料预处理流程图", None),
        ],
    )
    _inject_docx_image_parts_and_relationships(
        source,
        images={
            "word/media/image1.jpeg": b"\xff\xd8\xff\xe0cover-image",
            "word/media/image10.png": TINY_PNG,
        },
        drawing_rel_ids=["rIdCoverImage", "rIdBodyFigure"],
        relationships={
            "rIdCoverImage": "media/image1.jpeg",
            "rIdBodyFigure": "media/image10.png",
        },
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        source_extracted_dir=tmp_path / "source_extracted",
    )
    figure_index = json.loads((tmp_path / "normalized_md" / "figure_index.json").read_text(encoding="utf-8"))
    manifest = json.loads((tmp_path / "normalized_md" / "manifest.json").read_text(encoding="utf-8"))
    chapter_text = (tmp_path / "normalized_md" / manifest["chapter_order"][0]).read_text(encoding="utf-8")

    assert result["status"] == "PASS"
    assert len(figure_index["figures"]) == 1
    assert figure_index["figures"][0]["image_id"] == "img_002"
    assert figure_index["figures"][0]["source_original_part"] == "word/media/image10.png"
    assert figure_index["figures"][0]["caption"] == "图3.1 WMT14语料预处理流程图"
    assert "assets/images/img_002.png" in chapter_text
    assert "assets/images/img_001.jpeg" not in chapter_text


def test_phase111_ai_package_keeps_compact_caption_bound_to_anchored_image(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "5 系统设计与实现", "Heading1"),
            ("p", "后端实现中，这一过程由翻译路由完成。对应实现如图5.5所示。", "Normal"),
            ("figure", "", None),
            ("p", "图5.5翻译结果写入与返回核心图", None),
        ],
    )
    _inject_docx_image_parts_and_relationships(
        source,
        images={"word/media/image11.png": TINY_PNG},
        drawing_rel_ids=["rIdBodyFigure"],
        relationships={"rIdBodyFigure": "media/image11.png"},
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1"), ("p", "图4.1系统架构图", None)],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        source_extracted_dir=tmp_path / "source_extracted",
    )
    figure_index = json.loads((tmp_path / "normalized_md" / "figure_index.json").read_text(encoding="utf-8"))
    validation = Phase111PackageValidator().validate(tmp_path / "normalized_md")

    assert result["status"] == "PASS"
    assert validation.status == "PASS"
    assert figure_index["figures"][0]["caption"] == "图5.5翻译结果写入与返回核心图"
    assert figure_index["figures"][0]["caption_position"] == "after"


def test_phase111_ai_package_request_includes_vision_page_evidence(tmp_path: Path):
    source = create_minimal_docx(tmp_path / "source.docx", body_items=[("p", "正文。", None)])
    template = create_minimal_docx(tmp_path / "template.docx", body_items=[("p", "摘  要", None)])
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    source_pages = tmp_path / "source_extracted" / "source_pdf_page_text.json"
    template_pages = tmp_path / "template_extracted" / "template_pdf_page_text.json"
    source_image = tmp_path / "source_extracted" / "pages" / "page_001.png"
    source_image.parent.mkdir(parents=True, exist_ok=True)
    source_image.write_bytes(b"png")
    source_pages.write_text(
        json.dumps(
            {
                "schema_version": "phase111_pdf_page_text.v1",
                "ok": True,
                "skipped": False,
                "pdf_path": "source.pdf",
                "pages": [{"page": 1, "text": "源 PDF 页面文本", "image": str(source_image)}],
                "summary": {"page_count": 1},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    template_pages.write_text(
        json.dumps(
            {
                "schema_version": "phase111_pdf_page_text.v1",
                "ok": True,
                "skipped": False,
                "pdf_path": "template.pdf",
                "pages": [{"page": 1, "text": "模板 PDF 页面文本"}],
                "summary": {"page_count": 1},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        source_extracted_dir=tmp_path / "source_extracted",
        template_extracted_dir=tmp_path / "template_extracted",
        prompt_dir=tmp_path / "ai" / "prompts",
    )
    prompt = json.loads((tmp_path / "ai" / "prompts" / "ai_package_request.json").read_text(encoding="utf-8"))

    assert prompt["vision_evidence"]["source"]["available"] is True
    assert prompt["vision_evidence"]["source"]["pages"][0]["text"] == "源 PDF 页面文本"
    assert prompt["vision_evidence"]["source"]["pages"][0]["image"] == str(source_image)
    assert prompt["vision_evidence"]["template"]["pages"][0]["text"] == "模板 PDF 页面文本"


def test_phase111_ai_package_splits_unnumbered_first_chapter_after_english_abstract(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "中文摘要原文。", "Normal"),
            ("p", "Abstract", None),
            ("p", "Original English abstract.", "Normal"),
            ("p", "Keywords: sample", "Normal"),
            ("p", "绪  论", "Heading1"),
            ("p", "1.1研究背景及意义", "Heading2"),
            ("p", "第一章正文必须进入章节文件。", "Normal"),
            ("p", "第2章 关键技术介绍", "Heading1"),
            ("p", "2.1 开发工具简介", "Heading2"),
            ("p", "第二章正文。", "Normal"),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "第1章 绪  论", "Heading1"),
            ("p", "1.1研究背景及意义", "Heading2"),
        ],
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )

    validation = Phase111PackageValidator().validate(tmp_path / "normalized_md")
    manifest = json.loads((tmp_path / "normalized_md" / "manifest.json").read_text(encoding="utf-8"))
    en_abstract = (tmp_path / "normalized_md" / "00-Abstract.md").read_text(encoding="utf-8")
    first_chapter = (tmp_path / "normalized_md" / manifest["chapter_order"][0]).read_text(encoding="utf-8")

    assert result["status"] == "PASS"
    assert validation.status == "PASS"
    assert manifest["chapter_order"][:2] == ["01-绪  论.md", "02-关键技术介绍.md"]
    assert "绪  论" not in en_abstract
    assert "1.1研究背景及意义" not in en_abstract
    assert "第一章正文必须进入章节文件。" not in en_abstract
    assert first_chapter.startswith("# 第1章 绪 论")
    assert "## 1.1研究背景及意义" in first_chapter
    assert "第一章正文必须进入章节文件。" in first_chapter


def test_phase111_package_validator_blocks_abstract_toc_bleed(tmp_path: Path):
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n中文摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nEnglish.\n\n目 录\n\n1 绪论 1\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 1 绪论\n\n正文。\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}), encoding="utf-8")
    (package / "reference_index.json").write_text(json.dumps({"schema_version": "phase111_reference_index.v1", "references": [], "inline_citations": []}), encoding="utf-8")

    validation = Phase111PackageValidator().validate(package)

    assert validation.status == "FAIL"
    assert any(issue.code == "en_abstract_contains_toc" for issue in validation.issues)




def test_phase111_gemini_client_default_loads_project_env():
    client = Phase111GeminiClient()

    assert client.is_configured is True
    config = client.redacted_config()
    assert config["api_key_present"] is True
    assert config["model_name"] == "gemini-3-flash-preview"
    assert "api_key" not in config


def test_phase111_gemini_client_wraps_visual_qa_top_level_issue_list():
    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test"),
        transport=lambda *_: {"text": "[]"},
    )

    result = client.generate_json(
        prompt="return visual qa json",
        response_schema_version="phase111_gemini_visual_qa.v1",
    )

    assert result["status"] == "PASS"
    assert result["parsed"] == {"schema_version": "phase111_gemini_visual_qa.v1", "issues": []}


def test_phase111_gemini_client_options_override_timeout_and_attempts():
    captured = {}

    def transport(url, headers, payload, timeout):
        captured["timeout"] = timeout
        return {"text": '{"schema_version":"phase111_gemini_visual_qa.v1","issues":[]}'}

    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test", max_transport_attempts=3),
        transport=transport,
        options=Phase111GeminiClientOptions(timeout_seconds=7.5, max_transport_attempts=1),
    )

    result = client.generate_json(prompt="{}", response_schema_version="phase111_gemini_visual_qa.v1")

    assert result["status"] == "PASS"
    assert captured["timeout"] == 7.5
    assert client.redacted_config()["max_transport_attempts"] == 1


def test_phase111_gemini_client_rejects_top_level_list_for_package_schema():
    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test"),
        transport=lambda *_: {"text": "[]"},
    )

    result = client.generate_json(
        prompt="return package json",
        response_schema_version="phase111_ai_package_output.v1",
    )

    assert result["status"] == "ERROR"
    assert "must be an object" in result["error"]


def test_phase111_ai_package_generator_gemini_whole_document_mode_writes_valid_package_from_mock_response(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "中文摘要。", None), ("p", "第1章 绪论", "Heading1"), ("p", "正文。", None)],
    )
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True, body_items=[("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")])
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    captured: dict[str, object] = {}

    def transport(url, headers, payload, timeout):
        captured["url"] = url
        captured["payload"] = payload
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "schema_version": "phase111_ai_package_output.v1",
                                        "files": [
                                            {
                                                "path": "manifest.json",
                                                "content": json.dumps(
                                                    {
                                                        "schema_version": "phase111_markdown_package.v1",
                                                        "package_type": "normalized_source",
                                                        "abstract_cn_file": "00-摘要.md",
                                                        "abstract_en_file": "00-Abstract.md",
                                                        "reference_file": "REFERENCES.md",
                                                        "chapter_order": ["01-绪论.md", "REFERENCES.md"],
                                                    },
                                                    ensure_ascii=False,
                                                ),
                                            },
                                            {"path": "00-摘要.md", "content": "# 摘  要\n\n中文摘要。\n"},
                                            {"path": "00-Abstract.md", "content": "# Abstract\n\n"},
                                            {"path": "01-绪论.md", "content": "# 第1章 绪论\n\n正文。\n"},
                                            {"path": "REFERENCES.md", "content": "# 参考文献\n\n"},
                                            {"path": "table_index.json", "content": '{"schema_version":"phase111_table_index.v1","tables":[]}'},
                                            {"path": "figure_index.json", "content": '{"schema_version":"phase111_figure_index.v1","figures":[]}'},
                                            {"path": "reference_index.json", "content": '{"schema_version":"phase111_reference_index.v1","references":[],"inline_citations":[]}'},
                                            {"path": "equation_index.json", "content": '{"schema_version":"phase111_equation_index.v1","equations":[]}'},
                                        ],
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    }
                }
            ]
        }

    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test"),
        transport=transport,
    )
    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        response_dir=tmp_path / "ai" / "responses",
        options=Phase111AiPackageGeneratorOptions(mode="gemini", model_name="gemini-test", gemini_generation_strategy="whole_document"),
        gemini_client=client,
    )

    assert result["status"] == "PASS"
    assert result["mode"] == "gemini"
    assert result["model_provider"] == "zatechs_gemini"
    assert "secret-token" not in (tmp_path / "ai" / "responses" / "gemini_ai_package_response.json").read_text(encoding="utf-8")
    assert captured["url"] == "https://api.zetatechs.com/v1beta/models/gemini-test:generateContent"
    assert Phase111PackageValidator().validate(tmp_path / "normalized_md").status == "PASS"
    assert "正文。" in (tmp_path / "normalized_md" / "01-绪论.md").read_text(encoding="utf-8")


def test_phase111_ai_package_generator_gemini_mode_fails_without_config(tmp_path: Path):
    source = create_minimal_docx(tmp_path / "source.docx", body_items=[("p", "正文。", None)])
    template = create_minimal_docx(tmp_path / "template.docx", body_items=[("p", "摘  要", None)])
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    client = Phase111GeminiClient(ZaGeminiConfig(), transport=lambda *_: (_ for _ in ()).throw(AssertionError("transport must not run")))

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        response_dir=tmp_path / "ai" / "responses",
        options=Phase111AiPackageGeneratorOptions(mode="gemini"),
        gemini_client=client,
    )

    assert result["status"] == "FAIL"
    assert result["summary"]["ai_status"] == "CONFIG_MISSING"
    assert not (tmp_path / "normalized_md" / "manifest.json").exists()


def test_phase111_ai_package_generator_gemini_mode_fails_invalid_schema(tmp_path: Path):
    source = create_minimal_docx(tmp_path / "source.docx", body_items=[("p", "正文。", None)])
    template = create_minimal_docx(tmp_path / "template.docx", body_items=[("p", "摘  要", None)])
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test"),
        transport=lambda *_: {"text": '{"schema_version":"wrong.v1","files":[]}'},
    )
    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        response_dir=tmp_path / "ai" / "responses",
        options=Phase111AiPackageGeneratorOptions(mode="gemini", model_name="gemini-test", gemini_generation_strategy="whole_document"),
        gemini_client=client,
    )

    assert result["status"] == "FAIL"
    assert result["summary"]["ai_status"] == "INVALID_SCHEMA"


def test_phase111_ai_package_generator_gemini_mode_can_normalize_array_indexes(tmp_path: Path):
    source = create_minimal_docx(tmp_path / "source.docx", body_items=[("p", "摘  要", None), ("p", "中文摘要。", None), ("p", "第1章 绪论", "Heading1"), ("p", "正文。", None)], include_heading_styles=True)
    template = create_minimal_docx(tmp_path / "template.docx", body_items=[("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")], include_heading_styles=True)
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    files = [
        {"path": "manifest.json", "content": json.dumps({"schema_version": "phase111_markdown_package.v1", "abstract_cn_file": "00-摘要.md", "abstract_en_file": "00-Abstract.md", "reference_file": "REFERENCES.md", "chapter_order": ["01-绪论.md", "REFERENCES.md"]}, ensure_ascii=False)},
        {"path": "00-摘要.md", "content": "# 摘  要\n\n中文摘要。\n"},
        {"path": "00-Abstract.md", "content": "# Abstract\n\n"},
        {"path": "01-绪论.md", "content": "# 第1章 绪论\n\n正文。\n"},
        {"path": "REFERENCES.md", "content": "# 参考文献\n\n"},
        {"path": "table_index.json", "content": "[]"},
        {"path": "figure_index.json", "content": "[]"},
        {"path": "reference_index.json", "content": "[]"},
        {"path": "equation_index.json", "content": "[]"},
    ]
    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test"),
        transport=lambda *_: {"text": json.dumps({"schema_version": "phase111_ai_package_output.v1", "files": files}, ensure_ascii=False)},
    )

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        options=Phase111AiPackageGeneratorOptions(mode="gemini", model_name="gemini-test", gemini_generation_strategy="whole_document"),
        gemini_client=client,
    )

    assert result["status"] == "PASS"
    assert json.loads((tmp_path / "normalized_md" / "table_index.json").read_text(encoding="utf-8"))["tables"] == []


def test_phase111_ai_package_generator_gemini_invalid_package_falls_back_when_allowed(tmp_path: Path):
    source = create_minimal_docx(tmp_path / "source.docx", body_items=[("p", "摘  要", None), ("p", "中文摘要。", None), ("p", "第1章 绪论", "Heading1")], include_heading_styles=True)
    template = create_minimal_docx(tmp_path / "template.docx", body_items=[("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")], include_heading_styles=True)
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test"),
        transport=lambda *_: {"text": json.dumps({"schema_version": "phase111_ai_package_output.v1", "files": [{"path": "manifest.json", "content": "[]"}]})},
    )

    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        options=Phase111AiPackageGeneratorOptions(mode="gemini", model_name="gemini-test", allow_fallback_on_ai_failure=True, gemini_generation_strategy="whole_document"),
        gemini_client=client,
    )

    assert result["status"] == "PASS"
    assert result["summary"]["ai_status"] == "INVALID_PACKAGE"
    assert (tmp_path / "normalized_md" / "manifest.json").is_file()



def test_phase111_ai_package_generator_gemini_by_section_generates_markdown_files(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "中文摘要原文。", None),
            ("p", "Abstract", None),
            ("p", "English abstract original.", None),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文原文。", None),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
    )
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True, body_items=[("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")])
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    calls: list[dict[str, object]] = []

    def transport(url, headers, payload, timeout):
        prompt = payload["contents"][0]["parts"][0]["text"]
        marker = "输入：\n"
        request = json.loads(prompt.split(marker, 1)[1])
        section = request["section"]
        calls.append({"path": section["path"], "prompt_length": len(prompt)})
        content = section["source_markdown"].replace("# 第1章 绪论", "# 第1章 绪 论")
        return {
            "text": json.dumps(
                {
                    "schema_version": "phase111_ai_section_output.v1",
                    "section_id": section["section_id"],
                    "path": section["path"],
                    "content_md": content,
                },
                ensure_ascii=False,
            )
        }

    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test"),
        transport=transport,
    )
    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        response_dir=tmp_path / "ai" / "responses",
        options=Phase111AiPackageGeneratorOptions(mode="gemini", model_name="gemini-test"),
        gemini_client=client,
    )

    assert result["status"] == "PASS"
    assert result["summary"]["ai_status"] == "PASS"
    assert result["summary"]["gemini_generation_strategy"] == "by_section"
    assert result["summary"]["content_lock_status"] == "PASS"
    assert len(calls) >= 4
    assert all(call["prompt_length"] < 20000 for call in calls)
    assert "正文原文。" in (tmp_path / "normalized_md" / "01-绪论.md").read_text(encoding="utf-8")
    response = json.loads((tmp_path / "ai" / "responses" / "gemini_ai_package_sections_response.json").read_text(encoding="utf-8"))
    assert response["generation_strategy"] == "by_section"
    assert response["passed_count"] == len(calls)


def test_phase111_ai_package_generator_content_lock_falls_back_on_ai_body_addition(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "中文摘要原文。", None),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文原文。", None),
        ],
    )
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True, body_items=[("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")])
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    def transport(url, headers, payload, timeout):
        prompt = payload["contents"][0]["parts"][0]["text"]
        request = json.loads(prompt.split("输入：\n", 1)[1])
        section = request["section"]
        content = section["source_markdown"]
        if section["path"] == "01-绪论.md":
            content = "# 第1章 绪论\n\n正文原文。\n\nAI分块标记。\n"
        return {"text": json.dumps({"schema_version": "phase111_ai_section_output.v1", "section_id": section["section_id"], "path": section["path"], "content_md": content}, ensure_ascii=False)}

    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test"),
        transport=transport,
    )
    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        response_dir=tmp_path / "ai" / "responses",
        options=Phase111AiPackageGeneratorOptions(mode="gemini", model_name="gemini-test", allow_fallback_on_ai_failure=True),
        gemini_client=client,
    )

    lock_report = json.loads((tmp_path / "normalized_md" / "content_lock_report.json").read_text(encoding="utf-8"))

    assert result["status"] == "PASS"
    assert result["summary"]["ai_status"] == "CONTENT_LOCK_FALLBACK"
    assert result["summary"]["content_lock_status"] == "PASS"
    assert result["summary"]["content_lock_source_status"] == "FAIL"
    assert result["summary"]["content_lock_fallback_used"] is True
    assert lock_report["fallback_used"] is True
    assert lock_report["source_issue_count"] >= 1
    assert "AI分块标记" not in (tmp_path / "normalized_md" / "01-绪论.md").read_text(encoding="utf-8")


def test_phase111_ai_package_generator_gemini_by_section_partial_fallback(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[("p", "摘  要", None), ("p", "中文摘要。", None), ("p", "第1章 绪论", "Heading1"), ("p", "正文原文。", None)],
    )
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True, body_items=[("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")])
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    def transport(url, headers, payload, timeout):
        prompt = payload["contents"][0]["parts"][0]["text"]
        request = json.loads(prompt.split("输入：\n", 1)[1])
        section = request["section"]
        if section["path"] == "01-绪论.md":
            return {"text": json.dumps({"schema_version": "phase111_ai_section_output.v1", "section_id": section["section_id"], "path": section["path"], "content_md": "# 第1章 绪论\n\n模板演示\n"}, ensure_ascii=False)}
        return {"text": json.dumps({"schema_version": "phase111_ai_section_output.v1", "section_id": section["section_id"], "path": section["path"], "content_md": section["source_markdown"]}, ensure_ascii=False)}

    client = Phase111GeminiClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="secret-token", model_name="gemini-test"),
        transport=transport,
    )
    result = Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
        response_dir=tmp_path / "ai" / "responses",
        options=Phase111AiPackageGeneratorOptions(mode="gemini", model_name="gemini-test", allow_fallback_on_ai_failure=True),
        gemini_client=client,
    )

    assert result["status"] == "PASS"
    assert result["summary"]["ai_status"] == "PARTIAL"
    assert "正文原文。" in (tmp_path / "normalized_md" / "01-绪论.md").read_text(encoding="utf-8")
    assert "模板演示" not in (tmp_path / "normalized_md" / "01-绪论.md").read_text(encoding="utf-8")
    response = json.loads((tmp_path / "ai" / "responses" / "gemini_ai_package_sections_response.json").read_text(encoding="utf-8"))
    assert response["failed_count"] == 1


def test_phase111_ai_package_generator_by_section_prompt_compacts_bloated_policy_and_vision():
    generator = Phase111AiPackageGenerator()
    manifest = Phase111Manifest(chapter_order=["01-绪论.md", "REFERENCES.md"])
    fallback_package = {
        "manifest": manifest,
        "markdown_files": {
            "00-摘要.md": "# 摘  要\n\n摘要原文。\n",
            "00-Abstract.md": "# Abstract\n\nAbstract original.\n",
            "01-绪论.md": "# 第1章 绪论\n\n正文原文。\n",
            "REFERENCES.md": "# 参考文献\n\n[1] 张三. 示例文献.\n",
        },
    }
    prompt_payload = {
        "hard_rules": ["Do not rewrite thesis text."],
        "template_policy": {
            "toc": "word_toc_field",
            "table": "three_line_table",
            "section_profiles": {"huge": "模板剖面" * 20000},
            "front_template": {"huge": "封面剖面" * 20000},
        },
        "vision_evidence": {
            "source": {"available": True, "page_count": 99, "pages": [{"page": 1, "text": "源页面文本" * 2000}]},
            "template": {"available": True, "page_count": 88, "pages": [{"page": 1, "text": "模板页面文本" * 2000}]},
        },
    }

    specs = generator._section_specs_for_package(fallback_package, prompt_payload)
    prompts = [generator._section_prompt(spec, prompt_payload) for spec in specs]

    assert len(specs) == 4
    assert all(len(prompt) < 12000 for prompt in prompts)
    assert all("模板剖面" not in prompt for prompt in prompts)
    assert all("封面剖面" not in prompt for prompt in prompts)
    assert all(prompt.count("源页面文本") < 200 for prompt in prompts)
