import hashlib
import zipfile
import shutil
from pathlib import Path
from xml.etree import ElementTree as ET

from tests.fixtures.docx_factory import create_minimal_docx
from tools.core.global_format_scan import GlobalFormatScanner
from tools.core.template_profile import NS, W_NS, _attr, _read_xml
from tools.rebuild import MigrationPlanner, TemplateFirstRebuilder, TemplateSlotDetector, ThesisContentExtractor


def _docx_text(docx: Path) -> str:
    with zipfile.ZipFile(docx) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    return "".join(node.text or "" for node in root.findall(".//w:t", NS))


def _docx_styles(docx: Path) -> list[str | None]:
    with zipfile.ZipFile(docx) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    styles = []
    for p in root.findall(".//w:body/w:p", NS):
        text = "".join(node.text or "" for node in p.findall(".//w:t", NS)).strip()
        if text:
            styles.append(_attr(p.find("w:pPr/w:pStyle", NS), "val"))
    return styles


def _body_child_descriptions(docx: Path) -> list[tuple[str, str]]:
    with zipfile.ZipFile(docx) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body = root.find("w:body", NS)
    assert body is not None
    descriptions: list[tuple[str, str]] = []
    for child in list(body):
        if child.tag.endswith("}sectPr"):
            continue
        text = "".join(node.text or "" for node in child.findall(".//w:t", NS)).strip()
        tag = child.tag.rsplit("}", 1)[-1]
        descriptions.append((tag, text))
    return descriptions


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inject_minimal_image_relationship(docx: Path) -> None:
    work = docx.with_suffix(".work.docx")
    with zipfile.ZipFile(docx, "r") as src, zipfile.ZipFile(work, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "word/document.xml":
                text = data.decode("utf-8")
                text = text.replace(
                    "<w:drawing/>",
                    '<w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"><a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData><pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:blipFill><a:blip r:embed="rIdImage1"/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>',
                )
                data = text.encode("utf-8")
            elif info.filename == "word/_rels/document.xml.rels":
                text = data.decode("utf-8")
                text = text.replace(
                    "</Relationships>",
                    '<Relationship Id="rIdImage1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/></Relationships>',
                )
                data = text.encode("utf-8")
            elif info.filename == "[Content_Types].xml":
                text = data.decode("utf-8")
                if 'Extension="png"' not in text:
                    text = text.replace(
                        "<Default Extension=\"xml\" ContentType=\"application/xml\"/>",
                        '<Default Extension="xml" ContentType="application/xml"/>\n  <Default Extension="png" ContentType="image/png"/>',
                    )
                data = text.encode("utf-8")
            dst.writestr(info, data)
        dst.writestr("word/media/image1.png", b"\x89PNG\r\n\x1a\n")
    shutil.move(str(work), str(docx))


def _inject_drawing_keep_controls(docx: Path) -> None:
    work = docx.with_suffix(".keep-work.docx")
    with zipfile.ZipFile(docx, "r") as src, zipfile.ZipFile(work, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "word/document.xml":
                text = data.decode("utf-8")
                text = text.replace(
                    "<w:p><w:r><w:drawing>",
                    "<w:p><w:pPr><w:keepNext/><w:keepLines/></w:pPr><w:r><w:drawing>",
                    1,
                )
                data = text.encode("utf-8")
            dst.writestr(info, data)
    shutil.move(str(work), str(docx))


def _inject_large_standalone_drawing(docx: Path) -> None:
    work = docx.with_suffix(".large-drawing-work.docx")
    large_drawing = (
        '<w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        '<wp:extent cx="5327650" cy="4787900"/>'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData><pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:spPr><a:xfrm><a:ext cx="5328000" cy="4788000"/></a:xfrm></pic:spPr>'
        "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>"
    )
    with zipfile.ZipFile(docx, "r") as src, zipfile.ZipFile(work, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "word/document.xml":
                data = data.decode("utf-8").replace("<w:drawing/>", large_drawing, 1).encode("utf-8")
            dst.writestr(info, data)
    shutil.move(str(work), str(docx))


def _inject_source_only_table_styles(docx: Path) -> None:
    work = docx.with_suffix(".style-work.docx")
    with zipfile.ZipFile(docx, "r") as src, zipfile.ZipFile(work, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "word/styles.xml":
                text = data.decode("utf-8")
                text = text.replace(
                    "</w:styles>",
                    """
  <w:style w:type="paragraph" w:styleId="SourcePara">
    <w:name w:val="Source Paragraph"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr><w:jc w:val="center"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="26"/></w:rPr>
  </w:style>
  <w:style w:type="table" w:styleId="SourceTable">
    <w:name w:val="Source Table"/>
    <w:tblPr><w:tblBorders><w:top w:val="single"/></w:tblBorders></w:tblPr>
  </w:style>
</w:styles>""",
                )
                data = text.encode("utf-8")
            elif info.filename == "word/document.xml":
                text = data.decode("utf-8")
                text = text.replace(
                    "<w:tbl>",
                    '<w:tbl><w:tblPr><w:tblStyle w:val="SourceTable"/></w:tblPr>',
                    1,
                )
                text = text.replace(
                    "<w:p><w:r><w:t>单元格</w:t></w:r></w:p>",
                    '<w:p><w:pPr><w:pStyle w:val="SourcePara"/></w:pPr><w:r><w:t>单元格</w:t></w:r></w:p>',
                    1,
                )
                data = text.encode("utf-8")
            dst.writestr(info, data)
    shutil.move(str(work), str(docx))


def _inject_front_cover_table_with_duplicate_colons(docx: Path) -> None:
    work = docx.with_suffix(".cover-work.docx")
    cover_table = """    <w:tbl>
      <w:tr><w:tc><w:p><w:r><w:t>毕业论文（设计）</w:t></w:r></w:p></w:tc></w:tr>
      <w:tr><w:tc><w:p><w:r><w:t>学          院：</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>：</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>示例学院</w:t></w:r></w:p></w:tc></w:tr>
    </w:tbl>"""
    with zipfile.ZipFile(docx, "r") as src, zipfile.ZipFile(work, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "word/document.xml":
                text = data.decode("utf-8")
                text = text.replace(
                    '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪论</w:t></w:r></w:p>',
                    cover_table
                    + '\n    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪论</w:t></w:r></w:p>',
                    1,
                )
                data = text.encode("utf-8")
            dst.writestr(info, data)
    shutil.move(str(work), str(docx))


def _inject_first_section_header_footer_geometry(docx: Path, *, header: str, footer: str) -> None:
    work = docx.with_suffix(".section-geometry-work.docx")
    with zipfile.ZipFile(docx, "r") as src, zipfile.ZipFile(work, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "word/document.xml":
                root = ET.fromstring(data)
                body = root.find("w:body", NS)
                assert body is not None
                final_section = body.find("w:sectPr", NS)
                assert final_section is not None
                first_section_paragraph = ET.Element(f"{{{W_NS}}}p")
                p_pr = ET.SubElement(first_section_paragraph, f"{{{W_NS}}}pPr")
                section = ET.fromstring(ET.tostring(final_section, encoding="utf-8"))
                pg_mar = section.find("w:pgMar", NS)
                assert pg_mar is not None
                pg_mar.set(f"{{{W_NS}}}header", header)
                pg_mar.set(f"{{{W_NS}}}footer", footer)
                p_pr.append(section)
                body.insert(0, first_section_paragraph)
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            dst.writestr(info, data)
    shutil.move(str(work), str(docx))


def test_template_first_rebuilder_creates_docx_from_template_and_plan(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("这是正文段落。", None),
            ("参考文献", None),
            ("[1] 张三. 示例文献.", None),
        ],
    )
    before_template_hash = _sha256(template)
    before_thesis_hash = _sha256(thesis)
    blocks = ThesisContentExtractor().extract(thesis, source_document_id="doc-thesis")
    slots = TemplateSlotDetector().detect(template, template_document_id="doc-template")
    plan = MigrationPlanner().plan(task_id="task-rebuild", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
        result_json=tmp_path / "rebuild_result.json",
    )

    assert output.exists()
    assert zipfile.is_zipfile(output)
    assert _sha256(template) == before_template_hash
    assert _sha256(thesis) == before_thesis_hash
    assert result.deliverable is True
    assert result.status == "PASS"
    assert result.summary["applied_count"] == len(plan.actions)
    text = _docx_text(output)
    assert "第1章 绪论" in text
    assert "这是正文段落。" in text
    assert "模板示例内容" not in text
    assert _docx_styles(output)[0] is not None
    with zipfile.ZipFile(output) as zf:
        names = set(zf.namelist())
    assert "word/styles.xml" in names
    assert "word/document.xml" in names


def test_template_first_rebuilder_preserves_full_text_runs_for_p0_paragraphs(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    long_text = "这是一段超过预览长度的正文。" * 12
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Heading1"), (long_text, None)],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-full-text", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    text = _docx_text(output)
    assert long_text in text
    assert "…" not in text


def test_template_first_rebuilder_merges_referenced_source_styles_for_copied_p1_objects(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("table", "单元格", None),
            ("p", "表 1-1 实验结果", None),
        ],
    )
    _inject_source_only_table_styles(thesis)
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-style-merge", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert set(result.summary["style_merge"]["merged_style_ids"]) >= {"SourcePara", "SourceTable"}
    scan = GlobalFormatScanner().scan(output).to_dict()
    assert scan["used_styles"]["missing_style_references"] == []
    with zipfile.ZipFile(output) as zf:
        styles_xml = _read_xml(zf, "word/styles.xml").decode("utf-8")
    assert 'w:styleId="SourcePara"' in styles_xml
    assert 'w:styleId="SourceTable"' in styles_xml


def test_template_first_rebuilder_migrates_p1_table_and_caption_blocks(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("table", "单元格", None),
            ("p", "表 1-1 实验结果", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-objects", content_blocks=blocks, template_slots=slots)

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=tmp_path / "formatted.docx",
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.status == "PASS"
    assert result.deliverable is True
    assert result.summary["object_blocks_migrated"] >= 2
    assert not any("后续对象级重建" in step.message for step in result.steps if step.status == "skipped")
    output = tmp_path / "formatted.docx"
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
        assert root.find(".//w:tbl", NS) is not None
    text = _docx_text(output)
    assert "单元格" in text
    assert "表 1-1 实验结果" in text


def test_template_first_rebuilder_keeps_objects_in_source_body_order(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis_order.docx",
        include_heading_styles=True,
        body_items=[
            ("table", "封面表格", None),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文一", None),
            ("table", "正文表格", None),
            ("p", "表 1-1 实验结果", None),
            ("p", "正文二", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-source-order", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    descriptions = _body_child_descriptions(output)
    assert descriptions[:4] == [
        ("tbl", "封面表格"),
        ("p", "第1章 绪论"),
        ("p", "正文一"),
        ("tbl", "正文表格"),
    ]
    assert ("p", "表 1-1 实验结果") in descriptions
    assert descriptions.index(("tbl", "正文表格")) < descriptions.index(("p", "表 1-1 实验结果")) < descriptions.index(("p", "正文二"))


def test_template_first_rebuilder_rebuilds_toc_field_instead_of_copying_stale_page_numbers(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis_toc.docx",
        include_heading_styles=True,
        include_toc_field=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("正文段落", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-toc-skip", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.status == "PASS"
    assert result.deliverable is True
    assert result.summary["toc_field_rebuilt"] is True
    assert result.summary["toc_static_entries_covered"] >= 1
    assert result.summary["layout_normalization"]["toc_outline_levels_marked"] >= 1
    assert result.summary["layout_normalization"]["toc_bookmark_inserted"] is True
    assert not any(step.status == "skipped" and step.metadata.get("block_type") == "toc" for step in result.steps)
    assert any(
        step.status == "applied" and step.metadata.get("toc_strategy") == "word_field_rebuild"
        for step in result.steps
    )
    descriptions = _body_child_descriptions(output)
    assert ("p", "正文段落") in descriptions
    assert ("p", "第1章 绪论1") not in descriptions
    with zipfile.ZipFile(output) as zf:
        document_xml = _read_xml(zf, "word/document.xml").decode("utf-8")
        settings_xml = _read_xml(zf, "word/settings.xml").decode("utf-8")
    assert 'TOC \\o "1-3" \\h \\z \\u' in document_xml
    assert "<w:pageBreakBefore" in document_xml
    assert 'w:dirty="true"' in document_xml
    assert 'w:bookmarkStart w:id="901" w:name="RebuildTocScope"' in document_xml
    assert 'w:bookmarkEnd w:id="901"' in document_xml
    assert 'w:outlineLvl w:val="0"' in document_xml
    assert "<w:updateFields" in settings_xml
    assert 'w:val="true"' in settings_xml


def test_template_first_rebuilder_marks_only_body_headings_for_toc_scope(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis_toc_scope.docx",
        include_heading_styles=True,
        include_toc_field=True,
        paragraphs=[
            ("毕业论文（设计）", None),
            ("学 院：示例学院", None),
            ("摘  要", None),
            ("摘要正文", None),
            ("1 绪论", "Heading1"),
            ("1.1 研究背景", "Heading2"),
            ("正文段落", None),
            ("参考文献", "Heading1"),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-toc-scope", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.status == "PASS"
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body = root.find("w:body", NS)
    assert body is not None
    marked = {}
    for paragraph in body.findall("w:p", NS):
        text = "".join(node.text or "" for node in paragraph.findall(".//w:t", NS)).strip()
        outline = _attr(paragraph.find("w:pPr/w:outlineLvl", NS), "val")
        if text:
            marked[text] = outline
    assert marked.get("毕业论文（设计）") == "9"
    assert marked.get("学 院：示例学院") == "9"
    assert marked.get("1 绪论") == "0"
    assert marked.get("1.1 研究背景") == "1"
    assert marked.get("参考文献") == "0"
    assert len(root.findall(".//w:bookmarkStart", NS)) == 1
    assert len(root.findall(".//w:bookmarkEnd", NS)) == 1


def test_template_first_rebuilder_migrates_p1_figure_caption_and_media(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
        ],
    )
    _inject_minimal_image_relationship(thesis)
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-figure", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.status == "PASS"
    assert result.deliverable is True
    assert result.summary["object_blocks_migrated"] >= 2
    with zipfile.ZipFile(output) as zf:
        names = set(zf.namelist())
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
        rels = _read_xml(zf, "word/_rels/document.xml.rels").decode("utf-8")
    assert root.find(".//w:drawing", NS) is not None
    assert "word/media/image1.png" in names
    assert "rIdImage1" in rels
    assert "图 1-1 系统结构" in _docx_text(output)


def test_template_first_rebuilder_relaxes_drawing_paragraph_keep_controls(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
        ],
    )
    _inject_minimal_image_relationship(thesis)
    _inject_drawing_keep_controls(thesis)
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-relax-drawing", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["drawing_paragraphs_relaxed"] == 1
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    drawing_paragraph = next(p for p in root.findall(".//w:body/w:p", NS) if p.find(".//w:drawing", NS) is not None)
    assert drawing_paragraph.find("w:pPr/w:keepNext", NS) is None
    assert drawing_paragraph.find("w:pPr/w:keepLines", NS) is None
    assert "图 1-1 系统结构" in _docx_text(output)


def test_template_first_rebuilder_suppresses_first_page_footer_for_cover_table(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        "模板示例内容",
        include_heading_styles=True,
        footer_text="第 1 页",
    )
    thesis = create_minimal_docx(
        tmp_path / "thesis-cover.docx",
        include_heading_styles=True,
        body_items=[
            ("table", "毕业论文（设计）\n基于示例技术的论文格式处理系统设计与实现", None),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "正文段落", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-cover-title-page", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["front_cover_detected"] is True
    assert result.summary["layout_normalization"]["title_page_footer_suppressed"] is True
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    sect_pr = root.find("w:body/w:sectPr", NS)
    assert sect_pr is not None
    assert sect_pr.find("w:titlePg", NS) is not None
    child_names = [child.tag.rsplit("}", 1)[-1] for child in list(sect_pr)]
    assert child_names.index("footerReference") < child_names.index("pgSz")
    assert any(child.tag == f"{{{W_NS}}}footerReference" for child in sect_pr)


def test_template_first_rebuilder_fits_long_cover_title_without_forced_break(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    title = "基于示例技术的论文格式处理系统设计与实现"
    thesis = create_minimal_docx(
        tmp_path / "thesis-cover-title.docx",
        include_heading_styles=True,
        body_items=[
            ("table", "毕业论文（设计）", None),
            ("table", title, None),
            ("p", "第1章 绪论", "Heading1"),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-cover-title-break", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["cover_title_font_adjustments"] == 1
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    title_paragraph = next(p for p in root.findall(".//w:body/w:tbl//w:p", NS) if title in "".join(t.text or "" for t in p.findall(".//w:t", NS)))
    assert title_paragraph.find(".//w:br", NS) is None
    sizes = [node.get(f"{{{W_NS}}}val") for node in title_paragraph.findall(".//w:sz", NS)]
    assert sizes
    assert all(value == "40" for value in sizes)
    assert "基于示例技术的论文" in _docx_text(output)
    assert "格式处理系统设计与实现" in _docx_text(output)


def test_template_first_rebuilder_restores_front_matter_page_breaks_after_cover(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-frontmatter.docx",
        include_heading_styles=True,
        body_items=[
            ("table", "毕业论文（设计）", None),
            ("p", "原创性声明", None),
            ("p", "声明正文", None),
            ("p", "摘  要", None),
            ("p", "摘要正文", None),
            ("p", "Abstract", None),
            ("p", "Abstract body", None),
            ("p", "1 绪论", None),
            ("p", "正文", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-frontmatter-breaks", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["front_matter_page_breaks_inserted"] >= 4
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body_children = list(root.find("w:body", NS))
    texts = ["".join(t.text or "" for t in child.findall(".//w:t", NS)).strip() for child in body_children]
    for heading in ["原创性声明", "摘  要", "Abstract", "1 绪论"]:
        index = texts.index(heading)
        assert body_children[index - 1].find('.//w:br[@w:type="page"]', NS) is not None


def test_template_first_rebuilder_removes_duplicate_cover_colon_cells(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-cover-colons.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Heading1"), ("正文段落", None)],
    )
    _inject_front_cover_table_with_duplicate_colons(thesis)
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-cover-colons", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["cover_duplicate_colons_removed"] == 1
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    cover_text = "".join(t.text or "" for t in root.findall(".//w:body/w:tbl[1]//w:t", NS))
    assert "学院：：人工智能" not in cover_text
    assert "学          院：示例学院" in cover_text


def test_template_first_rebuilder_inserts_front_matter_section_before_body(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        "模板示例内容",
        include_heading_styles=True,
        footer_text="第 1 页",
    )
    thesis = create_minimal_docx(
        tmp_path / "thesis-frontmatter-section.docx",
        include_heading_styles=True,
        body_items=[
            ("table", "毕业论文（设计）", None),
            ("p", "原创性声明", None),
            ("p", "声明正文", None),
            ("p", "摘  要", None),
            ("p", "摘要正文", None),
            ("p", "Abstract", None),
            ("p", "Abstract body", None),
            ("p", "1 绪论", "Heading1"),
            ("p", "正文段落", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-frontmatter-section", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["cover_section_inserted"] is True
    assert result.summary["layout_normalization"]["front_matter_section_inserted"] is True
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body_children = list(root.find("w:body", NS))
    texts = ["".join(t.text or "" for t in child.findall(".//w:t", NS)).strip() for child in body_children]
    body_index = texts.index("1 绪论")
    cover_section = body_children[1].find("w:pPr/w:sectPr", NS)
    assert cover_section is not None
    assert cover_section.find("w:footerReference", NS) is None
    assert _attr(cover_section.find("w:type", NS), "val") == "continuous"
    assert _attr(cover_section.find("w:pgMar", NS), "header") == "720"
    assert _attr(cover_section.find("w:pgMar", NS), "footer") == "720"
    front_section = body_children[body_index - 1].find("w:pPr/w:sectPr", NS)
    assert front_section is not None
    assert front_section.find("w:footerReference", NS) is not None
    assert front_section.find("w:headerReference", NS) is None
    assert _attr(front_section.find("w:pgMar", NS), "header") == "720"
    assert _attr(front_section.find("w:pgMar", NS), "footer") == "720"
    assert _attr(front_section.find("w:pgNumType", NS), "fmt") == "upperRoman"
    assert _attr(front_section.find("w:pgNumType", NS), "start") == "1"
    final_section = root.find("w:body/w:sectPr", NS)
    assert final_section is not None
    assert final_section.find("w:footerReference", NS) is not None
    assert _attr(final_section.find("w:pgNumType", NS), "start") == "1"
    assert final_section.find("w:titlePg", NS) is None


def test_template_first_rebuilder_uses_three_section_page_number_policy_for_two_cover_tables(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        "模板示例内容",
        include_heading_styles=True,
        footer_text="第 1 页",
    )
    thesis = create_minimal_docx(
        tmp_path / "thesis-two-covers.docx",
        include_heading_styles=True,
        body_items=[
            ("table", "毕业论文（设计）\n学          院：：示例学院", None),
            ("table", "Graduation Thesis\nSchool：：School of Artificial Intelligence", None),
            ("p", "原创性声明", None),
            ("p", "声明正文", None),
            ("p", "摘  要", None),
            ("p", "摘要正文", None),
            ("p", "Abstract", None),
            ("p", "Abstract body", None),
            ("p", "1 绪论", "Heading1"),
            ("p", "正文段落", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-three-section-policy", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["cover_section_inserted"] is True
    assert result.summary["layout_normalization"]["front_matter_section_inserted"] is True
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body_children = list(root.find("w:body", NS))
    section_indexes = [
        index
        for index, child in enumerate(body_children)
        if child.tag.endswith("}sectPr") or child.find("w:pPr/w:sectPr", NS) is not None
    ]
    assert len(section_indexes) == 3
    cover_section = body_children[2].find("w:pPr/w:sectPr", NS)
    assert cover_section is not None
    assert cover_section.find("w:footerReference", NS) is None
    assert _attr(cover_section.find("w:pgMar", NS), "header") == "720"
    assert _attr(cover_section.find("w:pgMar", NS), "footer") == "720"
    body_texts = ["".join(t.text or "" for t in child.findall(".//w:t", NS)).strip() for child in body_children]
    body_index = body_texts.index("1 绪论")
    front_section = body_children[body_index - 1].find("w:pPr/w:sectPr", NS)
    assert front_section is not None
    assert front_section.find("w:footerReference", NS) is not None
    assert _attr(front_section.find("w:pgMar", NS), "header") == "720"
    assert _attr(front_section.find("w:pgMar", NS), "footer") == "720"
    assert _attr(front_section.find("w:pgNumType", NS), "fmt") == "upperRoman"
    final_section = body_children[-1]
    assert final_section.find("w:footerReference", NS) is not None
    assert _attr(final_section.find("w:pgNumType", NS), "start") == "1"


def test_template_first_rebuilder_uses_first_template_section_geometry_for_inserted_sections(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        "模板示例内容",
        include_heading_styles=True,
        footer_text="第 1 页",
    )
    thesis = create_minimal_docx(
        tmp_path / "thesis-realistic-section-geometry.docx",
        include_heading_styles=True,
        body_items=[
            ("table", "毕业论文（设计）", None),
            ("p", "原创性声明", None),
            ("p", "声明正文", None),
            ("p", "摘  要", None),
            ("p", "摘要正文", None),
            ("p", "1 绪论", "Heading1"),
            ("p", "正文段落", None),
        ],
    )
    _inject_first_section_header_footer_geometry(template, header="851", footer="992")
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-section-geometry", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body_children = list(root.find("w:body", NS))
    cover_section = body_children[1].find("w:pPr/w:sectPr", NS)
    body_texts = ["".join(t.text or "" for t in child.findall(".//w:t", NS)).strip() for child in body_children]
    front_section = body_children[body_texts.index("1 绪论") - 1].find("w:pPr/w:sectPr", NS)
    assert cover_section is not None
    assert front_section is not None
    assert _attr(cover_section.find("w:pgMar", NS), "header") == "851"
    assert _attr(cover_section.find("w:pgMar", NS), "footer") == "992"
    assert _attr(front_section.find("w:pgMar", NS), "header") == "851"
    assert _attr(front_section.find("w:pgMar", NS), "footer") == "992"


def test_template_first_rebuilder_keeps_table_captions_with_following_table(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-table-caption.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "表3.1 角色需求概览", None),
            ("table", "角色\t核心目标", None),
            ("p", "图3.1 系统用例图", None),
            ("p", "正文段落", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-caption-keep", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["table_caption_keep_next_applied"] == 1
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    caption = next(
        p
        for p in root.findall(".//w:body/w:p", NS)
        if "表3.1 角色需求概览" in "".join(t.text or "" for t in p.findall(".//w:t", NS))
    )
    figure_caption = next(
        p
        for p in root.findall(".//w:body/w:p", NS)
        if "图3.1 系统用例图" in "".join(t.text or "" for t in p.findall(".//w:t", NS))
    )
    assert caption.find("w:pPr/w:keepNext", NS) is not None
    assert figure_caption.find("w:pPr/w:keepNext", NS) is None


def test_template_first_rebuilder_repeats_table_headers_and_prevents_row_splitting(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-table-header.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "表4.2 学分互认系统数据库主要数据表", None),
            ("table", "字段名\t类型", None),
            ("p", "正文段落", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-table-header", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["table_header_rows_repeated"] == 1
    assert result.summary["layout_normalization"]["table_rows_cant_split_applied"] == 1
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    table = root.find(".//w:body/w:tbl", NS)
    assert table is not None
    row = table.find("w:tr", NS)
    assert row is not None
    assert row.find("w:trPr/w:tblHeader", NS) is not None
    assert row.find("w:trPr/w:cantSplit", NS) is not None


def test_template_first_rebuilder_left_aligns_reference_entries(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-references.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("正文段落", None),
            ("参考文献", None),
            ("[1] 袁亚兴.基于互联网的职业教育学分银行支撑平台设计研究[J].中国电化教育,2021(04):84-90.", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-reference-left", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["reference_paragraphs_left_aligned"] == 1
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    reference = next(
        p
        for p in root.findall(".//w:body/w:p", NS)
        if "[1] 袁亚兴" in "".join(t.text or "" for t in p.findall(".//w:t", NS))
    )
    assert _attr(reference.find("w:pPr/w:jc", NS), "val") == "left"


def test_template_first_rebuilder_compacts_large_standalone_drawings(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-large-drawing.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "核心约束片段如下。", None),
            ("figure", "", None),
            ("p", "后续正文", None),
        ],
    )
    _inject_large_standalone_drawing(thesis)
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-compact-drawing", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    assert result.summary["layout_normalization"]["standalone_drawings_compacted"] == 1
    with zipfile.ZipFile(output) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    wp_extent = root.find(".//wp:extent", {**NS, "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"})
    a_extent = root.find(".//a:ext", {**NS, "a": "http://schemas.openxmlformats.org/drawingml/2006/main"})
    assert wp_extent is not None
    assert a_extent is not None
    assert int(wp_extent.attrib["cy"]) < 4787900
    assert int(a_extent.attrib["cy"]) < 4788000


def test_template_first_rebuilder_preserves_template_relationships_when_copying_media(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        "模板示例内容",
        include_heading_styles=True,
        header_text="模板页眉",
        footer_text="模板页脚",
    )
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        body_items=[
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
        ],
    )
    _inject_minimal_image_relationship(thesis)
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-preserve-rels", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    with zipfile.ZipFile(output) as zf:
        names = set(zf.namelist())
        rels = _read_xml(zf, "word/_rels/document.xml.rels").decode("utf-8")
        content_types = _read_xml(zf, "[Content_Types].xml").decode("utf-8")
    assert "word/header1.xml" in names
    assert "word/footer1.xml" in names
    assert "rIdHeader1" in rels
    assert "rIdFooter1" in rels
    assert "rIdImage1" in rels
    assert "/word/header1.xml" in content_types
    assert "/word/footer1.xml" in content_types
    assert 'Extension="png"' in content_types


def test_template_first_rebuilder_copies_only_referenced_media_parts(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        body_items=[
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
        ],
    )
    _inject_minimal_image_relationship(thesis)
    with zipfile.ZipFile(thesis, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/media/unused.png", b"\x89PNG\r\n\x1a\nunused")
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-referenced-media", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    assert result.deliverable is True
    with zipfile.ZipFile(output) as zf:
        names = set(zf.namelist())
        rels = _read_xml(zf, "word/_rels/document.xml.rels").decode("utf-8")
    assert "word/media/image1.png" in names
    assert "word/media/unused.png" not in names
    assert "unused.png" not in rels


def test_template_first_rebuilder_keeps_ignorable_namespaces_declared(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Heading1"), ("这是正文段落。", None)],
    )
    work = template.with_suffix(".work.docx")
    with zipfile.ZipFile(template, "r") as src, zipfile.ZipFile(work, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "word/document.xml":
                text = data.decode("utf-8")
                text = text.replace(
                    "<w:document ",
                    '<w:document xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
                    'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" '
                    'mc:Ignorable="w14 w15 wp14" ',
                    1,
                )
                data = text.encode("utf-8")
            dst.writestr(info, data)
    shutil.move(str(work), str(template))
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-ignorable-ns", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    with zipfile.ZipFile(output) as zf:
        document_xml = _read_xml(zf, "word/document.xml").decode("utf-8")
    assert 'Ignorable="w14 w15 wp14"' in document_xml
    assert 'xmlns:w15=' in document_xml
    assert 'xmlns:wp14=' in document_xml
    assert "ns1:Ignorable" not in document_xml


def test_template_first_rebuilder_writes_content_types_with_opc_default_namespace(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        body_items=[
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
        ],
    )
    _inject_minimal_image_relationship(thesis)
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-content-types-ns", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    with zipfile.ZipFile(output) as zf:
        content_types = _read_xml(zf, "[Content_Types].xml").decode("utf-8")
    assert '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"' in content_types
    assert "<ns0:Types" not in content_types
    assert "<ct:Types" not in content_types


def test_template_first_rebuilder_defers_p2_equation_without_silent_copy(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", "模板示例内容", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-p2.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("equation", "E=mc^2", None),
            ("p", "公式后的正文段落。", None),
        ],
    )
    blocks = ThesisContentExtractor().extract(thesis)
    slots = TemplateSlotDetector().detect(template)
    plan = MigrationPlanner().plan(task_id="task-p2-rebuild", content_blocks=blocks, template_slots=slots)
    output = tmp_path / "formatted.docx"

    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
    )

    equation_steps = [step for step in result.steps if step.metadata.get("block_type") == "equation"]
    assert equation_steps
    assert all(step.status == "skipped" for step in equation_steps)
    assert all(step.metadata.get("migration_tier") == "P2" for step in equation_steps)
    assert result.status == "WARNING"
    assert result.deliverable is True
    assert result.summary["object_blocks_deferred"] >= 1
    with zipfile.ZipFile(output) as zf:
        document_xml = _read_xml(zf, "word/document.xml").decode("utf-8")
    assert "<m:oMath" not in document_xml
    assert "公式后的正文段落" in _docx_text(output)


def test_real_docx_template_first_rebuild_smoke(tmp_path: Path):
    template = Path("test_thesis/reference_template.docx")
    thesis = Path("test_thesis/source_thesis.docx")
    if not template.exists() or not thesis.exists():
        return
    before_template_hash = _sha256(template)
    before_thesis_hash = _sha256(thesis)
    blocks_path = tmp_path / "content_blocks.json"
    slots_path = tmp_path / "template_slots.json"
    plan_path = tmp_path / "migration_plan.json"
    result_path = tmp_path / "rebuild_result.json"
    output = tmp_path / "formatted.docx"

    blocks = ThesisContentExtractor().extract(thesis, source_document_id="real-thesis", out_json=blocks_path)
    slots = TemplateSlotDetector().detect(template, template_document_id="real-template", out_json=slots_path)
    plan = MigrationPlanner().plan(
        task_id="real-rebuild",
        content_blocks=blocks,
        template_slots=slots,
        content_blocks_path=blocks_path,
        template_slots_path=slots_path,
        out_json=plan_path,
    )
    result = TemplateFirstRebuilder().rebuild(
        template_docx=template,
        output_docx=output,
        content_blocks=blocks,
        template_slots=slots,
        migration_plan=plan,
        result_json=result_path,
    )

    assert output.exists()
    assert zipfile.is_zipfile(output)
    assert _sha256(template) == before_template_hash
    assert _sha256(thesis) == before_thesis_hash
    assert result.deliverable is True
    assert result.summary["applied_count"] > 100
    assert result.summary["skipped_count"] >= 0
    assert result_path.exists()
    text = _docx_text(output)
    assert len(text) > 1000
    assert "<w:" not in text and "</w:" not in text
    with zipfile.ZipFile(output) as zf:
        bad = zf.testzip()
        names = set(zf.namelist())
    assert bad is None
    assert "word/styles.xml" in names
