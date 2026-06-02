import json
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx
from tools.rebuild import OPENXML_INVENTORY_SCHEMA_VERSION, OpenXmlInventory, OpenXmlInventoryScanner


def _phase110_sample(path: Path) -> Path:
    return create_minimal_docx(
        path,
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "这是正文段落。", None),
            ("table", "指标\t结果", None),
            ("p", "表 1-1 实验结果", None),
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
            ("equation", "E=mc^2", None),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
        header_text="学校论文页眉",
        footer_text="第 1 页",
    )


def test_openxml_inventory_scans_body_order_styles_sections_and_objects(tmp_path: Path):
    docx = _phase110_sample(tmp_path / "phase110.docx")
    out_json = tmp_path / "openxml_inventory.source.json"

    inventory = OpenXmlInventoryScanner().scan(docx, document_id="source", out_json=out_json)
    reloaded = OpenXmlInventory.read_json(out_json)

    assert inventory.schema_version == OPENXML_INVENTORY_SCHEMA_VERSION
    assert reloaded.document_id == "source"
    assert out_json.exists()
    assert inventory.coverage["no_raw_ooxml"] is True
    assert inventory.coverage["text_policy"] == "preview_and_hash_only"
    assert inventory.coverage["body_child_count"] == 11
    assert inventory.coverage["paragraph_count"] == 9
    assert inventory.coverage["table_count"] == 1
    assert inventory.coverage["section_count"] == 1
    assert inventory.coverage["style_count"] >= 3
    assert inventory.coverage["header_footer_part_count"] == 2

    children = inventory.body["children"]
    assert [child["kind"] for child in children[:4]] == ["paragraph", "paragraph", "paragraph", "table"]
    assert children[0]["style_id"] == "Heading1"
    assert children[1]["style_id"] == "Heading2"
    assert children[3]["rows"] == 1
    assert children[3]["max_columns"] == 1
    figure_block = next(child for child in children if child["object_summary"]["drawing_count"] >= 1)
    equation_block = next(child for child in children if child["object_summary"]["math_count"] >= 1)
    assert figure_block["kind"] == "paragraph"
    assert equation_block["kind"] == "paragraph"

    section = inventory.sections[0]
    assert section["source"] == "body_tail"
    assert section["header_references"][0]["target_part"] == "word/header1.xml"
    assert section["footer_references"][0]["target_part"] == "word/footer1.xml"
    assert inventory.headers_footers["kind_counts"] == {"footer": 1, "header": 1}
    assert any(part["text_preview"] == "学校论文页眉" for part in inventory.headers_footers["parts"])

    serialized = json.dumps(inventory.to_dict(), ensure_ascii=False)
    assert "<w:" not in serialized
    assert "</w:" not in serialized


def test_openxml_inventory_cli_generates_json(tmp_path: Path):
    from tools.cli import main

    docx = _phase110_sample(tmp_path / "phase110_cli.docx")
    out_json = tmp_path / "openxml_inventory.template.json"

    exit_code = main(["phase110-inventory", "--input", str(docx), "--out", str(out_json), "--document-id", "template"])

    assert exit_code == 0
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["schema_version"] == OPENXML_INVENTORY_SCHEMA_VERSION
    assert data["document_id"] == "template"
    assert data["coverage"]["paragraph_count"] == 9
    assert data["coverage"]["header_footer_part_count"] == 2


def test_real_docx_phase110_inventory_smoke(tmp_path: Path):
    template = Path("test_thesis/reference_template.docx")
    thesis = Path("test_thesis/source_thesis.docx")
    if not template.exists() or not thesis.exists():
        return

    source_inventory = OpenXmlInventoryScanner().scan(
        thesis,
        document_id="real-source",
        out_json=tmp_path / "openxml_inventory.source.json",
    )
    template_inventory = OpenXmlInventoryScanner().scan(
        template,
        document_id="real-template",
        out_json=tmp_path / "openxml_inventory.template.json",
    )

    assert source_inventory.coverage["body_child_count"] > 100
    assert source_inventory.coverage["paragraph_count"] > 100
    assert template_inventory.coverage["body_child_count"] > 10
    assert template_inventory.coverage["style_count"] > 10
    assert source_inventory.coverage["section_count"] >= 1
    assert template_inventory.coverage["section_count"] >= 1
    assert all("<w:" not in child.get("text_preview", "") for child in source_inventory.body["children"][:50])
