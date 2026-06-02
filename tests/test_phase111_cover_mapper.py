import json
import re
import zipfile
from pathlib import Path

from lxml import etree

from tests.fixtures.docx_factory import create_minimal_docx
from tools.phase111 import (
    PHASE111_COVER_MAPPING_SCHEMA_VERSION,
    Phase111CoverMapper,
    Phase111CoverMapping,
    Phase111CoverMappingGenerator,
    Phase111CoverMappingGeneratorOptions,
)
from tools.phase111.pipeline import _cover_english_title_text, _cover_source_fields, _cover_title_text

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


def test_phase111_cover_mapper_replaces_paragraph_text_and_preserves_docx(tmp_path: Path):
    reference = create_minimal_docx(
        tmp_path / "reference_front.docx",
        body_items=[("p", "基于示例框架的模板演示系统设计与实现", None), ("p", "摘  要", None)],
    )
    mapping = Phase111CoverMapping(
        strategy="use_reference_cover",
        confidence=0.9,
        source_fields={
            "title_cn": {
                "value": "基于示例技术的论文格式处理系统设计与实现",
                "confidence": 0.99,
            }
        },
        reference_slots=[
            {
                "slot_id": "title_cn",
                "slot_type": "title",
                "slot_location": "paragraph",
                "label": "中文题目",
                "current_text": "基于示例框架的模板演示系统设计与实现",
                "replacement_source_field": "title_cn",
                "replace_mode": "paragraph_text",
                "required": True,
            }
        ],
        safety_checks={
            "forbidden_text_after_replace": ["模板演示", "ExampleFramework"],
            "required_text_after_replace": ["基于示例技术的论文格式处理系统设计与实现"],
        },
    )
    mapping_path = mapping.write_json(tmp_path / "cover_mapping.json")

    result = Phase111CoverMapper().apply(
        reference_front_docx=reference,
        mapping_json=mapping_path,
        output_docx=tmp_path / "mapped.docx",
        out_json=tmp_path / "cover_mapping_result.json",
    )

    assert result["status"] == "PASS"
    assert result["summary"]["schema_version"] == PHASE111_COVER_MAPPING_SCHEMA_VERSION
    with zipfile.ZipFile(result["output_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    text = "".join(root.xpath(".//w:t/text()", namespaces=NS))
    assert "基于示例技术的论文格式处理系统设计与实现" in text
    assert "模板演示" not in text
    assert (tmp_path / "cover_mapping_result.json").is_file()


def test_phase111_cover_mapper_fails_required_unsupported_slot(tmp_path: Path):
    reference = create_minimal_docx(tmp_path / "reference_front.docx", body_items=[("p", "模板封面", None)])
    mapping_path = tmp_path / "cover_mapping.json"
    mapping_path.write_text(
        json.dumps(
            {
                "schema_version": "phase111_cover_mapping.v1",
                "strategy": "use_reference_cover",
                "source_fields": {"title_cn": {"value": "源题名"}},
                "reference_slots": [
                    {
                        "slot_id": "title_cn",
                        "replace_mode": "unsupported",
                        "required": True,
                        "replacement_source_field": "title_cn",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = Phase111CoverMapper().apply(
        reference_front_docx=reference,
        mapping_json=mapping_path,
        output_docx=tmp_path / "mapped.docx",
    )

    assert result["status"] == "FAIL"
    assert any(item.get("reason") == "unsupported" for item in result["skipped"])


def test_phase111_cover_mapper_replaces_table_value_cell_by_label(tmp_path: Path):
    reference = _create_cover_table_docx(tmp_path / "reference_front.docx")
    mapping_path = tmp_path / "cover_mapping.json"
    mapping_path.write_text(
        json.dumps(
            {
                "schema_version": "phase111_cover_mapping.v1",
                "strategy": "use_reference_cover",
                "source_fields": {"college": {"value": "示例学院"}},
                "reference_slots": [
                    {
                        "slot_id": "college",
                        "label": "学    院",
                        "replacement_source_field": "college",
                        "replace_mode": "table_cell_text",
                        "required": True,
                    }
                ],
                "safety_checks": {
                    "forbidden_text_after_replace": ["计算机学院"],
                    "required_text_after_replace": ["示例学院"],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = Phase111CoverMapper().apply(
        reference_front_docx=reference,
        mapping_json=mapping_path,
        output_docx=tmp_path / "mapped.docx",
    )

    assert result["status"] == "PASS"
    with zipfile.ZipFile(result["output_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    text = "".join(root.xpath(".//w:t/text()", namespaces=NS))
    assert "示例学院" in text
    assert "计算机学院" not in text


def test_phase111_cover_title_extractor_prefers_title_over_school_and_metadata():
    raw = {
        "items": [
            {"text": "模板学校", "role_hint": "body_or_front_text"},
            {"text": "本科毕业设计（论文）", "role_hint": "body_or_front_text"},
            {"text": "基于示例框架的模板演示系统设计与实现—", "role_hint": "body_or_front_text"},
            {"text": "Design and Implementation of a Template Demo System Based on Example Framework", "role_hint": "body_or_front_text"},
            {"text": "学 院 计算机学院 专 业 软件工程 班 级 学 号 学生姓名 指导教师", "role_hint": None},
            {"text": "摘 要", "role_hint": "cn_abstract_title"},
        ]
    }

    assert _cover_title_text(raw) == "基于示例框架的模板演示系统设计与实现—"
    assert _cover_english_title_text(raw) == "Design and Implementation of a Template Demo System Based on Example Framework"


def test_phase111_cover_title_extractor_handles_source_combined_cover_text():
    raw = {
        "items": [
            {
                "text": "毕业论文（设计） 基于示例技术的论文格式处理系统设计与实现 学 院： ： 示例学院 专 业 班 级： ： 2022级示例专业1班 学 号： ： 2022000000 学 生 姓 名： ： 示例学生 指 导 教 师： ： 示例导师甲，示例导师乙 二〇二六年四月",
                "role_hint": None,
            },
            {"text": "摘 要", "role_hint": "cn_abstract_title"},
        ]
    }

    assert _cover_title_text(raw) == "基于示例技术的论文格式处理系统设计与实现"


def test_phase111_cover_source_fields_extracts_structured_cover_table():
    raw = {
        "items": [
            {
                "type": "table",
                "rows": [
                    [""],
                    ["毕业论文（设计）"],
                    ["基于示例技术的论文格式处理系统设计与实现"],
                    ["", "学          院：", "：", "示例学院", ""],
                    ["", "专  业  班  级：", "：", "2022级示例专业1班", ""],
                    ["", "学          号：", "：", "2022000000", ""],
                    ["", "学  生  姓  名：", "：", "示例学生", ""],
                    ["", "指  导  教  师：", "：", "示例导师甲，示例导师乙", ""],
                    ["二〇二六年四月"],
                ],
            },
            {
                "type": "table",
                "rows": [
                    ["Graduation Thesis  (Project)"],
                    ["Blockchain-Based Credit Mutual Recognition System"],
                    ["", "School：", "：", "School of Artificial Intelligence and Big Data", ""],
                ],
            },
            {"text": "摘 要", "role_hint": "cn_abstract_title"},
        ]
    }

    fields = _cover_source_fields(raw)

    assert fields["title_cn"]["value"] == "基于示例技术的论文格式处理系统设计与实现"
    assert fields["title_en"]["value"] == "Blockchain-Based Credit Mutual Recognition System"
    assert fields["college"]["value"] == "示例学院"
    assert fields["major_class"]["value"] == "2022级示例专业1班"
    assert fields["student_id"]["value"] == "2022000000"
    assert fields["student_name"]["value"] == "示例学生"
    assert fields["advisor"]["value"] == "示例导师甲，示例导师乙"
    assert fields["date"]["value"] == "二〇二六年四月"

class _Extract:
    def __init__(self, raw_path: Path, page_json: Path | None = None):
        self.artifacts = {"docx_raw_text": str(raw_path), "pdf": {}}
        if page_json is not None:
            payload = json.loads(page_json.read_text(encoding="utf-8"))
            self.artifacts["pdf"] = {"page_text": payload}


def test_phase111_cover_mapping_generator_uses_gemini_mapping(tmp_path: Path):
    source_raw = tmp_path / "source_raw.json"
    template_raw = tmp_path / "template_raw.json"
    source_raw.write_text(json.dumps({"items": [{"text": "源题名", "body_index": 0}, {"text": "摘 要", "role_hint": "cn_abstract_title"}]}, ensure_ascii=False), encoding="utf-8")
    template_raw.write_text(json.dumps({"items": [{"text": "模板题名", "body_index": 0}, {"text": "摘 要", "role_hint": "cn_abstract_title"}]}, ensure_ascii=False), encoding="utf-8")
    deterministic = {
        "schema_version": "phase111_cover_mapping.v1",
        "strategy": "use_reference_cover",
        "source_fields": {"title_cn": {"value": "源题名"}},
        "reference_slots": [
            {
                "slot_id": "title_cn",
                "current_text": "模板题名",
                "replacement_source_field": "title_cn",
                "replace_mode": "paragraph_text",
                "required": True,
            }
        ],
        "safety_checks": {"forbidden_text_after_replace": ["模板题名"], "required_text_after_replace": ["源题名"]},
    }

    class FakeClient:
        def generate_json(self, **kwargs):
            return {
                "status": "PASS",
                "parsed": {
                    "schema_version": "phase111_cover_mapping.v1",
                    "strategy": "use_reference_cover",
                    "confidence": 0.9,
                    "source_fields": {"title_cn": {"value": "源题名", "confidence": 0.9}},
                    "reference_slots": deterministic["reference_slots"],
                    "safety_checks": {"forbidden_text_after_replace": ["模板题名"], "required_text_after_replace": ["源题名"]},
                },
            }

    result = Phase111CoverMappingGenerator().generate(
        source_extract=_Extract(source_raw),
        template_extract=_Extract(template_raw),
        deterministic_mapping=deterministic,
        output_json=tmp_path / "cover_mapping.json",
        prompt_json=tmp_path / "prompt.json",
        response_json=tmp_path / "response.json",
        options=Phase111CoverMappingGeneratorOptions(mode="gemini"),
        gemini_client=FakeClient(),
    )

    mapping = json.loads((tmp_path / "cover_mapping.json").read_text(encoding="utf-8"))
    assert result["status"] == "PASS"
    assert result["mapping_source"] == "gemini"
    assert mapping["confidence"] == 0.9
    assert "gemini_cover_mapping" in mapping["notes"]


def test_phase111_cover_mapping_generator_falls_back_when_gemini_invalid(tmp_path: Path):
    source_raw = tmp_path / "source_raw.json"
    template_raw = tmp_path / "template_raw.json"
    source_raw.write_text(json.dumps({"items": []}), encoding="utf-8")
    template_raw.write_text(json.dumps({"items": []}), encoding="utf-8")
    deterministic = {
        "schema_version": "phase111_cover_mapping.v1",
        "strategy": "use_reference_cover",
        "source_fields": {"title_cn": {"value": "源题名"}},
        "reference_slots": [],
        "notes": [],
    }

    class FakeClient:
        def generate_json(self, **kwargs):
            return {"status": "INVALID_SCHEMA", "error": "bad schema", "parsed": None}

    result = Phase111CoverMappingGenerator().generate(
        source_extract=_Extract(source_raw),
        template_extract=_Extract(template_raw),
        deterministic_mapping=deterministic,
        output_json=tmp_path / "cover_mapping.json",
        options=Phase111CoverMappingGeneratorOptions(mode="gemini"),
        gemini_client=FakeClient(),
    )

    mapping = json.loads((tmp_path / "cover_mapping.json").read_text(encoding="utf-8"))
    assert result["status"] == "WARN"
    assert result["mapping_source"] == "deterministic_fallback"
    assert result["fallback_used"] is True
    assert any("gemini_cover_mapping_fallback" in note for note in mapping["notes"])



def test_phase111_cover_mapping_generator_rejects_combined_cover_blob_title(tmp_path: Path):
    source_raw = tmp_path / "source_raw.json"
    template_raw = tmp_path / "template_raw.json"
    combined = "毕业论文（设计） 基于示例技术的论文格式处理系统设计与实现 学 院：示例学院 专 业 班 级：2022级示例专业1班 学 号：2022000000 学 生 姓 名：示例学生 指 导 教 师：示例导师甲"
    source_raw.write_text(json.dumps({"items": [{"text": combined, "body_index": 0}, {"text": "摘 要", "role_hint": "cn_abstract_title"}]}, ensure_ascii=False), encoding="utf-8")
    template_raw.write_text(json.dumps({"items": [{"text": "模板题名", "body_index": 0}, {"text": "摘 要", "role_hint": "cn_abstract_title"}]}, ensure_ascii=False), encoding="utf-8")
    deterministic = {
        "schema_version": "phase111_cover_mapping.v1",
        "strategy": "use_reference_cover",
        "source_fields": {"title_cn": {"value": "源题名"}},
        "reference_slots": [],
        "safety_checks": {"forbidden_text_after_replace": ["模板题名"], "required_text_after_replace": []},
        "notes": [],
    }

    class FakeClient:
        def generate_json(self, **kwargs):
            return {
                "status": "PASS",
                "parsed": {
                    "schema_version": "phase111_cover_mapping.v1",
                    "strategy": "use_reference_cover",
                    "source_fields": {"title_cn": {"value": combined, "confidence": 0.9}},
                    "reference_slots": [
                        {"slot_id": "title_cn", "current_text": "模板题名", "replacement_source_field": "title_cn", "replace_mode": "paragraph_text", "required": True}
                    ],
                    "safety_checks": {"forbidden_text_after_replace": ["模板题名"], "required_text_after_replace": [combined]},
                },
            }

    result = Phase111CoverMappingGenerator().generate(
        source_extract=_Extract(source_raw),
        template_extract=_Extract(template_raw),
        deterministic_mapping=deterministic,
        output_json=tmp_path / "cover_mapping.json",
        options=Phase111CoverMappingGeneratorOptions(mode="gemini"),
        gemini_client=FakeClient(),
    )

    mapping = json.loads((tmp_path / "cover_mapping.json").read_text(encoding="utf-8"))
    assert result["status"] == "WARN"
    assert result["mapping_source"] == "deterministic_fallback"
    assert "title_cn" in mapping["source_fields"]
    assert mapping["source_fields"]["title_cn"]["value"] == "源题名"


def test_phase111_cover_mapping_generator_rejects_invented_ai_field(tmp_path: Path):
    source_raw = tmp_path / "source_raw.json"
    template_raw = tmp_path / "template_raw.json"
    source_raw.write_text(json.dumps({"items": [{"text": "基于示例技术的论文格式处理系统设计与实现", "body_index": 0}, {"text": "摘 要", "role_hint": "cn_abstract_title"}]}, ensure_ascii=False), encoding="utf-8")
    template_raw.write_text(json.dumps({"items": [{"text": "模板英文题名", "body_index": 0}, {"text": "摘 要", "role_hint": "cn_abstract_title"}]}, ensure_ascii=False), encoding="utf-8")
    deterministic = {
        "schema_version": "phase111_cover_mapping.v1",
        "strategy": "use_source_cover",
        "source_fields": {},
        "reference_slots": [],
        "notes": [],
    }

    class FakeClient:
        def generate_json(self, **kwargs):
            return {
                "status": "PASS",
                "parsed": {
                    "schema_version": "phase111_cover_mapping.v1",
                    "strategy": "use_reference_cover",
                    "source_fields": {"title_en": {"value": "Design and Implementation of a Blockchain-Based System", "confidence": 0.9}},
                    "reference_slots": [
                        {"slot_id": "title_en", "current_text": "模板英文题名", "replacement_source_field": "title_en", "replace_mode": "paragraph_text", "required": True}
                    ],
                    "safety_checks": {"forbidden_text_after_replace": ["模板英文题名"], "required_text_after_replace": []},
                },
            }

    result = Phase111CoverMappingGenerator().generate(
        source_extract=_Extract(source_raw),
        template_extract=_Extract(template_raw),
        deterministic_mapping=deterministic,
        output_json=tmp_path / "cover_mapping.json",
        options=Phase111CoverMappingGeneratorOptions(mode="gemini"),
        gemini_client=FakeClient(),
    )

    mapping = json.loads((tmp_path / "cover_mapping.json").read_text(encoding="utf-8"))
    assert result["status"] == "WARN"
    assert result["mapping_source"] == "deterministic_fallback"
    assert mapping["strategy"] == "use_source_cover"


def _create_cover_table_docx(path: Path) -> Path:
    docx = create_minimal_docx(path, body_items=[("table", "placeholder", None)])
    with zipfile.ZipFile(docx, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    document_xml = entries["word/document.xml"].decode("utf-8")
    table_xml = """<w:tbl>
      <w:tr>
        <w:tc><w:p><w:r><w:t>学    院</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>计算机学院</w:t></w:r></w:p></w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:p><w:r><w:t>专    业</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>软件工程</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>"""
    document_xml = re.sub(r"<w:tbl>[\s\S]*?</w:tbl>", table_xml, document_xml, count=1)
    entries["word/document.xml"] = document_xml.encode("utf-8")
    with zipfile.ZipFile(docx, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return docx
