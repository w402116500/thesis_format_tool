from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from tools.core.global_format_scan import GLOBAL_FORMAT_SCAN_SCHEMA_VERSION, GlobalFormatScan, GlobalFormatScanner


def test_global_format_scanner_covers_styles_defaults_numbering_headers_and_direct_formatting(tmp_path: Path) -> None:
    docx = _create_global_format_fixture(tmp_path / "global-format.docx")
    out_json = tmp_path / "global_format_scan.json"

    scan = GlobalFormatScanner().scan(docx, out_json)
    data = scan.to_dict()

    assert out_json.exists()
    assert GlobalFormatScan.read_json(out_json).schema_version == GLOBAL_FORMAT_SCAN_SCHEMA_VERSION
    assert data["schema_version"] == GLOBAL_FORMAT_SCAN_SCHEMA_VERSION
    assert data["package_parts"]["has_styles"] is True
    assert data["package_parts"]["has_styles_with_effects"] is True
    assert data["package_parts"]["has_numbering"] is True
    assert data["package_parts"]["document_relationships"]["by_type"]["styles"] == 1
    assert data["style_definitions"]["Normal"]["default"] is True
    assert data["style_definitions"]["Heading1"]["based_on"] == "Normal"
    assert data["style_definitions"]["Emphasis"]["type"] == "character"
    assert data["style_definitions"]["GridTable"]["type"] == "table"
    assert data["document_defaults"]["present"] is True
    assert data["document_defaults"]["pPr"]["spacing"]["line"] == "360"
    assert data["latent_styles"]["count"] == 1
    assert data["coverage"]["styles_with_effects_count"] == 1

    assert data["used_styles"]["default_paragraph_style"] == "Normal"
    assert data["used_styles"]["paragraph"]["Normal"] >= 1
    assert data["used_styles"]["paragraph"]["Heading1"] >= 1
    assert data["used_styles"]["character"]["Emphasis"] == 1
    assert data["used_styles"]["table"]["GridTable"] == 1
    assert data["used_styles"]["numbering"]["numId:7:ilvl:0"] == 1
    assert data["used_styles"]["missing_style_references"] == []
    assert data["direct_formatting"]["paragraph_direct_format_counts"]["spacing"] >= 1
    assert data["direct_formatting"]["run_direct_format_counts"]["b"] == 1
    assert data["direct_formatting"]["run_direct_format_counts"]["color"] == 1
    assert data["table_formatting"]["direct_table_format_counts"]["tblBorders"] == 1
    assert data["table_formatting"]["direct_table_format_counts"]["tcPr.tcW"] == 1
    assert data["numbering_definitions"]["present"] is True
    assert data["numbering_definitions"]["paragraph_styles"]["ListParagraph"] == 1
    assert data["numbering_definitions"]["number_formats"]["decimal"] == 1
    assert data["section_properties"]["section_count"] == 1
    assert data["section_properties"]["section_property_counts"]["pgMar"] == 1
    assert data["header_footer"]["part_count"] == 1
    assert data["header_footer"]["parts"]["word/header1.xml"]["paragraph_styles"]["Heading1"] == 1
    assert data["coverage"]["defined_style_type_counts"]["paragraph"] == 3
    assert data["coverage"]["used_style_count"] >= 4
    assert data["coverage"]["numbering_usage_count"] == 1
    assert data["coverage"]["header_footer_part_count"] == 1

    serialized = json.dumps(data, ensure_ascii=False)
    assert "<w:" not in serialized
    assert "Visible body text" not in serialized
    assert "Header text" not in serialized


def test_global_format_scanner_reports_missing_style_references(tmp_path: Path) -> None:
    docx = _create_global_format_fixture(tmp_path / "missing-style.docx", missing_style=True)

    data = GlobalFormatScanner().scan(docx).to_dict()

    assert data["coverage"]["missing_style_reference_count"] == 1
    assert data["used_styles"]["missing_style_references"] == ["MissingStyle"]


def _create_global_format_fixture(path: Path, *, missing_style: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    p_style = "MissingStyle" if missing_style else "Heading1"
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/stylesWithEffects.xml" ContentType="application/vnd.ms-word.stylesWithEffects+xml"/>
  <Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>
  <Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>
</Types>
""",
        "_rels/.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
""",
        "word/_rels/document.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rIdEffects" Type="http://schemas.microsoft.com/office/2011/relationships/stylesWithEffects" Target="stylesWithEffects.xml"/>
  <Relationship Id="rIdNumbering" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>
  <Relationship Id="rIdHeader1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:pPrDefault><w:pPr><w:spacing w:line="360" w:lineRule="auto"/></w:pPr></w:pPrDefault>
    <w:rPrDefault><w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:rPrDefault>
  </w:docDefaults>
  <w:latentStyles w:defLockedState="0" w:defUIPriority="99">
    <w:lsdException w:name="heading 1" w:qFormat="1"/>
  </w:latentStyles>
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:pPr><w:spacing w:line="360" w:lineRule="auto"/><w:ind w:firstLine="420"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
    <w:pPr><w:outlineLvl w:val="0"/><w:jc w:val="center"/></w:pPr>
    <w:rPr><w:b/><w:sz w:val="32"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="ListParagraph">
    <w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/>
  </w:style>
  <w:style w:type="character" w:styleId="Emphasis">
    <w:name w:val="Emphasis"/><w:rPr><w:i/><w:color w:val="FF0000"/></w:rPr>
  </w:style>
  <w:style w:type="table" w:styleId="GridTable">
    <w:name w:val="Grid Table"/><w:tblPr><w:tblBorders><w:top w:val="single"/></w:tblBorders></w:tblPr>
  </w:style>
</w:styles>
""",
        "word/stylesWithEffects.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1 effects"/></w:style>
</w:styles>
""",
        "word/numbering.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:abstractNum w:abstractNumId="0">
    <w:lvl w:ilvl="0"><w:pStyle w:val="ListParagraph"/><w:numFmt w:val="decimal"/></w:lvl>
  </w:abstractNum>
  <w:num w:numId="7"><w:abstractNumId w:val="0"/></w:num>
</w:numbering>
""",
        "word/header1.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Header text</w:t></w:r></w:p>
</w:hdr>
""",
        "word/document.xml": f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="{p_style}"/><w:spacing w:before="120"/></w:pPr><w:r><w:t>Visible body text</w:t></w:r></w:p>
    <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="7"/></w:numPr></w:pPr><w:hyperlink r:id="rIdHyperlink"><w:r><w:rPr><w:rStyle w:val="Emphasis"/><w:b/><w:color w:val="00FF00"/></w:rPr><w:t>Nested run text</w:t></w:r></w:hyperlink></w:p>
    <w:p><w:r><w:t>Fallback normal paragraph</w:t></w:r></w:p>
    <w:tbl>
      <w:tblPr><w:tblStyle w:val="GridTable"/><w:tblBorders><w:top w:val="single"/></w:tblBorders></w:tblPr>
      <w:tr><w:tc><w:tcPr><w:tcW w:w="2400" w:type="dxa"/></w:tcPr><w:p><w:r><w:t>Cell text</w:t></w:r></w:p></w:tc></w:tr>
    </w:tbl>
    <w:sectPr><w:headerReference w:type="default" r:id="rIdHeader1"/><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>
  </w:body>
</w:document>
""",
    }
    with ZipFile(path, "w", ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path
