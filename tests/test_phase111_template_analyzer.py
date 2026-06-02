import json
import zipfile
from pathlib import Path

from lxml import etree

from tests.fixtures.docx_factory import create_minimal_docx
from tools.phase111 import (
    PHASE111_BODY_SECTION_DONOR_SCHEMA_VERSION,
    PHASE111_FRONT_SLOT_PROFILE_SCHEMA_VERSION,
    PHASE111_TEMPLATE_ANALYSIS_SCHEMA_VERSION,
    PHASE111_TEMPLATE_PROFILE_SCHEMA_VERSION,
    Phase111TemplateAnalyzer,
)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


def _qn(local: str) -> str:
    return f"{{{W_NS}}}{local}"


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
    extra = etree.fromstring(
        f"""<w:style xmlns:w="{W_NS}" w:type="paragraph" w:styleId="3">
  <w:name w:val="heading 3"/>
  <w:basedOn w:val="Normal"/>
  <w:next w:val="Normal"/>
  <w:pPr><w:outlineLvl w:val="2"/></w:pPr>
  <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="黑体"/><w:b/><w:sz w:val="28"/></w:rPr>
</w:style>"""
    )
    styles.append(extra)
    entries["word/styles.xml"] = etree.tostring(styles, encoding="utf-8", xml_declaration=True)

    root = etree.fromstring(entries["word/document.xml"])
    for p in root.xpath(".//w:body/w:p", namespaces=NS):
        text = "".join(p.xpath(".//w:t/text()", namespaces=NS)).strip()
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
            r_pr = r.find("./w:rPr", NS) if r is not None else None
            if r is not None and r_pr is None:
                r_pr = etree.Element(_qn("rPr"))
                r.insert(0, r_pr)
            if r_pr is not None:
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


def _set_bold_for_paragraph_prefixes(path: Path, prefixes: tuple[str, ...], *, size: str = "36") -> None:
    with zipfile.ZipFile(path, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries["word/document.xml"])
    for p in root.xpath(".//w:body/w:p", namespaces=NS):
        text = "".join(p.xpath(".//w:t/text()", namespaces=NS)).strip()
        if not any(text.startswith(prefix) for prefix in prefixes):
            continue
        r = p.find("./w:r", NS)
        if r is None:
            continue
        r_pr = r.find("./w:rPr", NS)
        if r_pr is None:
            r_pr = etree.Element(_qn("rPr"))
            r.insert(0, r_pr)
        if r_pr.find("./w:b", NS) is None:
            r_pr.append(etree.Element(_qn("b")))
        sz = r_pr.find("./w:sz", NS)
        if sz is None:
            sz = etree.SubElement(r_pr, _qn("sz"))
        sz.set(_qn("val"), size)
        sz_cs = r_pr.find("./w:szCs", NS)
        if sz_cs is None:
            sz_cs = etree.SubElement(r_pr, _qn("szCs"))
        sz_cs.set(_qn("val"), size)
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _set_paragraph_direct_indent(path: Path, prefix: str, *, first_line: str, left: str | None = None) -> None:
    with zipfile.ZipFile(path, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries["word/document.xml"])
    for p in root.xpath(".//w:body/w:p", namespaces=NS):
        text = "".join(p.xpath(".//w:t/text()", namespaces=NS)).strip()
        if not text.startswith(prefix):
            continue
        p_pr = p.find("./w:pPr", NS)
        if p_pr is None:
            p_pr = etree.Element(_qn("pPr"))
            p.insert(0, p_pr)
        ind = p_pr.find("./w:ind", NS)
        if ind is None:
            ind = etree.SubElement(p_pr, _qn("ind"))
        ind.set(_qn("firstLine"), first_line)
        if left is not None:
            ind.set(_qn("left"), left)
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
  <w:pPr><w:spacing w:before="0" w:beforeAutospacing="0" w:after="0" w:afterAutospacing="0" w:line="360" w:lineRule="auto"/></w:pPr>
  <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr>
