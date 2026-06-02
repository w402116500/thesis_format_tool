"""Privacy-safe DOCX sample factory for local QA tools.

The helpers generate tiny synthetic Office packages for visible desktop QA and
automated smoke tests.  They intentionally avoid real thesis text, prompts,
API keys, and raw user OOXML.
"""

from __future__ import annotations

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


DEFAULT_MARGINS = {
    "top": 1440,
    "right": 1440,
    "bottom": 1440,
    "left": 1440,
    "header": 720,
    "footer": 720,
    "gutter": 0,
}


def create_minimal_docx(
    path: str | Path,
    text: str = "Synthetic thesis sample",
    *,
    include_heading_styles: bool = False,
    paragraphs: list[tuple[str, str | None]] | None = None,
    page_size: tuple[int, int] = (11906, 16838),
    margins: dict[str, int] | None = None,
    normal_font_size_half_points: int = 24,
    normal_first_line_indent: int = 480,
    normal_line_spacing: str = "360",
    body_items: list[tuple[str, str, str | None]] | None = None,
    header_text: str | None = None,
    footer_text: str | None = None,
    include_toc_field: bool = False,
    include_tracked_changes: bool = False,
) -> Path:
    """Create a tiny valid-enough DOCX package for local QA samples."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    escaped = _escape_xml(text)
    heading_styles = ""
    heading_paragraph = ""
    if include_heading_styles:
        heading_styles = """
  <w:style w:type=\"paragraph\" w:styleId=\"Heading1\">
    <w:name w:val=\"heading 1\"/>
    <w:basedOn w:val=\"Normal\"/>
    <w:next w:val=\"Normal\"/>
    <w:pPr><w:outlineLvl w:val=\"0\"/><w:jc w:val=\"center\"/></w:pPr>
    <w:rPr><w:rFonts w:ascii=\"Times New Roman\" w:eastAsia=\"黑体\"/><w:b/><w:sz w:val=\"32\"/></w:rPr>
  </w:style>
  <w:style w:type=\"paragraph\" w:styleId=\"Heading2\">
    <w:name w:val=\"heading 2\"/>
    <w:basedOn w:val=\"Normal\"/>
    <w:next w:val=\"Normal\"/>
    <w:pPr><w:outlineLvl w:val=\"1\"/></w:pPr>
    <w:rPr><w:rFonts w:ascii=\"Times New Roman\" w:eastAsia=\"黑体\"/><w:b/><w:sz w:val=\"28\"/></w:rPr>
  </w:style>
"""
        heading_paragraph = """
    <w:p><w:pPr><w:pStyle w:val=\"Heading1\"/></w:pPr><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
