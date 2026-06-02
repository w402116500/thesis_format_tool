import base64
import json
import zipfile
from pathlib import Path

from lxml import etree

from tests.fixtures.docx_factory import create_minimal_docx
from tools.phase111 import (
    PHASE111_RENDER_RESULT_SCHEMA_VERSION,
    Phase111AiPackageGenerator,
    Phase111Extractor,
    Phase111Renderer,
    Phase111TemplateAnalyzer,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
NS = {"w": W_NS, "r": R_NS, "rel": REL_NS, "a": A_NS, "m": M_NS}
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)


def _qn(local: str) -> str:
    return f"{{{W_NS}}}{local}"


def _paragraph_text(paragraph: etree._Element) -> str:
    return "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip()


def _paragraph_by_text(root: etree._Element, text: str) -> etree._Element:
    for paragraph in root.xpath(".//w:body/w:p", namespaces=NS):
        if _paragraph_text(paragraph) == text:
            return paragraph
    raise AssertionError(f"paragraph not found: {text}")


def _write_equation_asset(path: Path, text: str = "E=mc^2") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""<?xml version='1.0' encoding='utf-8'?>
<m:oMathPara xmlns:m="{M_NS}" xmlns:w="{W_NS}">
  <m:oMath><m:r><m:t>{text}</m:t></m:r></m:oMath>
</m:oMathPara>
""",
        encoding="utf-8",
    )


def _inject_sdt_toc_styles(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    styles_xml = entries["word/styles.xml"].decode("utf-8")
    styles_xml = styles_xml.replace(
        "</w:styles>",
        f"""  <w:style w:type="paragraph" w:styleId="TOC1">
    <w:name w:val="toc 1"/>
    <w:pPr><w:spacing w:line="360" w:lineRule="auto"/></w:pPr>
    <w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="28"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TOC2">
    <w:name w:val="toc 2"/>
    <w:pPr><w:spacing w:line="360" w:lineRule="auto"/></w:pPr>
    <w:rPr><w:rFonts w:eastAsia="宋体"/><w:b/><w:smallCaps/><w:sz w:val="28"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TOC3">
    <w:name w:val="toc 3"/>
    <w:pPr><w:spacing w:line="360" w:lineRule="auto"/><w:ind w:firstLineChars="200" w:firstLine="200"/></w:pPr>
    <w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="28"/></w:rPr>
  </w:style>
</w:styles>""",
    )
    entries["word/styles.xml"] = styles_xml.encode("utf-8")
    document_xml = entries["word/document.xml"].decode("utf-8")
    sdt_toc = f"""    <w:sdt>
      <w:sdtContent>
        <w:p>
          <w:pPr><w:jc w:val="center"/></w:pPr>
          <w:r><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="28"/></w:rPr><w:t>目录</w:t></w:r>
        </w:p>
        <w:p>
          <w:pPr><w:pStyle w:val="TOC1"/><w:tabs><w:tab w:val="clear" w:pos="9062"/><w:tab w:val="right" w:leader="dot" w:pos="8692"/></w:tabs></w:pPr>
          <w:r><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="21"/></w:rPr><w:t>第1章 绪论</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>1</w:t></w:r>
        </w:p>
        <w:p>
          <w:pPr><w:pStyle w:val="TOC2"/><w:tabs><w:tab w:val="clear" w:pos="9061"/><w:tab w:val="right" w:leader="dot" w:pos="8692"/></w:tabs></w:pPr>
          <w:r><w:t>1.1 研究背景</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>2</w:t></w:r>
        </w:p>
        <w:p>
          <w:pPr><w:pStyle w:val="TOC3"/><w:ind w:firstLine="560"/><w:tabs><w:tab w:val="clear" w:pos="9062"/><w:tab w:val="right" w:leader="dot" w:pos="8692"/></w:tabs></w:pPr>
          <w:r><w:t>1.1.1 方法</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>3</w:t></w:r>
        </w:p>
        <w:p>
          <w:r><w:fldChar w:fldCharType="begin"/></w:r>
          <w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" \\h \\u </w:instrText></w:r>
          <w:r><w:fldChar w:fldCharType="end"/></w:r>
        </w:p>
      </w:sdtContent>
    </w:sdt>"""
    document_xml = document_xml.replace(
        '    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪 论</w:t></w:r></w:p>',
        sdt_toc + '\n    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪 论</w:t></w:r></w:p>',
    )
    entries["word/document.xml"] = document_xml.encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _run_size(paragraph: etree._Element) -> str | None:
    value = paragraph.xpath("./w:r/w:rPr/w:sz/@w:val", namespaces=NS)
    return str(value[0]) if value else None


def _style_id(paragraph: etree._Element) -> str | None:
    value = paragraph.xpath("./w:pPr/w:pStyle/@w:val", namespaces=NS)
    return str(value[0]) if value else None


def _replace_template_styles_and_formats(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    styles = etree.fromstring(entries["word/styles.xml"])
    for style in styles.xpath(".//w:style", namespaces=NS):
        style_id = style.get(_qn("styleId"))
        if style_id == "Heading1":
            style.set(_qn("styleId"), "1")
            style.find("w:rPr/w:sz", NS).set(_qn("val"), "32")
        elif style_id == "Heading2":
            style.set(_qn("styleId"), "2")
            style.find("w:rPr/w:sz", NS).set(_qn("val"), "32")
    styles.append(
        etree.fromstring(
            f"""<w:style xmlns:w="{W_NS}" w:type="paragraph" w:styleId="3">
  <w:name w:val="heading 3"/>
  <w:basedOn w:val="Normal"/>
  <w:next w:val="Normal"/>
  <w:pPr><w:outlineLvl w:val="2"/></w:pPr>
  <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="黑体"/><w:b/><w:sz w:val="28"/></w:rPr>
