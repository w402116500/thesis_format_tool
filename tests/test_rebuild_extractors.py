from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx
from tools.rebuild import (
    CONTENT_BLOCKS_SCHEMA_VERSION,
    TEMPLATE_SLOTS_SCHEMA_VERSION,
    TemplateSlotDetector,
    ThesisContentExtractor,
)


def _sample_thesis(path: Path) -> Path:
    return create_minimal_docx(
        path,
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("1.1 研究背景", "Heading2"),
            ("这是正文段落。", None),
            ("图 1-1 系统结构", None),
            ("表 1-1 实验结果", None),
            ("参考文献", None),
            ("[1] 张三. 示例文献.", None),
        ],
    )


def test_thesis_content_extractor_builds_content_blocks(tmp_path: Path):
    thesis = _sample_thesis(tmp_path / "thesis.docx")
    out_json = tmp_path / "content_blocks.json"

    block_set = ThesisContentExtractor().extract(thesis, source_document_id="doc-thesis", out_json=out_json)

    assert block_set.schema_version == CONTENT_BLOCKS_SCHEMA_VERSION
    assert out_json.exists()
    assert block_set.summary["source_paragraph_count"] == 7
    assert block_set.summary["block_count"] >= 7
    roles = [block.role for block in block_set.blocks]
    block_types = [block.block_type for block in block_set.blocks]
    assert roles[:3] == ["heading_1", "heading_2", "body"]
    assert "heading" in block_types
    assert "paragraph" in block_types
    assert "figure_caption" in block_types
    assert "table_caption" in block_types
    assert "reference_heading" in block_types
    assert "reference_item" in block_types
    assert any(block.source_position_id and block.source_position_id.startswith("pos:") for block in block_set.blocks)
    assert all("<w:" not in block.text_preview for block in block_set.blocks)


def test_thesis_content_extractor_p1_objects_include_refs_and_review_flags(tmp_path: Path):
    thesis = create_minimal_docx(
        tmp_path / "thesis_objects.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("table", "单元格", None),
            ("p", "表 1-1 实验结果", None),
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
        ],
    )

    block_set = ThesisContentExtractor().extract(thesis, source_document_id="doc-thesis")

    table_blocks = [block for block in block_set.blocks if block.block_type == "table"]
    figure_blocks = [block for block in block_set.blocks if block.block_type == "figure"]
    captions = [block for block in block_set.blocks if block.block_type in {"table_caption", "figure_caption"}]
    assert table_blocks
    assert figure_blocks
    assert captions
    assert all(block.object_ref for block in table_blocks + figure_blocks)
    assert all(block.requires_review for block in table_blocks + figure_blocks)
    assert all(block.source_position_id and block.source_position_id.startswith("pos:") for block in table_blocks + figure_blocks)


def test_thesis_content_extractor_preserves_source_body_order_and_skips_derived_caption_objects(tmp_path: Path):
    thesis = create_minimal_docx(
        tmp_path / "thesis_ordered.docx",
        include_heading_styles=True,
        body_items=[
            ("table", "封面表格", None),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文一", None),
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
            ("p", "正文二", None),
            ("table", "正文表格", None),
            ("p", "表 1-1 实验结果", None),
        ],
    )

    block_set = ThesisContentExtractor().extract(thesis, source_document_id="doc-thesis")

    ordered_types = [block.block_type for block in block_set.blocks]
    ordered_text = [block.text_preview for block in block_set.blocks]
    assert ordered_types[:3] == ["table", "heading", "paragraph"]
    assert ordered_text[0] == "封面表格"
    figure_index = next(index for index, block in enumerate(block_set.blocks) if block.block_type == "figure")
    figure_caption_index = next(index for index, block in enumerate(block_set.blocks) if block.block_type == "figure_caption")
    table_indices = [index for index, block in enumerate(block_set.blocks) if block.block_type == "table"]
    table_caption_index = next(index for index, block in enumerate(block_set.blocks) if block.block_type == "table_caption")
    assert ordered_text.index("正文一") < figure_index < figure_caption_index < ordered_text.index("正文二")
    assert ordered_text.index("正文二") < table_indices[-1] < table_caption_index
    assert block_set.summary["source_ordering"] == "document_body_child_index"
    assert block_set.summary["derived_caption_object_count"] == 2
    assert [block.object_ref for block in block_set.blocks if block.metadata.get("caption_block")] == []