"""
    if body_items is not None:
        parts = []
        for item in body_items:
            kind = item[0]
            value = item[1] if len(item) > 1 else ""
            style_id = item[2] if len(item) > 2 else None
            if kind == "p":
                parts.append(_paragraph_xml(value, style_id))
            elif kind == "figure":
                parts.append('    <w:p><w:r><w:drawing/></w:r></w:p>')
            elif kind == "table":
                escaped_cell = _escape_xml(value)
                parts.append(
                    f"""    <w:tbl>
      <w:tr><w:tc><w:p><w:r><w:t>{escaped_cell}</w:t></w:r></w:p></w:tc></w:tr>
    </w:tbl>"""
                )
            elif kind == "equation":
                escaped_equation = _escape_xml(value or "x=1")
                parts.append(
                    f"""    <w:p><w:r><m:oMath xmlns:m=\"http://schemas.openxmlformats.org/officeDocument/2006/math\"><m:r><m:t>{escaped_equation}</m:t></m:r></m:oMath></w:r></w:p>"""
                )
            elif kind == "page_break":
                parts.append('    <w:p><w:r><w:br w:type="page"/></w:r></w:p>')
            elif kind == "toc":
                parts.append(_toc_field_xml(value or "目录"))
            elif kind == "tracked_insert":
                parts.append(_tracked_insert_xml(value or "修订插入文本", style_id))
            else:
                raise ValueError(f"unsupported body item kind: {kind}")
        body_xml = "\n".join(parts)
    elif paragraphs is None:
        body_xml = f"""
{heading_paragraph}
    <w:p><w:r><w:t>{escaped}</w:t></w:r></w:p>
"""
    else:
        body_xml = "\n".join(_paragraph_xml(para_text, style_id) for para_text, style_id in paragraphs)
    if include_toc_field:
        body_xml = _toc_field_xml("目录") + "\n" + body_xml
    if include_tracked_changes:
        body_xml += "\n" + _tracked_insert_xml("修订痕迹段落", None)

    margins = {**DEFAULT_MARGINS, **(margins or {})}
    width, height = page_size
    relationship_entries = [
        '  <Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    ]
    content_type_overrides = [
        '  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>',
        '  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>',
    ]
    section_refs = ""
    extra_parts: dict[str, str] = {}
    if header_text is not None:
        relationship_entries.append(
            '  <Relationship Id="rIdHeader1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>'
        )
        content_type_overrides.append(
            '  <Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
        )
        section_refs += '\n      <w:headerReference w:type="default" r:id="rIdHeader1"/>'
        extra_parts["word/header1.xml"] = _header_footer_xml(header_text, "hdr")
    if footer_text is not None:
        relationship_entries.append(
            '  <Relationship Id="rIdFooter1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>'
        )
        content_type_overrides.append(
            '  <Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
        )
        section_refs += '\n      <w:footerReference w:type="default" r:id="rIdFooter1"/>'
        extra_parts["word/footer1.xml"] = _header_footer_xml(footer_text, "ftr")

    files = {
        "[Content_Types].xml": """<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>
<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\">
  <Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/>
  <Default Extension=\"xml\" ContentType=\"application/xml\"/>
{overrides}
</Types>
""".format(overrides="\n".join(content_type_overrides)),
        "_rels/.rels": """<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>
<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">
  <Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"word/document.xml\"/>
</Relationships>
""",
        "word/_rels/document.xml.rels": """<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>
<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">
{relationships}
</Relationships>
""".format(relationships="\n".join(relationship_entries)),
        "word/styles.xml": f"""<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>
<w:styles xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\">
  <w:style w:type=\"paragraph\" w:default=\"1\" w:styleId=\"Normal\">
    <w:name w:val=\"Normal\"/>
    <w:pPr><w:spacing w:line=\"{normal_line_spacing}\" w:lineRule=\"auto\"/><w:ind w:firstLine=\"{normal_first_line_indent}\"/></w:pPr>
    <w:rPr><w:rFonts w:ascii=\"Times New Roman\" w:eastAsia=\"宋体\"/><w:sz w:val=\"{normal_font_size_half_points}\"/></w:rPr>
  </w:style>
{heading_styles}
</w:styles>
""",
        "word/document.xml": f"""<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>
<w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\" xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\">
  <w:body>
{body_xml}
    <w:sectPr>
{section_refs}
      <w:pgSz w:w=\"{width}\" w:h=\"{height}\"/>
      <w:pgMar w:top=\"{margins.get('top', 1440)}\" w:right=\"{margins.get('right', 1440)}\" w:bottom=\"{margins.get('bottom', 1440)}\" w:left=\"{margins.get('left', 1440)}\" w:header=\"{margins.get('header', 720)}\" w:footer=\"{margins.get('footer', 720)}\" w:gutter=\"{margins.get('gutter', 0)}\"/>
    </w:sectPr>
  </w:body>
</w:document>
""",
    }
    files.update(extra_parts)
    with ZipFile(path, "w", ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def create_complex_thesis_docx(path: str | Path, *, body_paragraph_count: int = 80) -> Path:
    """Create a larger mixed-structure synthetic thesis fixture."""

    body_items: list[tuple[str, str, str | None]] = [
        ("toc", "目录", None),
        ("p", "摘要", None),
        ("p", "本文围绕论文格式自动检查与修订展开研究，覆盖模板解析、结构识别和人工评审流程。", "Normal"),
        ("p", "Abstract", None),
        ("p", "This synthetic thesis describes a local-first document formatting workflow.", "Normal"),
        ("page_break", "", None),
        ("p", "第1章 绪论", "Normal"),
        ("p", "1.1 研究背景", "Heading2"),
    ]
    for index in range(body_paragraph_count):
        body_items.append(
            (
                "p",
                f"这是第 {index + 1} 个正文段落，用于模拟较长论文中的连续正文、样式漂移和报告定位能力。",
                "Normal" if index % 3 else None,
            )
        )
    body_items.extend(
        [
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
            ("table", "指标\t结果", None),
            ("p", "表 1-1 实验结果", None),
            ("equation", "E=mc^2", None),
            ("tracked_insert", "这是一段带修订痕迹的新增说明。", "Normal"),
            ("p", "第2章 方法", "Heading1"),
            ("p", "2.1 系统设计", "Normal"),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 论文格式处理示例.", None),
            ("p", "[2] Li. Document formatting workflow.", None),
        ]
    )
    return create_minimal_docx(
        path,
        include_heading_styles=True,
        body_items=body_items,
        header_text="学校论文页眉",
        footer_text="第 1 页",
    )


def create_corrupted_docx(path: str | Path) -> Path:
    """Create an invalid DOCX-like file for failure-path tests."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not a valid zip-based docx")
    return path


def _escape_xml(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _paragraph_xml(text: str, style_id: str | None = None) -> str:
    escaped_para = _escape_xml(text)
    if style_id:
        return f'    <w:p><w:pPr><w:pStyle w:val="{style_id}"/></w:pPr><w:r><w:t>{escaped_para}</w:t></w:r></w:p>'
    return f"    <w:p><w:r><w:t>{escaped_para}</w:t></w:r></w:p>"


def _toc_field_xml(title: str) -> str:
    escaped_title = _escape_xml(title)
    return f"""    <w:p><w:r><w:t>{escaped_title}</w:t></w:r></w:p>
    <w:p>
      <w:r><w:fldChar w:fldCharType="begin"/></w:r>
      <w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" \\h \\z \\u </w:instrText></w:r>
      <w:r><w:fldChar w:fldCharType="separate"/></w:r>
      <w:r><w:t>第1章 绪论\t1</w:t></w:r>
      <w:r><w:fldChar w:fldCharType="end"/></w:r>
    </w:p>"""


def _tracked_insert_xml(text: str, style_id: str | None = None) -> str:
    escaped_text = _escape_xml(text)
    style_xml = f'<w:pPr><w:pStyle w:val="{style_id}"/></w:pPr>' if style_id else ""
    return f"""    <w:p>{style_xml}<w:ins w:id="1" w:author="QA" w:date="2026-05-27T00:00:00Z"><w:r><w:t>{escaped_text}</w:t></w:r></w:ins></w:p>"""


def _header_footer_xml(text: str, tag: str) -> str:
    escaped = _escape_xml(text)
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:{tag} xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:p><w:r><w:t>{escaped}</w:t></w:r></w:p>
</w:{tag}>
"""
