import base64
import json
import sys
import zipfile
from pathlib import Path

from lxml import etree

from tests.fixtures.docx_factory import create_minimal_docx
from tools.phase111 import (
    PHASE111_DOCX_RAW_TEXT_SCHEMA_VERSION,
    PHASE111_EXTRACTION_RESULT_SCHEMA_VERSION,
    PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
    Phase111ExtractionResult,
    Phase111Extractor,
)


TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
NS = {"w": W_NS, "m": M_NS}


def test_phase111_extractor_writes_raw_docx_text_tables_and_equations(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "中文摘要正文。", "Normal"),
            ("page_break", "", None),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("table", "指标", None),
            ("equation", "E=mc^2", None),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
    )

    result = Phase111Extractor().extract_docx(source, tmp_path / "extracted", document_id="source")
    raw = json.loads(Path(result.artifacts["docx_raw_text"]).read_text(encoding="utf-8"))

    assert result.schema_version == PHASE111_EXTRACTION_RESULT_SCHEMA_VERSION
    assert result.status == "PASS"
    assert raw["schema_version"] == PHASE111_DOCX_RAW_TEXT_SCHEMA_VERSION
    assert raw["summary"]["paragraph_count"] >= 7
    assert raw["summary"]["table_count"] == 1
    assert raw["summary"]["equation_count"] == 1
    assert any(item["role_hint"] == "cn_abstract_title" for item in raw["paragraphs"])
    assert any(item["role_hint"] == "chapter_heading_candidate" for item in raw["paragraphs"])
    assert any(item["role_hint"] == "reference_entry_candidate" for item in raw["paragraphs"])
    assert any(item["has_page_break"] for item in raw["paragraphs"])
    assert raw["tables"][0]["rows"][0][0] == "指标"
    assert raw["equations"][0]["text"] == "E=mc^2"
    assert Path(raw["equations"][0]["path"]).is_file()
    equation_item = next(item for item in raw["paragraphs"] if item.get("contains_math"))
    assert equation_item["equation_ids"] == ["eq_001"]
    assert equation_item["equation_refs"][0]["filename"] == "eq_001.xml"
    assert (tmp_path / "extracted" / "extraction_result.json").is_file()


def test_phase111_extractor_records_table_cell_equation_refs(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("table", "指标", None),
        ],
    )
    _inject_table_cell_equation(source, "factor = 0.5")

    result = Phase111Extractor().extract_docx(source, tmp_path / "extracted", document_id="source")
    raw = json.loads(Path(result.artifacts["docx_raw_text"]).read_text(encoding="utf-8"))

    assert raw["summary"]["equation_count"] == 1
    assert raw["tables"][0]["rows"][1][1] == "factor = 0.5"
    assert raw["tables"][0]["cell_equations"][1][1][0]["id"] == "eq_001"


def test_phase111_extractor_does_not_treat_heading_11_as_heading_1():
    extractor = Phase111Extractor()

    assert extractor._role_hint("本人签名：                                     日期：", "标题 11") == "body_or_front_text"
    assert extractor._role_hint("1 绪论1", "toc 1") == "body_or_front_text"
    assert extractor._role_hint("1 绪论", "标题 11") == "chapter_heading_candidate"
    assert extractor._role_hint("第1章 绪论", "标题 1") == "chapter_heading_candidate"
    assert extractor._role_hint("图3.1显示，WMT14语料进入模型训练之前。", "Normal") == "body_or_front_text"
    assert extractor._role_hint("图5.5翻译结果写入与返回核心图", "Normal") == "body_or_front_text"


def test_phase111_extractor_records_numbering_fields_and_superscript_citations(tmp_path: Path):
    docx_path = create_minimal_docx(
        tmp_path / "reference_source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "1 绪论", "Heading1"),
            ("p", "正文引用[1]。", "Normal"),
            ("p", "参考文献", None),
            ("p", "Vaswani A. Attention Is All You Need[J].", "Normal"),
        ],
    )
    _inject_reference_numbering_and_ref_field(docx_path)

    result = Phase111Extractor().extract_docx(docx_path, tmp_path / "extracted", document_id="source")
    raw = json.loads(Path(result.artifacts["docx_raw_text"]).read_text(encoding="utf-8"))
    citation = next(item for item in raw["paragraphs"] if "正文引用" in item["text"])
    reference = next(item for item in raw["paragraphs"] if item["text"].startswith("Vaswani"))

    assert citation["field_instructions"] == ["REF _Ref12345 \\r \\h"]
    assert citation["has_reference_field"] is True
    assert citation["has_superscript"] is True
    assert citation["citation_markers"] == [{"text": "[1]", "number": 1, "is_superscript": True, "start": 4, "end": 7}]
    assert reference["numbering"] == {"num_id": "7", "ilvl": "0"}