</w:style>"""
        )
    )
    entries["word/styles.xml"] = etree.tostring(styles, encoding="utf-8", xml_declaration=True)
    root = etree.fromstring(entries["word/document.xml"])
    for p in root.xpath(".//w:body/w:p", namespaces=NS):
        text = _paragraph_text(p)
        p_style = p.find("./w:pPr/w:pStyle", NS)
        if p_style is not None and p_style.get(_qn("val")) == "Heading1":
            p_style.set(_qn("val"), "1")
        if p_style is not None and p_style.get(_qn("val")) == "Heading2":
            p_style.set(_qn("val"), "2")
        if text == "1.1.1研究方法":
            p_pr = p.find("./w:pPr", NS)
            if p_pr is None:
                p_pr = etree.Element(_qn("pPr"))
                p.insert(0, p_pr)
            style_node = p_pr.find("./w:pStyle", NS)
            if style_node is None:
                style_node = etree.Element(_qn("pStyle"))
                p_pr.insert(0, style_node)
            style_node.set(_qn("val"), "3")
        if text.startswith("模板摘要正文") or text.startswith("关键词"):
            r = p.find("./w:r", NS)
            if r is None:
                continue
            r_pr = r.find("./w:rPr", NS)
            if r_pr is None:
                r_pr = etree.Element(_qn("rPr"))
                r.insert(0, r_pr)
            fonts = r_pr.find("./w:rFonts", NS) or etree.SubElement(r_pr, _qn("rFonts"))
            fonts.set(_qn("ascii"), "Times New Roman")
            fonts.set(_qn("eastAsia"), "宋体")
            sz = r_pr.find("./w:sz", NS) or etree.SubElement(r_pr, _qn("sz"))
            sz.set(_qn("val"), "28")
            sz_cs = r_pr.find("./w:szCs", NS) or etree.SubElement(r_pr, _qn("szCs"))
            sz_cs.set(_qn("val"), "28")
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _add_reference_entry_style(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    styles = etree.fromstring(entries["word/styles.xml"])
    styles.append(
        etree.fromstring(
            f"""<w:style xmlns:w="{W_NS}" w:type="paragraph" w:styleId="ab">
  <w:name w:val="Reference Entry"/>
  <w:basedOn w:val="Normal"/>
  <w:next w:val="Normal"/>
  <w:pPr><w:spacing w:before="0" w:after="0" w:line="360" w:lineRule="auto"/></w:pPr>
  <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr>
</w:style>"""
        )
    )
    entries["word/styles.xml"] = etree.tostring(styles, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _add_template_table_styles(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    styles = etree.fromstring(entries["word/styles.xml"])
    styles.append(
        etree.fromstring(
            f"""<w:style xmlns:w="{W_NS}" w:type="paragraph" w:styleId="a3">
  <w:name w:val="caption"/>
  <w:basedOn w:val="Normal"/>
  <w:next w:val="Normal"/>
  <w:rPr><w:rFonts w:ascii="宋体" w:eastAsia="宋体"/><w:sz w:val="21"/></w:rPr>
</w:style>"""
        )
    )
    styles.append(
        etree.fromstring(
            f"""<w:style xmlns:w="{W_NS}" w:type="table" w:styleId="ae">
  <w:name w:val="Table Grid"/>
  <w:tblPr><w:tblBorders><w:top w:val="single" w:sz="8" w:space="0" w:color="auto"/><w:left w:val="none" w:sz="0" w:space="0" w:color="auto"/><w:bottom w:val="single" w:sz="8" w:space="0" w:color="auto"/><w:right w:val="none" w:sz="0" w:space="0" w:color="auto"/><w:insideH w:val="none" w:sz="0" w:space="0" w:color="auto"/><w:insideV w:val="none" w:sz="0" w:space="0" w:color="auto"/></w:tblBorders></w:tblPr>