</w:style>"""
        )
    )
    entries["word/styles.xml"] = etree.tostring(styles, encoding="utf-8", xml_declaration=True)
    root = etree.fromstring(entries["word/document.xml"])
    for paragraph in root.xpath(".//w:p[w:pPr/w:pStyle[@w:val='ab']]", namespaces=NS):
        p_pr = paragraph.find("./w:pPr", namespaces=NS)
        if p_pr is None:
            continue
        spacing = p_pr.find("./w:spacing", namespaces=NS)
        if spacing is None:
            spacing = etree.Element(_qn("spacing"))
            p_pr.append(spacing)
        spacing.set(_qn("before"), "0")
        spacing.set(_qn("beforeAutospacing"), "0")
        spacing.set(_qn("after"), "0")
        spacing.set(_qn("afterAutospacing"), "0")
        spacing.set(_qn("line"), "360")
        spacing.set(_qn("lineRule"), "auto")
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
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
        text = "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip()
        if not text.startswith("表 1-1"):
            continue
        p_pr = paragraph.find("./w:pPr", namespaces=NS)
        if p_pr is None:
            p_pr = etree.Element(_qn("pPr"))
            paragraph.insert(0, p_pr)
        style = p_pr.find("./w:pStyle", namespaces=NS) or etree.Element(_qn("pStyle"))
        style.set(_qn("val"), "a3")
        if style.getparent() is None:
            p_pr.insert(0, style)
        jc = p_pr.find("./w:jc", namespaces=NS) or etree.Element(_qn("jc"))
        jc.set(_qn("val"), "center")
        if jc.getparent() is None:
            p_pr.append(jc)
        r = paragraph.find("./w:r", namespaces=NS)
        r_pr = r.find("./w:rPr", namespaces=NS) if r is not None else None
        if r is not None and r_pr is None:
            r_pr = etree.Element(_qn("rPr"))
            r.insert(0, r_pr)
        if r_pr is not None:
            fonts = r_pr.find("./w:rFonts", namespaces=NS) or etree.SubElement(r_pr, _qn("rFonts"))
            fonts.set(_qn("ascii"), "宋体")
            fonts.set(_qn("eastAsia"), "宋体")
            sz = r_pr.find("./w:sz", namespaces=NS) or etree.SubElement(r_pr, _qn("sz"))
            sz.set(_qn("val"), "21")
    table = root.find(".//w:body/w:tbl", namespaces=NS)
    if table is not None:
        tbl_pr = table.find("./w:tblPr", namespaces=NS)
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
        first_row = table.find("./w:tr", namespaces=NS)
        if first_row is not None:
            tr_pr = etree.Element(_qn("trPr"))
            tr_height = etree.SubElement(tr_pr, _qn("trHeight"))
            tr_height.set(_qn("val"), "420")
            tr_height.set(_qn("hRule"), "atLeast")
            first_row.insert(0, tr_pr)
        for cell in table.xpath(".//w:tc", namespaces=NS):
            tc_pr = cell.find("./w:tcPr", namespaces=NS)
            if tc_pr is None:
                tc_pr = etree.Element(_qn("tcPr"))
                cell.insert(0, tc_pr)
            tc_w = etree.Element(_qn("tcW"))
            tc_w.set(_qn("w"), "2400")
            tc_w.set(_qn("type"), "dxa")
            tc_pr.append(tc_w)
            margin = etree.Element(_qn("tcMar"))
            for edge_name in ("top", "left", "bottom", "right"):
                edge = etree.SubElement(margin, _qn(edge_name))
                edge.set(_qn("w"), "0")
                edge.set(_qn("type"), "dxa")
            tc_pr.append(margin)
            for paragraph in cell.xpath(".//w:p", namespaces=NS):
                p_pr = paragraph.find("./w:pPr", namespaces=NS)
                if p_pr is None:
                    p_pr = etree.Element(_qn("pPr"))
                    paragraph.insert(0, p_pr)
                p_jc = etree.SubElement(p_pr, _qn("jc"))
                p_jc.set(_qn("val"), "center")
                for run in paragraph.xpath("./w:r", namespaces=NS):
                    r_pr = run.find("./w:rPr", namespaces=NS)
                    if r_pr is None:
                        r_pr = etree.Element(_qn("rPr"))
                        run.insert(0, r_pr)
                    fonts = r_pr.find("./w:rFonts", namespaces=NS) or etree.SubElement(r_pr, _qn("rFonts"))
                    fonts.set(_qn("ascii"), "宋体")
                    fonts.set(_qn("eastAsia"), "宋体")
                    sz = r_pr.find("./w:sz", namespaces=NS) or etree.SubElement(r_pr, _qn("sz"))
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


def test_phase111_template_analyzer_extracts_front_template_and_profile(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "学校封面", None),
            ("p", "论文中文题名", None),
            ("p", "摘  要", None),
            ("p", "模板摘要正文。", "Normal"),
            ("toc", "目 录", None),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "这是一段用于抽取正文格式的模板正文内容。", "Normal"),
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
            ("table", "指标", None),
            ("p", "表 1-1 指标说明", None),
            ("equation", "E=mc^2", None),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
        header_text="正文页眉",
        footer_text="第 1 页",
    )

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    profile_path = tmp_path / "template_extracted" / "template_profile.json"
    front_path = Path(profile.front_template["path"])
    donor_path = Path(profile.section_profiles["body"]["donor_path"])
    analysis = json.loads((tmp_path / "template_extracted" / "template_analysis.json").read_text(encoding="utf-8"))
    donor = json.loads(donor_path.read_text(encoding="utf-8"))

    assert profile.schema_version == PHASE111_TEMPLATE_PROFILE_SCHEMA_VERSION
    assert profile_path.is_file()
    assert front_path.is_file()
    assert donor_path.is_file()
    assert analysis["schema_version"] == PHASE111_TEMPLATE_ANALYSIS_SCHEMA_VERSION
    assert donor["schema_version"] == PHASE111_BODY_SECTION_DONOR_SCHEMA_VERSION
    assert profile.front_template["anchor"]["role_hint"] == "cn_abstract_title"
    assert profile.front_slot_profile["schema_version"] == PHASE111_FRONT_SLOT_PROFILE_SCHEMA_VERSION
    assert profile.front_slot_profile["summary"]["cover_detected"] is True
    assert profile.front_slot_profile["summary"]["abstract_cn_detected"] is True
    assert profile.front_slot_profile["summary"]["toc_detected"] is True
    assert profile.front_slot_profile["summary"]["body_detected"] is True
    assert [slot["role"] for slot in profile.front_slot_profile["slots"]] == [
        "cover",
        "abstract_cn",
        "toc",
        "body",
    ]
    cover_slot = profile.front_slot_profile["slots"][0]
    assert cover_slot["body_child_range"] == [0, 1]
    assert cover_slot["header_footer"] == "none"
    assert cover_slot["page_number"] == "none"
    body_slot = profile.front_slot_profile["slots"][-1]
    assert body_slot["start_anchor"]["role_hint"] == "chapter_heading_candidate"
    assert body_slot["header_footer_donor"] == "template_first_chapter_section"
    assert profile.section_profiles["front_slots"]["summary"]["slot_count"] == 4
    assert analysis["summary"]["front_slot_summary"]["toc_detected"] is True
    assert profile.section_profiles["body"]["start_anchor"]["role_hint"] == "chapter_heading_candidate"
    assert profile.section_profiles["body"]["has_header"] is True
    assert profile.section_profiles["body"]["has_footer"] is True
    assert profile.toc_style_profile["render_mode"] == "word_toc_field"
    assert profile.table_style_profile["default_border_model"] == "three_line_table"
    assert profile.equation_style_profile["mode"] == "weak_preserve"
    assert profile.reference_style_profile["content_edit"] == "forbidden"
    assert profile.heading_style_profile["heading_1"]["sample_count"] >= 1
    assert profile.figure_style_profile["sample_count"] == 1

    with zipfile.ZipFile(front_path) as zf:
        document_xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
    assert "学校封面" in document_xml
    assert "论文中文题名" in document_xml
    assert "摘" not in document_xml
    assert "第1章" not in document_xml


def test_phase111_template_analyzer_handles_missing_landmarks_with_fallbacks(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        body_items=[
            ("p", "封面文本", None),
            ("p", "正文文本", None),
        ],
    )

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    analysis = json.loads((tmp_path / "template_extracted" / "template_analysis.json").read_text(encoding="utf-8"))
    donor = json.loads(Path(profile.section_profiles["body"]["donor_path"]).read_text(encoding="utf-8"))

    assert analysis["summary"]["cn_abstract_found"] is False
    assert analysis["summary"]["front_slot_summary"]["slot_count"] == 0
    assert profile.front_slot_profile["schema_version"] == PHASE111_FRONT_SLOT_PROFILE_SCHEMA_VERSION
    assert profile.front_slot_profile["slots"] == []
    assert profile.front_slot_profile["summary"]["cover_detected"] is False
    assert analysis["summary"]["first_chapter_found"] is False
    assert profile.front_template["body_child_range"] == []
    assert donor["summary"]["has_section_xml"] is True
    assert Path(profile.front_template["path"]).is_file()


def test_phase111_template_analyzer_detects_sdt_toc_before_body(tmp_path: Path):
    template = tmp_path / "template.docx"
    create_minimal_docx(
        template,
        include_heading_styles=True,
        body_items=[
            ("p", "学校封面", None),
            ("p", "摘  要", None),
            ("p", "模板摘要正文。", "Normal"),
            ("p", "Abstract", None),
            ("p", "Template abstract body.", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "正文内容。", "Normal"),
        ],
    )
    with zipfile.ZipFile(template, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    document_xml = entries["word/document.xml"].decode("utf-8")
    sdt_toc = """    <w:sdt>
      <w:sdtContent>
        <w:p><w:r><w:t>目录</w:t></w:r></w:p>
        <w:p>
          <w:r><w:fldChar w:fldCharType="begin"/></w:r>
          <w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" \\h \\u </w:instrText></w:r>
          <w:r><w:fldChar w:fldCharType="separate"/></w:r>
          <w:r><w:t>第1章 绪论\t1</w:t></w:r>
          <w:r><w:fldChar w:fldCharType="end"/></w:r>
        </w:p>
      </w:sdtContent>
    </w:sdt>"""
    document_xml = document_xml.replace(
        '    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪 论</w:t></w:r></w:p>',
        sdt_toc + '\n    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪 论</w:t></w:r></w:p>',
    )
    entries["word/document.xml"] = document_xml.encode("utf-8")
    with zipfile.ZipFile(template, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    slots = profile.front_slot_profile["slots"]

    assert profile.front_slot_profile["summary"]["toc_detected"] is True
    assert [slot["role"] for slot in slots] == ["cover", "abstract_cn", "abstract_en", "toc", "body"]
    toc_slot = next(slot for slot in slots if slot["role"] == "toc")
    assert toc_slot["start_anchor"]["type"] == "structured_document_tag"
    assert toc_slot["start_anchor"]["role_hint"] == "toc_field"
    assert toc_slot["render_mode"] == "word_toc_field_with_static_fallback"


def test_phase111_template_analyzer_extracts_sdt_toc_internal_styles(tmp_path: Path):
    template = tmp_path / "template.docx"
    create_minimal_docx(
        template,
        include_heading_styles=True,
        body_items=[
            ("p", "学校封面", None),
            ("p", "摘  要", None),
            ("p", "模板摘要正文。", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "正文内容。", "Normal"),
        ],
    )
    with zipfile.ZipFile(template, "r") as zf:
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
    <w:pPr><w:spacing w:line="360" w:lineRule="auto"/><w:ind w:firstLine="560"/></w:pPr>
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
          <w:r><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="21"/></w:rPr><w:t>第1章 绪论</w:t></w:r>
          <w:r><w:tab/></w:r><w:r><w:t>1</w:t></w:r>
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
    with zipfile.ZipFile(template, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    toc_profile = profile.toc_style_profile

    assert toc_profile["title"] == "目录"
    assert toc_profile["title_profile"]["paragraph"]["alignment"] == "center"
    assert toc_profile["title_profile"]["run"]["size_half_points"] == 28
    assert toc_profile["entry_sample_count"] == 3
    assert toc_profile["entry_profiles"]["1"]["style_id"] == "TOC1"
    assert toc_profile["entry_profiles"]["2"]["style_id"] == "TOC2"
    assert toc_profile["entry_profiles"]["3"]["style_id"] == "TOC3"
    assert toc_profile["entry_profiles"]["1"]["paragraph"]["tabs"][1]["pos"] == 8692
    assert toc_profile["entry_profiles"]["1"]["run"]["size_half_points"] == 21
    assert toc_profile["entry_profiles"]["3"]["paragraph"]["indent"]["first_line"] == 560
    assert toc_profile["entry_profiles"]["2"]["run"].get("bold") is not True
    assert toc_profile["entry_profiles"]["2"]["run"].get("small_caps") is not True


def test_phase111_template_analyzer_extracts_r4_role_style_profiles(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "封面", None),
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

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    assert profile.abstract_style_profile["run"]["size_half_points"] == 28
    assert profile.keyword_style_profile["run"]["size_half_points"] == 28
    assert profile.body_style_profile["run"]["size_half_points"] == 24
    assert profile.heading_style_profile["heading_1"]["style_id"] == "1"
    assert profile.heading_style_profile["heading_2"]["style_id"] == "2"
    assert profile.heading_style_profile["heading_3"]["style_id"] == "3"
    assert profile.heading_style_profile["heading_2"]["run"]["size_half_points"] == 32
    assert profile.heading_style_profile["heading_3"]["run"]["size_half_points"] == 28
    assert profile.heading_style_profile["heading_2"]["text_policy"]["number_title_separator"] == "space"
    assert profile.heading_style_profile["heading_3"]["text_policy"]["number_title_separator"] == "none"


def test_phase111_template_analyzer_body_profile_ignores_front_matter_bold(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "封面长标题用于模拟加粗封面内容", "Normal"),
            ("p", "本人郑重声明这里是前置声明页内容", "Normal"),
            ("p", "摘  要", None),
            ("p", "模板摘要正文用于抽取摘要格式。", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "正文第一段用于抽取真实正文格式，应该保持小四且不加粗。", "Normal"),
            ("p", "第1章阐述系统研究背景、意义以及主要研究内容。", "Normal"),
            ("p", "正文第二段继续提供真实正文样本，不能被封面标题污染。", "Normal"),
            ("p", "第2章 关键技术介绍", "Heading1"),
            ("p", "第二章正文继续保持普通正文格式。", "Normal"),
            ("p", "参考文献", None),
            ("p", "[1] 示例文献.", None),
        ],
        normal_font_size_half_points=24,
    )
    _set_bold_for_paragraph_prefixes(template, ("封面长标题", "本人郑重声明"))

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    analysis = json.loads((tmp_path / "template_extracted" / "template_analysis.json").read_text(encoding="utf-8"))
    heading_examples = profile.heading_style_profile["heading_1"]["examples"]

    assert profile.body_style_profile["run"]["size_half_points"] == 24
    assert profile.body_style_profile["run"].get("bold") is not True
    assert all("封面长标题" not in item for item in profile.body_style_profile["examples"])
    assert all("本人郑重声明" not in item for item in profile.body_style_profile["examples"])
    assert all("阐述系统研究背景" not in item for item in heading_examples)
    assert any(
        block["role_hint"] == "body_text" and "阐述系统研究背景" in block.get("text_preview", "")
        for block in analysis["blocks"]
    )


def test_phase111_template_analyzer_body_indent_prefers_body_style_definition(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "封面", None),
            ("p", "摘  要", None),
            ("p", "模板摘要正文。", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "真实正文第一段应该按正文样式首行缩进。", "Normal"),
            ("p", "真实正文第二段带有异常直接缩进但不应覆盖样式定义。", "Normal"),
        ],
        normal_font_size_half_points=24,
        normal_first_line_indent=420,
    )
    _set_paragraph_direct_indent(template, "真实正文第二段", first_line="658", left="420")

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")

    assert profile.body_style_profile["style_id"] == "Normal"
    assert profile.body_style_profile["style"]["paragraph"]["indent"]["first_line"] == 420
    assert profile.body_style_profile["paragraph"]["indent"] == {"first_line": 420}


def test_phase111_template_analyzer_splits_reference_title_and_entry_profiles(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "封面", None),
            ("p", "摘  要", None),
            ("p", "模板摘要正文。", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "正文段落用于定位真实正文区域。", "Normal"),
            ("p", "参考文献", "Heading1"),
            ("p", "刘学玉. JAVA编程语言在计算机软件开发中的应用[J]. 电子技术与软件工程, 2022, (01): 57-60.", "ab"),
            ("p", "李正伟. 计算机软件JAVA编程特点及其技术运用研究[J]. 软件, 2021, 42 (03): 149-151.", "ab"),
        ],
        normal_font_size_half_points=24,
    )
    _add_reference_entry_style(template)

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    reference = profile.reference_style_profile

    assert reference["style_id"] == "Heading1"
    assert reference["title_profile"]["style_id"] == "Heading1"
    assert reference["title_profile"]["run"]["font_east_asia"] == "黑体"
    assert reference["entry_sample_count"] == 2
    assert reference["entry_profile"]["style_id"] == "ab"
    assert reference["entry_profile"]["run"]["font_east_asia"] == "宋体"
    assert reference["entry_profile"]["run"]["size_half_points"] == 24
    assert reference["entry_profile"]["run"].get("bold") is not True
    assert reference["entry_profile"]["paragraph"]["spacing"]["beforeAutospacing"] == 0
    assert reference["entry_profile"]["paragraph"]["spacing"]["afterAutospacing"] == 0
    assert reference["run"]["font_east_asia"] == "黑体"


def test_phase111_template_analyzer_extracts_table_caption_and_cell_profiles(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "封面", None),
            ("p", "摘  要", None),
            ("p", "模板摘要正文。", "Normal"),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "正文段落用于定位真实正文区域。", "Normal"),
            ("p", "表 1-1 指标说明", "a3"),
            ("table", "指标", None),
        ],
        normal_font_size_half_points=24,
    )
    _add_template_table_styles(template)

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    table = profile.table_style_profile

    assert table["caption_sample_count"] == 1
    assert table["caption_profile"]["style_id"] == "a3"
    assert table["caption_profile"]["paragraph"]["alignment"] == "center"
    assert table["caption_profile"]["run"]["font_east_asia"] == "宋体"
    assert table["caption_profile"]["run"]["size_half_points"] == 21
    assert table["table"]["style_id"] == "ae"
    assert table["table"]["alignment"] == "center"
    assert table["table"]["width"]["type"] == "auto"
    assert table["table"]["borders"]["top"]["sz"] == "8"
    assert table["table"]["borders"]["insideH"]["val"] == "none"
    assert table["table"]["row_height"]["val"] == "420"
    assert table["table"]["cell_margin"]["left"]["w"] == "0"
    assert table["table"]["column_widths"] == [2400]
    assert table["body_cell_profile"]["paragraph"]["alignment"] == "center"
    assert table["body_cell_profile"]["run"]["font_east_asia"] == "宋体"
    assert table["body_cell_profile"]["run"]["size_half_points"] == 21


def test_phase111_template_analyzer_uses_default_run_for_table_cells_without_direct_size(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "封面", None),
            ("p", "摘  要", None),
            ("p", "第1章 绪 论", "Heading1"),
            ("p", "表 1-1 指标说明", "a3"),
            ("table", "指标", None),
        ],
        normal_font_size_half_points=24,
    )
    _add_template_table_styles(template)
    _make_table_cells_inherit_default_run(template)

    profile = Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    body_run = profile.table_style_profile["body_cell_profile"]["run"]

    assert body_run["font_east_asia"] == "宋体"
    assert body_run["size_half_points"] == 24
    assert body_run["font_hint"] == "eastAsia"


def test_phase111_template_analyzer_rejects_false_chapter_sentences_and_heading_11():
    analyzer = Phase111TemplateAnalyzer()
    paragraph = etree.fromstring(
        f'<w:p xmlns:w="{W_NS}"><w:r><w:t>placeholder</w:t></w:r></w:p>'
    )

    assert analyzer._role_hint("第1章阐述系统研究背景、意义以及主要研究内容。", None, {}, paragraph) == "body_text"
    assert analyzer._role_hint("第1章 绪 论", None, {}, paragraph) == "chapter_heading_candidate"
    assert (
        analyzer._role_hint(
            "本人签名：                                     日期：",
            "11",
            {"name": "heading 11", "outline_level": None},
            paragraph,
        )
        == "body_text"
    )