def test_phase111_extractor_extracts_docx_package_images(tmp_path: Path):
    png_path = tmp_path / "pixel.png"
    png_path.write_bytes(TINY_PNG)
    docx_path = tmp_path / "image_source.docx"
    create_minimal_docx(
        docx_path,
        body_items=[
            ("p", "摘要", None),
            ("figure", "", None),
            ("p", "图 1-1 示例图片", None),
        ],
    )
    _inject_docx_image_part(docx_path, "word/media/image1.png", TINY_PNG)

    result = Phase111Extractor().extract_docx(docx_path, tmp_path / "extracted", document_id="source")
    raw = json.loads(Path(result.artifacts["docx_raw_text"]).read_text(encoding="utf-8"))

    assert result.summary["image_count"] == 1
    assert len(result.artifacts["images"]) == 1
    assert raw["images"][0]["id"] == "img_001"
    assert Path(raw["images"][0]["path"]).is_file()
    assert raw["images"][0]["sha256"]


def test_phase111_extractor_binds_drawing_paragraph_to_relationship_image(tmp_path: Path):
    docx_path = tmp_path / "image_bound_source.docx"
    create_minimal_docx(
        docx_path,
        include_heading_styles=True,
        body_items=[
            ("p", "封面标题", None),
            ("figure", "", None),
            ("p", "1 绪论", "Heading1"),
            ("figure", "", None),
            ("p", "图3.1 WMT14语料预处理流程图", None),
        ],
    )
    _inject_docx_image_parts_and_relationships(
        docx_path,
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

    result = Phase111Extractor().extract_docx(docx_path, tmp_path / "extracted", document_id="source")
    raw = json.loads(Path(result.artifacts["docx_raw_text"]).read_text(encoding="utf-8"))
    drawing_items = [item for item in raw["items"] if item.get("contains_drawing")]

    assert [image["original_part"] for image in raw["images"]] == ["word/media/image1.jpeg", "word/media/image10.png"]
    assert drawing_items[0]["drawing_image_ids"] == ["img_001"]
    assert drawing_items[0]["drawing_image_refs"][0]["relationship_id"] == "rIdCoverImage"
    assert drawing_items[1]["drawing_image_ids"] == ["img_002"]
    assert drawing_items[1]["drawing_image_refs"][0]["relationship_id"] == "rIdBodyFigure"
    assert drawing_items[1]["drawing_image_refs"][0]["original_part"] == "word/media/image10.png"


def test_phase111_extractor_binds_compact_caption_after_image(tmp_path: Path):
    docx_path = tmp_path / "compact_caption_source.docx"
    create_minimal_docx(
        docx_path,
        include_heading_styles=True,
        body_items=[
            ("p", "5 系统设计与实现", "Heading1"),
            ("p", "对应实现如图5.5所示。", "Normal"),
            ("figure", "", None),
            ("p", "图5.5翻译结果写入与返回核心图", None),
        ],
    )
    _inject_docx_image_parts_and_relationships(
        docx_path,
        images={"word/media/image11.png": TINY_PNG},
        drawing_rel_ids=["rIdBodyFigure"],
        relationships={"rIdBodyFigure": "media/image11.png"},
    )

    result = Phase111Extractor().extract_docx(docx_path, tmp_path / "extracted", document_id="source")
    raw = json.loads(Path(result.artifacts["docx_raw_text"]).read_text(encoding="utf-8"))

    assert raw["summary"]["figure_candidate_count"] == 1
    assert raw["paragraphs"][-1]["role_hint"] == "figure_caption"
    assert raw["figure_candidates"][0]["caption"] == "图5.5翻译结果写入与返回核心图"
    assert raw["figure_candidates"][0]["caption_position"] == "after"


def test_phase111_extractor_writes_pdf_skip_contract_when_disabled(tmp_path: Path):
    source = create_minimal_docx(tmp_path / "source.docx", text="只有正文")

    result = Phase111Extractor().extract_docx(source, tmp_path / "extracted", document_id="source", convert_pdf=False)
    pdf_json = Path(result.artifacts["pdf"]["page_text_json"])
    pdf_payload = json.loads(pdf_json.read_text(encoding="utf-8"))

    assert result.status == "PASS"
    assert result.summary["pdf_converted"] is False
    assert pdf_payload["schema_version"] == PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION
    assert pdf_payload["skipped"] is True
    assert pdf_payload["summary"]["page_count"] == 0




def test_phase111_extractor_uses_poppler_fallback_when_pymupdf_missing(tmp_path: Path, monkeypatch):
    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n% fake for subprocess-mocked poppler\n")
    monkeypatch.setitem(sys.modules, "fitz", None)
    monkeypatch.setattr("tools.phase111.extractor.shutil.which", lambda name: f"C:/poppler/{name}.exe")

    def fake_run(command, **kwargs):
        exe = Path(command[0]).stem.lower()

        class Completed:
            returncode = 0
            stdout = ""
            stderr = ""

        if exe == "pdftotext":
            Path(command[-1]).write_text("第一页文本\f第二页文本\f", encoding="utf-8")
        elif exe == "pdfinfo":
            Completed.stdout = "Title: sample\nPages: 2\n"
        elif exe == "pdftoppm":
            prefix = Path(command[-1])
            (prefix.parent / f"{prefix.name}-1.png").write_bytes(TINY_PNG)
            (prefix.parent / f"{prefix.name}-2.png").write_bytes(TINY_PNG)
        return Completed()

    monkeypatch.setattr("tools.phase111.extractor.subprocess.run", fake_run)

    payload = Phase111Extractor()._extract_pdf_page_text(pdf_path, tmp_path / "pages", render_pages=True)

    assert payload["ok"] is True
    assert payload["provider"] == "poppler"
    assert payload["summary"]["page_count"] == 2
    assert payload["pages"][0]["text"] == "第一页文本"
    assert payload["pages"][1]["text"] == "第二页文本"
    assert Path(payload["pages"][0]["image"]).is_file()
    assert Path(payload["pages"][1]["image"]).is_file()

def test_phase111_extraction_result_round_trips(tmp_path: Path):
    result = Phase111ExtractionResult(
        status="WARN",
        document_id="template",
        source_docx="template.docx",
        output_dir="out",
        artifacts={"docx_raw_text": "out/template_docx_raw_text.json"},
        summary={"paragraph_count": 3},
        warnings=["pdf skipped"],
    )
    path = result.write_json(tmp_path / "extraction_result.json")

    reloaded = Phase111ExtractionResult.read_json(path)

    assert reloaded.schema_version == PHASE111_EXTRACTION_RESULT_SCHEMA_VERSION
    assert reloaded.status == "WARN"
    assert reloaded.document_id == "template"
    assert reloaded.summary["paragraph_count"] == 3
    assert reloaded.warnings == ["pdf skipped"]


def _inject_docx_image_part(docx_path: Path, part_name: str, data: bytes) -> None:
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(docx_path, "r") as zf:
        for name in zf.namelist():
            entries[name] = zf.read(name)
    entries[part_name] = data
    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, payload in entries.items():
            zf.writestr(name, payload)


def _inject_table_cell_equation(docx_path: Path, text: str) -> None:
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(docx_path, "r") as zf:
        for name in zf.namelist():
            entries[name] = zf.read(name)
    root = etree.fromstring(entries["word/document.xml"])
    table = root.find(".//w:tbl", namespaces=NS)
    assert table is not None
    table.clear()
    table.append(etree.fromstring(f"""<w:tr xmlns:w="{W_NS}"><w:tc><w:p><w:r><w:t>项目</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>配置</w:t></w:r></w:p></w:tc></w:tr>"""))
    table.append(
        etree.fromstring(
            f"""<w:tr xmlns:w="{W_NS}" xmlns:m="{M_NS}">
  <w:tc><w:p><w:r><w:t>调度因子</w:t></w:r></w:p></w:tc>
  <w:tc><w:p><w:r><m:oMath><m:r><m:t>{text}</m:t></m:r></m:oMath></w:r></w:p></w:tc>
</w:tr>"""
        )
    )
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, payload in entries.items():
            zf.writestr(name, payload)


def _inject_reference_numbering_and_ref_field(docx_path: Path) -> None:
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(docx_path, "r") as zf:
        for name in zf.namelist():
            entries[name] = zf.read(name)
    root = etree.fromstring(entries["word/document.xml"])
    for paragraph in root.xpath(".//w:body/w:p", namespaces=NS):
        text = "".join(paragraph.xpath(".//w:t/text()", namespaces=NS))
        if text == "正文引用[1]。":
            for child in list(paragraph):
                paragraph.remove(child)
            paragraph.append(
                etree.fromstring(
                    f"""<w:r xmlns:w="{W_NS}"><w:t>正文引用</w:t></w:r>"""
                )
            )
            paragraph.append(
                etree.fromstring(
                    f"""<w:r xmlns:w="{W_NS}"><w:fldChar w:fldCharType="begin"/></w:r>"""
                )
            )
            paragraph.append(
                etree.fromstring(
                    f"""<w:r xmlns:w="{W_NS}"><w:instrText xml:space="preserve"> REF _Ref12345 \\r \\h </w:instrText></w:r>"""
                )
            )
            paragraph.append(
                etree.fromstring(
                    f"""<w:r xmlns:w="{W_NS}"><w:fldChar w:fldCharType="separate"/></w:r>"""
                )
            )
            paragraph.append(
                etree.fromstring(
                    f"""<w:r xmlns:w="{W_NS}"><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:t>[1]</w:t></w:r>"""
                )
            )
            paragraph.append(
                etree.fromstring(
                    f"""<w:r xmlns:w="{W_NS}"><w:fldChar w:fldCharType="end"/></w:r>"""
                )
            )
            paragraph.append(
                etree.fromstring(
                    f"""<w:r xmlns:w="{W_NS}"><w:t>。</w:t></w:r>"""
                )
            )
        elif text.startswith("Vaswani"):
            p_pr = paragraph.find("./w:pPr", namespaces=NS)
            if p_pr is None:
                p_pr = etree.Element(f"{{{W_NS}}}pPr")
                paragraph.insert(0, p_pr)
            num_pr = etree.Element(f"{{{W_NS}}}numPr")
            ilvl = etree.SubElement(num_pr, f"{{{W_NS}}}ilvl")
            ilvl.set(f"{{{W_NS}}}val", "0")
            num_id = etree.SubElement(num_pr, f"{{{W_NS}}}numId")
            num_id.set(f"{{{W_NS}}}val", "7")
            insert_at = 1 if p_pr.find("./w:pStyle", namespaces=NS) is not None else 0
            p_pr.insert(insert_at, num_pr)
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, payload in entries.items():
            zf.writestr(name, payload)


def _inject_docx_image_parts_and_relationships(
    docx_path: Path,
    *,
    images: dict[str, bytes],
    drawing_rel_ids: list[str],
    relationships: dict[str, str],
) -> None:
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(docx_path, "r") as zf:
        for name in zf.namelist():
            entries[name] = zf.read(name)
    for part_name, data in images.items():
        entries[part_name] = data

    document_xml = entries["word/document.xml"].decode("utf-8")
    for rel_id in drawing_rel_ids:
        drawing_xml = (
            '<w:drawing>'
            '<wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData>'
            '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:blipFill>'
            f'<a:blip r:embed="{rel_id}"/>'
            '</pic:blipFill>'
            '</pic:pic>'
            '</a:graphicData>'
            '</a:graphic>'
            '</wp:inline>'
            '</w:drawing>'
        )
        document_xml = document_xml.replace("<w:drawing/>", drawing_xml, 1)
    entries["word/document.xml"] = document_xml.encode("utf-8")

    rels_xml = entries["word/_rels/document.xml.rels"].decode("utf-8")
    rel_entries = "\n".join(
        f'  <Relationship Id="{rel_id}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="{target}"/>'
        for rel_id, target in relationships.items()
    )
    rels_xml = rels_xml.replace("</Relationships>", f"{rel_entries}\n</Relationships>")
    entries["word/_rels/document.xml.rels"] = rels_xml.encode("utf-8")

    content_types_xml = entries["[Content_Types].xml"].decode("utf-8")
    for extension, content_type in {"jpeg": "image/jpeg", "png": "image/png"}.items():
        if f'Extension="{extension}"' not in content_types_xml:
            content_types_xml = content_types_xml.replace(
                "</Types>",
                f'  <Default Extension="{extension}" ContentType="{content_type}"/>\n</Types>',
            )
    entries["[Content_Types].xml"] = content_types_xml.encode("utf-8")

    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, payload in entries.items():
            zf.writestr(name, payload)