</w:style>"""
        )
    )
    entries["word/styles.xml"] = etree.tostring(styles, encoding="utf-8", xml_declaration=True)
    root = etree.fromstring(entries["word/document.xml"])
    for paragraph in root.xpath(".//w:body/w:p", namespaces=NS):
        text = _paragraph_text(paragraph)
        if not text.startswith("表 1-1"):
            continue
        p_pr = paragraph.find("./w:pPr", NS)
        if p_pr is None:
            p_pr = etree.Element(_qn("pPr"))
            paragraph.insert(0, p_pr)
        style = p_pr.find("./w:pStyle", NS) or etree.Element(_qn("pStyle"))
        style.set(_qn("val"), "a3")
        if style.getparent() is None:
            p_pr.insert(0, style)
        jc = p_pr.find("./w:jc", NS) or etree.Element(_qn("jc"))
        jc.set(_qn("val"), "center")
        if jc.getparent() is None:
            p_pr.append(jc)
        r = paragraph.find("./w:r", NS)
        r_pr = r.find("./w:rPr", NS) if r is not None else None
        if r is not None and r_pr is None:
            r_pr = etree.Element(_qn("rPr"))
            r.insert(0, r_pr)
        if r_pr is not None:
            fonts = r_pr.find("./w:rFonts", NS) or etree.SubElement(r_pr, _qn("rFonts"))
            fonts.set(_qn("ascii"), "宋体")
            fonts.set(_qn("eastAsia"), "宋体")
            sz = r_pr.find("./w:sz", NS) or etree.SubElement(r_pr, _qn("sz"))
            sz.set(_qn("val"), "21")
    table = root.find(".//w:body/w:tbl", NS)
    if table is not None:
        tbl_pr = table.find("./w:tblPr", NS)
        if tbl_pr is None:
            tbl_pr = etree.Element(_qn("tblPr"))
            table.insert(0, tbl_pr)
        tbl_style = etree.Element(_qn("tblStyle"))
        tbl_style.set(_qn("val"), "ae")
        tbl_pr.insert(0, tbl_style)
        tbl_w = etree.Element(_qn("tblW"))
        tbl_w.set(_qn("w"), "0")
        tbl_w.set(_qn("type"), "auto")
        tbl_pr.append(tbl_w)
        jc = etree.Element(_qn("jc"))
        jc.set(_qn("val"), "center")
        tbl_pr.append(jc)
        borders = etree.Element(_qn("tblBorders"))
        for name, attrs in {
            "top": {"val": "single", "sz": "8", "space": "0", "color": "auto"},
            "left": {"val": "none", "sz": "0", "space": "0", "color": "auto"},
            "bottom": {"val": "single", "sz": "8", "space": "0", "color": "auto"},
            "right": {"val": "none", "sz": "0", "space": "0", "color": "auto"},
            "insideH": {"val": "none", "sz": "0", "space": "0", "color": "auto"},
            "insideV": {"val": "none", "sz": "0", "space": "0", "color": "auto"},
        }.items():
            edge = etree.SubElement(borders, _qn(name))
            for key, value in attrs.items():
                edge.set(_qn(key), value)
        tbl_pr.append(borders)
        grid = etree.Element(_qn("tblGrid"))
        for width in ("2400", "3600"):
            col = etree.SubElement(grid, _qn("gridCol"))
            col.set(_qn("w"), width)
        insert_at = 1 if table.find("./w:tblPr", NS) is not None else 0
        table.insert(insert_at, grid)
        for cell_index, cell in enumerate(table.xpath(".//w:tc", namespaces=NS)):
            tc_pr = cell.find("./w:tcPr", NS)
            if tc_pr is None:
                tc_pr = etree.Element(_qn("tcPr"))
                cell.insert(0, tc_pr)
            tc_w = etree.Element(_qn("tcW"))
            tc_w.set(_qn("w"), "2400" if cell_index == 0 else "3600")
            tc_w.set(_qn("type"), "dxa")
            tc_pr.append(tc_w)
            margin = etree.Element(_qn("tcMar"))
            for edge_name in ("top", "left", "bottom", "right"):
                edge = etree.SubElement(margin, _qn(edge_name))
                edge.set(_qn("w"), "0")
                edge.set(_qn("type"), "dxa")
            tc_pr.append(margin)
            for paragraph in cell.xpath(".//w:p", namespaces=NS):
                p_pr = paragraph.find("./w:pPr", NS)
                if p_pr is None:
                    p_pr = etree.Element(_qn("pPr"))
                    paragraph.insert(0, p_pr)
                p_jc = etree.SubElement(p_pr, _qn("jc"))
                p_jc.set(_qn("val"), "center")
                for run in paragraph.xpath("./w:r", namespaces=NS):
                    r_pr = run.find("./w:rPr", NS)
                    if r_pr is None:
                        r_pr = etree.Element(_qn("rPr"))
                        run.insert(0, r_pr)
                    fonts = r_pr.find("./w:rFonts", NS) or etree.SubElement(r_pr, _qn("rFonts"))
                    fonts.set(_qn("ascii"), "宋体")
                    fonts.set(_qn("eastAsia"), "宋体")
                    sz = r_pr.find("./w:sz", NS) or etree.SubElement(r_pr, _qn("sz"))
                    sz.set(_qn("val"), "21")
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _make_table_cells_inherit_default_run(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries["word/document.xml"])
    for run in root.xpath(".//w:tbl//w:r", namespaces=NS):
        r_pr = run.find("./w:rPr", namespaces=NS)
        if r_pr is None:
            r_pr = etree.Element(_qn("rPr"))
            run.insert(0, r_pr)
        for child in list(r_pr):
            if etree.QName(child).localname in {"rFonts", "sz", "szCs"}:
                r_pr.remove(child)
        fonts = etree.SubElement(r_pr, _qn("rFonts"))
        fonts.set(_qn("hint"), "eastAsia")
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def test_phase111_renderer_generates_docx_with_front_toc_updatefields_and_page_breaks(tmp_path: Path):
    source = create_minimal_docx(
        tmp_path / "source.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "摘  要", None),
            ("p", "中文摘要原文。", "Normal"),
            ("p", "Abstract", None),
            ("p", "English abstract original.", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "第一章正文。", "Normal"),
            ("p", "第2章 系统设计", "Heading1"),
            ("p", "第二章正文。", "Normal"),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
    )
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面保留", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪 论", "Heading1"),
        ],
        header_text="正文页眉",
        footer_text="第 1 页",
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_dir=tmp_path / "normalized_md",
    )

    result = Phase111Renderer().render(
        package_dir=tmp_path / "normalized_md",
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    assert result["schema_version"] == PHASE111_RENDER_RESULT_SCHEMA_VERSION
    assert result["status"] == "PASS"
    assert Path(result["formatted_docx"]).is_file()
    assert (tmp_path / "render_round_1" / "render_result.json").is_file()

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        names = set(zf.namelist())
        document_xml = zf.read("word/document.xml")
        settings_xml = zf.read("word/settings.xml")
        rels_xml = zf.read("word/_rels/document.xml.rels")
        header_footer_text = {
            name: "".join(etree.fromstring(zf.read(name)).xpath(".//w:t/text()", namespaces=NS))
            for name in names
            if name.startswith("word/headerPhase111") or name.startswith("word/footerPhase111")
        }
    root = etree.fromstring(document_xml)
    rels_root = etree.fromstring(rels_xml)
    text = "".join(root.xpath(".//w:t/text()", namespaces=NS))

    assert "模板封面保留" in text
    assert "摘  要" in text
    assert "中文摘要原文。" in text
    assert "Abstract" in text
    assert "第1章 绪 论" in text
    assert "第2章 系统设计" in text
    assert "参考文献" in text
    assert "目录将在打开文档或导出 PDF 时自动更新" not in text
    assert root.xpath(".//w:instrText[contains(., 'TOC')]", namespaces=NS)
    explicit_page_breaks = root.xpath('.//w:br[@w:type="page"]', namespaces=NS)
    page_break_before = root.xpath(".//w:pPr/w:pageBreakBefore", namespaces=NS)
    assert len(explicit_page_breaks) + len(page_break_before) >= 3
    assert root.xpath(".//w:pPr/w:sectPr", namespaces=NS)

    settings = etree.fromstring(settings_xml)
    assert settings.xpath("./w:updateFields[@w:val='true']", namespaces=NS)

    render_result = json.loads((tmp_path / "render_round_1" / "render_result.json").read_text(encoding="utf-8"))
    assert render_result["summary"]["toc_field_inserted"] is True
    assert render_result["summary"]["chapter_count"] == 2
    assert render_result["summary"]["body_section_donor_status"] == "PASS"
    assert render_result["summary"]["body_section_donor_summary"]["copied_part_count"] >= 2

    section_refs = root.xpath(".//w:sectPr/w:headerReference | .//w:sectPr/w:footerReference", namespaces=NS)
    assert section_refs
    rel_targets = {
        rel.get("Id"): rel.get("Target")
        for rel in rels_root.xpath(".//rel:Relationship", namespaces=NS)
    }
    for ref in section_refs:
        rel_id = ref.get(f"{{{R_NS}}}id")
        assert rel_id in rel_targets
        assert rel_id.startswith("rIdPhase111Body")
        target_part = f"word/{rel_targets[rel_id]}"
        assert target_part in names
        part_text = header_footer_text[target_part]
        assert "正文页眉" in part_text or "第 1 页" in part_text


def test_phase111_renderer_applies_source_identity_content_overrides(tmp_path: Path):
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
        body_items=[
            ("p", "模板学校", None),
            ("p", "本科毕业设计（论文）", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪论", "Heading1"),
        ],
        header_text="模板学校本科毕业设计（论文）",
    )
    extracted = Phase111Extractor().extract_docx(source, tmp_path / "source_extracted", document_id="source")
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    profile_path = tmp_path / "template_extracted" / "template_profile.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    profile["content_overrides"] = {
        "text_replacements": [
            {"old_text": "模板学校本科毕业设计（论文）", "new_text": "源论文学校毕业论文（设计）"},
            {"old_text": "模板学校", "new_text": "源论文学校"},
            {"old_text": "本科毕业设计（论文）", "new_text": "毕业论文（设计）"},
        ]
    }
    profile_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    Phase111AiPackageGenerator().generate(
        source_raw_text_json=extracted.artifacts["docx_raw_text"],
        template_profile_json=profile_path,
        output_dir=tmp_path / "normalized_md",
    )

    result = Phase111Renderer().render(
        package_dir=tmp_path / "normalized_md",
        template_profile_json=profile_path,
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        all_text = ""
        for name in zf.namelist():
            if name == "word/document.xml" or name.startswith("word/header"):
                all_text += "".join(etree.fromstring(zf.read(name)).xpath(".//w:t/text()", namespaces=NS))

    assert "源论文学校" in all_text
    assert "毕业论文（设计）" in all_text
    assert "模板学校" not in all_text
    assert result["summary"]["content_override_applied_count"] >= 2


def test_phase111_renderer_page_breaks_between_keywords_and_next_abstract(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n中文摘要。\n\n关键词：示例技术；学分互认\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nEnglish abstract.\n\nKey words: blockchain\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 1 绪论\n\n正文。\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    paragraphs = root.xpath(".//w:body/w:p", namespaces=NS)
    keyword_paras = [
        para for para in paragraphs
        if "关键词：" in "".join(para.xpath(".//w:t/text()", namespaces=NS))
        or "Key words:" in "".join(para.xpath(".//w:t/text()", namespaces=NS))
    ]
    assert len(keyword_paras) == 2
    en_keyword = keyword_paras[1]
    assert en_keyword.xpath("./w:pPr/w:pageBreakBefore", namespaces=NS)
    abstract_headings = [
        para for para in paragraphs
        if "Abstract" == "".join(para.xpath(".//w:t/text()", namespaces=NS)).strip()
    ]
    assert abstract_headings
    assert abstract_headings[0].xpath("./w:pPr/w:pageBreakBefore", namespaces=NS)


def test_phase111_renderer_consumes_manifest_front_matter_boundary_policy(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
                "pagination_policy": {
                    "front_matter": "none",
                    "after_cn_abstract": "page_break",
                    "after_en_abstract": "page_break",
                    "between_chapters": "page_break",
                },
                "section_policy": {
                    "body": {"start_break": "section_break_next_page"},
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n中文摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nEnglish abstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 1 绪论\n\n正文。\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    paragraphs = root.xpath(".//w:body/w:p", namespaces=NS)
    cn_heading = next(
        para for para in paragraphs
        if "摘  要" == "".join(para.xpath(".//w:t/text()", namespaces=NS)).strip()
    )
    en_heading = next(
        para for para in paragraphs
        if "Abstract" == "".join(para.xpath(".//w:t/text()", namespaces=NS)).strip()
    )
    assert not cn_heading.xpath("./w:pPr/w:pageBreakBefore", namespaces=NS)
    assert en_heading.xpath("./w:pPr/w:pageBreakBefore", namespaces=NS)
    assert result["summary"]["front_matter_boundary_policy"] == "none"
    assert result["summary"]["body_start_break_policy"] == "section_break_next_page"


def test_phase111_renderer_static_toc_entries_use_dot_leader_tab(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 1 绪论\n\n正文。\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    (package / "toc_source_evidence.md").write_text("# TOC Source Evidence\n\n目 录\n1 绪论1\n1.1 研究背景2\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    visible_text = "".join(root.xpath(".//w:t/text()", namespaces=NS))
    assert root.xpath(".//w:tabs/w:tab[@w:leader='dot']", namespaces=NS)
    assert root.xpath(".//w:r/w:tab", namespaces=NS)
    assert root.xpath(".//w:instrText[contains(., 'PAGEREF Phase111TocTarget')]", namespaces=NS)
    assert root.xpath(".//w:bookmarkStart[starts-with(@w:name, 'Phase111TocTarget')]", namespaces=NS)
    assert "1.1 研究背景2" not in visible_text
    assert result["summary"]["toc_static_entry_count"] == 2
    assert result["summary"]["toc_static_pageref_count"] == 2
    assert result["summary"]["toc_bookmark_target_count"] == 2


def test_phase111_renderer_static_toc_entries_inherit_template_toc_styles(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    _inject_sdt_toc_styles(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 1 绪论\n\n## 1.1 研究背景\n\n### 1.1.1 方法\n\n正文。\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
        styles = etree.fromstring(zf.read("word/styles.xml"))
    title = _paragraph_by_text(root, "目录")
    toc1 = _paragraph_by_text(root, "1 绪论1")
    toc2 = _paragraph_by_text(root, "1.1 研究背景1")
    toc3 = _paragraph_by_text(root, "1.1.1 方法1")

    assert _style_id(title) is None
    assert title.xpath("./w:pPr/w:jc[@w:val='center']", namespaces=NS)
    assert _run_size(title) == "28"
    assert _style_id(toc1) == "TOC1"
    assert _style_id(toc2) == "TOC2"
    assert _style_id(toc3) == "TOC3"
    assert toc1.xpath("./w:pPr/w:tabs/w:tab[@w:leader='dot' and @w:pos='8692']", namespaces=NS)
    assert toc2.xpath("./w:pPr/w:tabs/w:tab[@w:leader='dot' and @w:pos='8692']", namespaces=NS)
    assert toc2.xpath("./w:pPr/w:ind[@w:firstLine='280']", namespaces=NS)
    assert toc3.xpath("./w:pPr/w:ind[@w:firstLine='560']", namespaces=NS)
    assert styles.xpath(".//w:style[@w:styleId='TOC2']/w:pPr/w:ind[@w:firstLine='280']", namespaces=NS)
    assert styles.xpath(".//w:style[@w:styleId='TOC3']/w:pPr/w:ind[@w:firstLine='560']", namespaces=NS)
    assert not styles.xpath(".//w:style[@w:styleId='TOC3']/w:pPr/w:ind[@w:firstLineChars]", namespaces=NS)
    assert not toc1.xpath("./w:r/w:rPr/w:sz[@w:val='21']", namespaces=NS)
    assert not toc2.xpath("./w:r/w:rPr/w:b", namespaces=NS)
    assert not toc2.xpath("./w:r/w:rPr/w:smallCaps", namespaces=NS)
    body_children = list(root.xpath(".//w:body/*", namespaces=NS))
    toc_field = next(
        paragraph
        for paragraph in body_children
        if paragraph.xpath(".//w:instrText[contains(., 'TOC')]", namespaces=NS)
    )
    toc_field_index = body_children.index(toc_field)
    toc1_index = body_children.index(toc1)
    toc2_index = body_children.index(toc2)
    toc3_index = body_children.index(toc3)
    assert toc1_index == toc_field_index + 1
    assert toc2_index == toc1_index + 1
    assert toc3_index == toc2_index + 1
    assert toc_field.xpath(".//w:fldChar[@w:fldCharType='begin']", namespaces=NS)
    assert toc_field.xpath(".//w:fldChar[@w:fldCharType='separate']", namespaces=NS)
    assert not toc_field.xpath(".//w:fldChar[@w:fldCharType='end']", namespaces=NS)
    assert toc3.xpath(".//w:fldChar[@w:fldCharType='end']", namespaces=NS)
    assert result["summary"]["toc_static_pageref_count"] == 4
    assert result["summary"]["toc_visual_indent_fallback_count"] == 1
    assert result["summary"]["toc_style_visual_indent_fallback_count"] == 2


def test_phase111_renderer_confirms_heading_hierarchy_before_toc_and_styles(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    _inject_sdt_toc_styles(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text(
        "# 1 绪论\n\n# 1.1 研究背景\n\n#### 1.1.1 方法\n\n正文。\n",
        encoding="utf-8",
    )
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    heading2 = _paragraph_by_text(root, "1.1 研究背景")
    heading3 = _paragraph_by_text(root, "1.1.1 方法")
    toc2 = _paragraph_by_text(root, "1.1 研究背景1")
    toc3 = _paragraph_by_text(root, "1.1.1 方法1")

    assert _style_id(heading2) in {"Heading2", "2"}
    assert heading2.xpath("./w:pPr/w:outlineLvl[@w:val='1']", namespaces=NS)
    assert _style_id(heading3) in {"Heading3", "3"}
    assert heading3.xpath("./w:pPr/w:outlineLvl[@w:val='2']", namespaces=NS)
    assert _style_id(toc2) == "TOC2"
    assert _style_id(toc3) == "TOC3"
    assert result["summary"]["toc_hierarchy_source"] == "normalized_markdown_heading_levels+heading_number_semantic_guard"
    assert result["summary"]["toc_hierarchy_adjustment_count"] == 2
    assert result["summary"]["heading_hierarchy_adjustment_count"] == 2


def test_phase111_renderer_keeps_space_before_latin_subheading_when_template_is_compact(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    _inject_sdt_toc_styles(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    profile_path = tmp_path / "template_extracted" / "template_profile.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    profile.setdefault("heading_style_profile", {}).setdefault("heading_3", {}).setdefault("text_policy", {})[
        "number_title_separator"
    ] = "none"
    profile_path.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")

    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text(
        "# 1 绪论\n\n### 4.5.3BLEU等评价指标\n\n### 4.6.2验证BLEU结果分析\n\n正文。\n",
        encoding="utf-8",
    )
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=profile_path,
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    body_heading = _paragraph_by_text(root, "4.5.3 BLEU等评价指标")
    compact_body_heading = _paragraph_by_text(root, "4.6.2验证BLEU结果分析")
    toc_heading = _paragraph_by_text(root, "4.5.3 BLEU等评价指标1")
    compact_toc_heading = _paragraph_by_text(root, "4.6.2验证BLEU结果分析1")

    assert _style_id(body_heading) in {"Heading3", "3"}
    assert _style_id(compact_body_heading) in {"Heading3", "3"}
    assert _style_id(toc_heading) == "TOC3"
    assert _style_id(compact_toc_heading) == "TOC3"


def test_phase111_renderer_excludes_true_level4_from_three_level_toc(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
    )
    _inject_sdt_toc_styles(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text(
        "# 1 绪论\n\n## 1.1 研究背景\n\n### 1.1.1 方法\n\n#### 1.1.1.1 细节\n\n正文。\n",
        encoding="utf-8",
    )
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    visible_text = "".join(root.xpath(".//w:t/text()", namespaces=NS))
    heading4 = _paragraph_by_text(root, "1.1.1.1 细节")

    assert "1.1.1.1 细节1" not in visible_text
    assert _style_id(heading4) in {"Heading3", "3"}
    assert result["summary"]["toc_static_pageref_count"] == 4


def test_phase111_renderer_applies_template_role_styles_from_profile(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面", None),
            ("p", "摘  要", None),
            ("p", "模板摘要正文用于抽取摘要四号格式。", "Normal"),
            ("p", "关键词：模板；格式", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "1.1.1研究方法", None),
            ("p", "这是一段用于抽取正文小四格式的模板正文内容。", "Normal"),
        ],
        normal_font_size_half_points=24,
    )
    _replace_template_styles_and_formats(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n中文摘要正文应继承四号。\n\n关键词：示例技术；学分\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nEnglish abstract should inherit size 28.\n\nKey words: blockchain\n", encoding="utf-8")
    (package / "01-绪论.md").write_text(
        "# 第1章 绪论\n\n## 1.1 研究背景\n\n### 1.1.1 研究方法\n\n正文段落应继承小四。\n",
        encoding="utf-8",
    )
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))

    cn_abstract = _paragraph_by_text(root, "中文摘要正文应继承四号。")
    cn_keywords = _paragraph_by_text(root, "关键词：示例技术；学分")
    body = _paragraph_by_text(root, "正文段落应继承小四。")
    heading1 = _paragraph_by_text(root, "第1章 绪论")
    heading2 = _paragraph_by_text(root, "1.1 研究背景")
    heading3 = _paragraph_by_text(root, "1.1.1研究方法")

    assert _run_size(cn_abstract) == "28"
    assert _run_size(cn_keywords) == "28"
    assert _run_size(body) == "24"
    assert _style_id(heading1) == "1"
    assert _style_id(heading2) == "2"
    assert _style_id(heading3) == "3"
    assert _run_size(heading1) == "32"
    assert _run_size(heading2) == "32"
    assert _run_size(heading3) == "28"
    assert result["summary"]["template_style_roles_applied"]


def test_phase111_renderer_does_not_apply_reference_title_style_to_entries_without_entry_samples(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面", None),
            ("p", "摘  要", None),
            ("p", "模板摘要正文。", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "正文段落用于抽取小四正文格式。", "Normal"),
            ("p", "参考文献", "Heading1"),
        ],
        normal_font_size_half_points=24,
        normal_first_line_indent=420,
    )
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 第1章 绪 论\n\n正文。\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\nVaswani A, Shazeer N. Attention Is All You Need[J].\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    title = _paragraph_by_text(root, "参考文献")
    entry = _paragraph_by_text(root, "Vaswani A, Shazeer N. Attention Is All You Need[J].")

    assert _style_id(title) == "Heading1"
    assert _run_size(title) == "32"
    assert _style_id(entry) == "Normal"
    assert _run_size(entry) == "24"
    assert not entry.xpath(".//w:rPr/w:b", namespaces=NS)
    assert entry.xpath("./w:pPr/w:ind[@w:firstLine='420']", namespaces=NS)


def test_phase111_renderer_uses_reference_entry_profile_when_template_has_entries(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面", None),
            ("p", "摘  要", None),
            ("p", "模板摘要正文。", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "正文段落用于抽取小四正文格式。", "Normal"),
            ("p", "参考文献", "Heading1"),
            ("p", "刘学玉. JAVA编程语言在计算机软件开发中的应用[J]. 电子技术与软件工程, 2022, (01): 57-60.", "ab"),
        ],
        normal_font_size_half_points=24,
    )
    _add_reference_entry_style(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 第1章 绪 论\n\n正文。\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\nVaswani A, Shazeer N. Attention Is All You Need[J].\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    title = _paragraph_by_text(root, "参考文献")
    entry = _paragraph_by_text(root, "Vaswani A, Shazeer N. Attention Is All You Need[J].")

    assert _style_id(title) == "Heading1"
    assert _style_id(entry) == "ab"
    assert _run_size(entry) == "24"
    assert not entry.xpath(".//w:rPr/w:b", namespaces=NS)


def test_phase111_renderer_adds_reference_bookmarks_and_superscript_ref_fields(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "正文段落用于抽取小四正文格式。", "Normal"),
            ("p", "参考文献", "Heading1"),
            ("p", "刘学玉. 示例文献[J].", "ab"),
        ],
        normal_font_size_half_points=24,
    )
    _add_reference_entry_style(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
                "reference_policy": {
                    "content_edit": "forbidden",
                    "enable_reference_bookmarks": True,
                    "enable_inline_ref_fields": True,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 第1章 绪 论\n\n正文引用[1]。\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] Vaswani A. Attention Is All You Need[J].\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")
    (package / "reference_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_reference_index.v1",
                "references": [{"id": "ref_1", "number": 1, "raw_text": "[1] Vaswani A. Attention Is All You Need[J]."}],
                "inline_citations": [{"number": 1, "text": "[1]", "file": "01-绪论.md"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    body = _paragraph_by_text(root, "正文引用[1]。")
    reference = _paragraph_by_text(root, "[1] Vaswani A. Attention Is All You Need[J].")

    assert reference.xpath(".//w:bookmarkStart[@w:name='Phase111Ref001']", namespaces=NS)
    children = list(reference)
    bookmark_start_index = next(i for i, child in enumerate(children) if etree.QName(child).localname == "bookmarkStart")
    bookmark_end_index = next(i for i, child in enumerate(children) if etree.QName(child).localname == "bookmarkEnd")
    body_run_index = next(i for i, child in enumerate(children) if etree.QName(child).localname == "r" and "Vaswani" in "".join(child.xpath(".//w:t/text()", namespaces=NS)))
    assert bookmark_start_index < bookmark_end_index < body_run_index
    assert body.xpath(".//w:instrText[contains(., 'REF Phase111Ref001')]", namespaces=NS)
    assert body.xpath(".//w:r[w:rPr/w:vertAlign[@w:val='superscript'] and w:t='[1]']", namespaces=NS)
    assert result["summary"]["reference_bookmark_count"] == 1
    assert result["summary"]["inline_citation_ref_field_count"] == 1
    assert result["summary"]["inline_citation_superscript_count"] == 1


def test_phase111_renderer_skips_leading_declaration_misclassified_as_chapter(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪 论", "Heading1")],
        header_text="正文页眉",
        footer_text="第 1 页",
    )
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": [
                    "01-本人签名：日期：.md",
                    "02-1 绪论.md",
                    "03-2 系统设计.md",
                    "REFERENCES.md",
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-本人签名：日期：.md").write_text("# 本人签名：                                     日期：\n\n声明页文本。\n", encoding="utf-8")
    (package / "02-1 绪论.md").write_text("# 1 绪论\n\n正文。\n", encoding="utf-8")
    (package / "03-2 系统设计.md").write_text("# 2 系统设计\n\n正文二。\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    for filename, key, version in [
        ("table_index.json", "tables", "phase111_table_index.v1"),
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    text = "".join(root.xpath(".//w:t/text()", namespaces=NS))
    toc_text = []
    in_toc = False
    for para in root.xpath(".//w:body/w:p", namespaces=NS):
        para_text = "".join(para.xpath(".//w:t/text()", namespaces=NS)).strip()
        if para_text.replace(" ", "") == "目录":
            in_toc = True
            continue
        if in_toc and para.xpath("./w:pPr/w:sectPr", namespaces=NS):
            break
        if in_toc:
            toc_text.append(para_text)

    assert "声明页文本" not in text
    assert "本人签名" not in "\n".join(toc_text)
    assert "1 绪论" in "\n".join(toc_text)
    assert result["summary"]["chapter_count"] == 2
    assert result["summary"]["leading_non_body_file_count"] == 1
    assert "01-本人签名：日期：.md" in result["summary"]["leading_non_body_files_skipped"]


def test_phase111_renderer_rejects_invalid_package_when_validation_enabled(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        body_items=[("p", "模板封面", None), ("p", "摘  要", None)],
    )
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text("{}", encoding="utf-8")

    try:
        Phase111Renderer().render(
            package_dir=package,
            template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
            output_docx=tmp_path / "formatted.docx",
        )
    except ValueError as exc:
        assert "validation failed" in str(exc)
    else:
        raise AssertionError("renderer should reject invalid package")


def test_phase111_renderer_renders_tables_images_and_equation_placeholders(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "表 1-1 模板表题", "a3"),
            ("table", "指标", None),
        ],
    )
    _add_template_table_styles(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    (package / "assets" / "images").mkdir(parents=True)
    (package / "assets" / "equations").mkdir(parents=True)
    image_path = package / "assets" / "images" / "img_001.png"
    image_path.write_bytes(TINY_PNG)
    _write_equation_asset(package / "assets" / "equations" / "eq_001.xml")
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text(
        "# 第1章 绪论\n\n表1.1渲染表题\n\n[[TABLE:table_001]]\n\n![fig_001](assets/images/img_001.png)\n\n图 1-1 示例图\n\n[[EQUATION:eq_001]]\n",
        encoding="utf-8",
    )
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    (package / "table_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_table_index.v1",
                "tables": [
                    {
                        "id": "table_001",
                        "caption": "表9.9 错位旧表题",
                        "rows": [["指标", "结果"], ["A", "通过"]],
                        "border_model": "three_line_table",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "figure_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_figure_index.v1",
                "figures": [
                    {
                        "id": "fig_001",
                        "path": "assets/images/img_001.png",
                        "caption": "图 1-1 示例图",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "reference_index.json").write_text(
        json.dumps(
            {"schema_version": "phase111_reference_index.v1", "references": [], "inline_citations": []},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "equation_index.json").write_text(
        json.dumps(
            {"schema_version": "phase111_equation_index.v1", "equations": [{"id": "eq_001", "text": "E=mc^2", "source_type": "omml_xml", "path": "assets/equations/eq_001.xml", "render": "omml"}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        names = set(zf.namelist())
        document_xml = zf.read("word/document.xml")
        rels_xml = zf.read("word/_rels/document.xml.rels")
        content_types_xml = zf.read("[Content_Types].xml")
    root = etree.fromstring(document_xml)
    rels_root = etree.fromstring(rels_xml)
    ct_root = etree.fromstring(content_types_xml)
    text = "".join(root.xpath(".//w:t/text()", namespaces=NS))

    assert root.xpath(".//w:tbl", namespaces=NS)
    assert root.xpath(".//w:p[w:pPr/w:pStyle[@w:val='a3'] and .//w:t='表1.1渲染表题']", namespaces=NS)
    assert len(root.xpath(".//w:p[.//w:t='表1.1渲染表题']", namespaces=NS)) == 1
    assert "表9.9 错位旧表题" not in text
    assert root.xpath(".//w:tbl/w:tblPr/w:tblStyle[@w:val='ae']", namespaces=NS)
    assert root.xpath(".//w:tblBorders/w:top[@w:val='single' and @w:sz='8']", namespaces=NS)
    assert root.xpath(".//w:tblBorders/w:insideH[@w:val='none']", namespaces=NS)
    assert root.xpath(".//w:tbl/w:tr[1]/w:tc/w:tcPr/w:tcBorders/w:bottom[@w:val='single']", namespaces=NS)
    assert not root.xpath(".//w:tbl/w:tr[position()>1]/w:tc/w:tcPr/w:tcBorders/w:bottom[@w:val='single']", namespaces=NS)
    assert root.xpath(".//w:tblGrid/w:gridCol[@w:w='2400']", namespaces=NS)
    assert root.xpath(".//w:tblGrid/w:gridCol[@w:w='3600']", namespaces=NS)
    assert root.xpath(".//w:tbl/w:tr[1]/w:tc[1]/w:tcPr/w:tcW[@w:w='2400']", namespaces=NS)
    assert root.xpath(".//w:tbl/w:tr[1]/w:tc[2]/w:tcPr/w:tcW[@w:w='3600']", namespaces=NS)
    assert root.xpath(".//w:tbl//w:tc//w:pPr/w:jc[@w:val='center']", namespaces=NS)
    assert root.xpath(".//w:tbl//w:tc//w:rPr/w:rFonts[@w:eastAsia='宋体']", namespaces=NS)
    assert root.xpath(".//w:tbl//w:tc//w:rPr/w:sz[@w:val='21']", namespaces=NS)
    assert root.xpath(".//a:blip[@r:embed]", namespaces=NS)
    caption_paragraph = _paragraph_by_text(root, "图 1-1 示例图")
    image_paragraph = next(p for p in root.xpath(".//w:body/w:p[.//w:drawing]", namespaces=NS))
    assert image_paragraph.xpath("./w:pPr/w:keepNext", namespaces=NS)
    assert caption_paragraph.xpath("./w:pPr/w:jc[@w:val='center']", namespaces=NS)
    assert caption_paragraph.xpath("./w:pPr/w:keepLines", namespaces=NS)
    assert "word/media/phase111_image_1.png" in names
    assert rels_root.xpath(".//rel:Relationship[@Id='rIdPhase111Image1']", namespaces=NS)
    assert ct_root.xpath(".//ct:Default[@Extension='png']", namespaces={"ct": "http://schemas.openxmlformats.org/package/2006/content-types"})
    assert "公式占位：eq_001" not in text
    assert root.xpath(".//m:oMath[.//m:t='E=mc^2']", namespaces=NS)

    render_result = json.loads((tmp_path / "render_round_1" / "render_result.json").read_text(encoding="utf-8"))
    assert render_result["summary"]["table_count"] == 1
    assert render_result["summary"]["table_caption_count"] == 1
    assert render_result["summary"]["image_count"] == 1
    assert render_result["summary"]["figure_caption_count"] == 1
    assert render_result["summary"]["equation_count"] == 1
    assert render_result["summary"]["equation_placeholder_count"] == 0


def test_phase111_renderer_scales_template_widths_and_uses_inherited_table_cell_run(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "表 1-1 模板表题", "a3"),
            ("table", "指标", None),
        ],
        normal_font_size_half_points=24,
    )
    _add_template_table_styles(template)
    _make_table_cells_inherit_default_run(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    package.mkdir()
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 第1章 绪论\n\n表1.1多列表题\n\n[[TABLE:table_001]]\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    (package / "table_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_table_index.v1",
                "tables": [
                    {
                        "id": "table_001",
                        "caption": "",
                        "rows": [["A", "B", "C"], ["1", "2", "3"]],
                        "border_model": "three_line_table",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    for filename, key, version in [
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    widths = [int(value) for value in root.xpath(".//w:tbl[w:tblPr/w:tblCaption]/w:tblGrid/w:gridCol/@w:w", namespaces=NS)]
    assert len(widths) == 3
    assert sum(widths) == 6000
    assert widths[0] < widths[1] and widths[0] < widths[2]
    assert root.xpath(".//w:tbl//w:rPr/w:rFonts[@w:eastAsia='宋体']", namespaces=NS)
    assert root.xpath(".//w:tbl//w:rPr/w:sz[@w:val='24']", namespaces=NS)


def test_phase111_renderer_renders_omml_equation_inside_table_cell(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪论", "Heading1"),
            ("table", "指标", None),
        ],
    )
    _add_template_table_styles(template)
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    (package / "assets" / "equations").mkdir(parents=True)
    _write_equation_asset(package / "assets" / "equations" / "eq_001.xml", "factor = 0.5")
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "input_dir": ".",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-绪论.md").write_text("# 第1章 绪论\n\n[[TABLE:table_001]]\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n\n", encoding="utf-8")
    (package / "table_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_table_index.v1",
                "tables": [
                    {
                        "id": "table_001",
                        "rows": [["项目", "配置"], ["调度因子", {"text": "factor = 0.5", "equations": [{"id": "eq_001"}]}]],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "figure_index.json").write_text(json.dumps({"schema_version": "phase111_figure_index.v1", "figures": []}), encoding="utf-8")
    (package / "reference_index.json").write_text(json.dumps({"schema_version": "phase111_reference_index.v1", "references": [], "inline_citations": []}), encoding="utf-8")
    (package / "equation_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_equation_index.v1",
                "equations": [{"id": "eq_001", "path": "assets/equations/eq_001.xml", "source_type": "omml_xml", "render": "omml"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    assert root.xpath(".//w:tbl//m:oMath[.//m:t='factor = 0.5']", namespaces=NS)
    assert "公式占位" not in "".join(root.xpath(".//w:t/text()", namespaces=NS))


def test_phase111_renderer_rejects_invalid_inherited_table_cell_font_names(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "模板封面", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "表 1-1 模板表题", "a3"),
            ("table", "指标", None),
        ],
        normal_font_size_half_points=24,
    )
    _add_template_table_styles(template)
    _make_table_cells_inherit_default_run(template)
    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted").to_dict()
    profile["table_style_profile"]["body_cell_profile"]["run"]["font_ascii"] = "ثخجه"
    profile["table_style_profile"]["body_cell_profile"]["run"]["font_east_asia"] = "ثخجه"
    profile["table_style_profile"]["header_cell_profile"]["run"]["font_ascii"] = "ثخجه"
    profile["table_style_profile"]["header_cell_profile"]["run"]["font_east_asia"] = "ثخجه"
    profile_path = tmp_path / "template_extracted" / "template_profile.json"
    profile_path.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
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
                "chapter_order": ["01-正文.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-正文.md").write_text("# 第1章 正文\n\n表1.1测试表\n\n[[TABLE:table_001]]\n", encoding="utf-8")
    (package / "REFERENCES.md").write_text("# 参考文献\n", encoding="utf-8")
    (package / "table_index.json").write_text(
        json.dumps({"schema_version": "phase111_table_index.v1", "tables": [{"id": "table_001", "rows": [["列"], ["值"]]}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    for filename, key, version in [
        ("figure_index.json", "figures", "phase111_figure_index.v1"),
        ("reference_index.json", "references", "phase111_reference_index.v1"),
        ("equation_index.json", "equations", "phase111_equation_index.v1"),
    ]:
        (package / filename).write_text(json.dumps({"schema_version": version, key: []}, ensure_ascii=False), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=profile_path,
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        document_xml = zf.read("word/document.xml")
    root = etree.fromstring(document_xml)
    assert "ثخجه" not in document_xml.decode("utf-8")
    assert root.xpath(".//w:tbl//w:rPr/w:rFonts[@w:eastAsia='宋体']", namespaces=NS)


def test_phase111_renderer_treats_compact_figure_caption_as_rendered_caption(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    (package / "assets" / "images").mkdir(parents=True)
    (package / "assets" / "images" / "img_001.png").write_bytes(TINY_PNG)
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_markdown_package.v1",
                "package_type": "normalized_source",
                "abstract_cn_file": "00-摘要.md",
                "abstract_en_file": "00-Abstract.md",
                "reference_file": "REFERENCES.md",
                "chapter_order": ["01-正文.md", "REFERENCES.md"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "00-摘要.md").write_text("# 摘  要\n\n摘要。\n", encoding="utf-8")
    (package / "00-Abstract.md").write_text("# Abstract\n\nAbstract.\n", encoding="utf-8")
    (package / "01-正文.md").write_text(
        "# 第1章 正文\n\n![fig_001](assets/images/img_001.png)\n\n图5.5翻译结果写入与返回核心图\n",
        encoding="utf-8",
    )
    (package / "REFERENCES.md").write_text("# 参考文献\n", encoding="utf-8")
    (package / "table_index.json").write_text(json.dumps({"schema_version": "phase111_table_index.v1", "tables": []}), encoding="utf-8")
    (package / "figure_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_figure_index.v1",
                "figures": [
                    {
                        "id": "fig_001",
                        "path": "assets/images/img_001.png",
                        "caption": "图5.5翻译结果写入与返回核心图",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "reference_index.json").write_text(
        json.dumps({"schema_version": "phase111_reference_index.v1", "references": [], "inline_citations": []}),
        encoding="utf-8",
    )
    (package / "equation_index.json").write_text(json.dumps({"schema_version": "phase111_equation_index.v1", "equations": []}), encoding="utf-8")

    result = Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )

    with zipfile.ZipFile(result["formatted_docx"]) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    assert _paragraph_by_text(root, "图5.5翻译结果写入与返回核心图").xpath("./w:pPr/w:jc[@w:val='center']", namespaces=NS)
    assert result["summary"]["figure_caption_count"] == 1