def test_thesis_content_extractor_marks_static_toc_entries_for_skip(tmp_path: Path):
    thesis = create_minimal_docx(
        tmp_path / "thesis_toc.docx",
        include_heading_styles=True,
        include_toc_field=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("正文段落", None),
        ],
    )

    block_set = ThesisContentExtractor().extract(thesis, source_document_id="doc-thesis")

    toc_blocks = [block for block in block_set.blocks if block.block_type == "toc"]
    assert len(toc_blocks) >= 2
    assert any(block.metadata.get("toc_entry") for block in toc_blocks)
    assert block_set.summary["toc_entry_blocks_marked"] >= 1
    assert any(block.block_type == "heading" and block.text_preview == "第1章 绪论" for block in block_set.blocks)


def test_thesis_content_extractor_marks_p2_equations_for_deferred_review(tmp_path: Path):
    thesis = create_minimal_docx(
        tmp_path / "thesis_p2.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("equation", "E=mc^2", None),
            ("p", "公式后的正文段落。", None),
        ],
    )

    block_set = ThesisContentExtractor().extract(thesis, source_document_id="doc-thesis")

    equation_blocks = [block for block in block_set.blocks if block.block_type == "equation"]
    assert equation_blocks
    equation = equation_blocks[0]
    assert equation.requires_review is True
    assert equation.metadata["migration_tier"] == "P2"
    assert equation.metadata["migration_policy"] == "defer_for_deterministic_copy_rules"
    assert equation.metadata["safe_default"] == "skip_without_mutation"
    assert equation.source_position_id and equation.source_position_id.startswith("pos:equation:")
    assert block_set.summary["p2_object_counts"]["equation"] == 1
    assert "<w:" not in equation.text_preview and "</w:" not in equation.text_preview


def test_template_slot_detector_builds_preserving_slots(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        "正文段落",
        include_heading_styles=True,
    )
    out_json = tmp_path / "template_slots.json"

    slot_set = TemplateSlotDetector().detect(template, template_document_id="doc-template", out_json=out_json)

    assert slot_set.schema_version == TEMPLATE_SLOTS_SCHEMA_VERSION
    assert out_json.exists()
    assert slot_set.summary["slot_count"] >= 4
    slot_types = {slot.slot_type for slot in slot_set.slots}
    assert {"abstract", "keywords", "body", "references"}.issubset(slot_types)
    body_slot = next(slot for slot in slot_set.slots if slot.slot_type == "body")
    assert body_slot.required is True
    assert body_slot.preserves_template_structure is True
    assert "heading" in body_slot.accepted_block_types
    assert body_slot.metadata["preserve_template_header_footer"] is True


def test_real_docx_baseline_extracts_blocks_and_slots(tmp_path: Path):
    template = Path("test_thesis/reference_template.docx")
    thesis = Path("test_thesis/source_thesis.docx")
    if not template.exists() or not thesis.exists():
        # Repository tests can run without private/local user samples.
        return

    block_set = ThesisContentExtractor().extract(
        thesis,
        source_document_id="real-thesis",
        out_json=tmp_path / "real_content_blocks.json",
    )
    slot_set = TemplateSlotDetector().detect(
        template,
        template_document_id="real-template",
        out_json=tmp_path / "real_template_slots.json",
    )

    assert (block_set.source_hash or "").upper() == "A55C6FBA8300221376AF3D49ACD72F42BA805639446E7F4B657B7E1B81ECE78D"
    assert (slot_set.template_hash or "").upper() == "7A498858D3383BB37379BC36F80B07E427D2E90B367A1368E11F68D2984DFCD1"
    assert block_set.summary["block_count"] > 100
    assert slot_set.summary["slot_count"] >= 4
    assert any(block.block_type == "heading" for block in block_set.blocks)
    assert any(block.block_type == "paragraph" for block in block_set.blocks)
    assert any(slot.slot_type == "body" and slot.required for slot in slot_set.slots)
    assert all("<w:" not in block.text_preview and "</w:" not in block.text_preview for block in block_set.blocks[:50])
