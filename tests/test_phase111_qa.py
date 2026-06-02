import base64
import json
import re
import zipfile
from pathlib import Path

from lxml import etree

from tests.fixtures.docx_factory import create_minimal_docx
from tests.test_phase111_renderer import _write_equation_asset
from tools.phase111 import (
    PHASE111_REPAIR_EXECUTION_SCHEMA_VERSION,
    PHASE111_STRUCTURAL_QA_SCHEMA_VERSION,
    Phase111Manifest,
    Phase111RepairExecutor,
    Phase111RepairPlan,
    Phase111Renderer,
    Phase111StructuralQaChecker,
    Phase111TemplateAnalyzer,
    RepairAction,
    create_sample_markdown_package,
)
from tests.test_phase111_field_refresher import _render_phase111_docx

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
NS = {"w": W_NS, "m": M_NS}


def test_phase111_structural_qa_passes_rendered_docx_with_field_result(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)
    field_result = {
        "schema_version": "phase111_field_refresh_result.v1",
        "summary": {
            "toc_field_present": True,
            "dirty_field_present": True,
            "update_fields_on_open": True,
        },
    }
    field_path = tmp_path / "field_refresh_result.json"
    field_path.write_text(json.dumps(field_result), encoding="utf-8")

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=formatted,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        field_refresh_result_json=field_path,
        out_json=tmp_path / "structural_qa.json",
    )

    assert result["schema_version"] == PHASE111_STRUCTURAL_QA_SCHEMA_VERSION
    assert result["status"] == "PASS"
    assert result["summary"]["toc_field_present"] is True
    assert result["summary"]["toc_static_pageref_count"] >= 1
    assert result["summary"]["toc_bookmark_target_count"] >= result["summary"]["toc_static_pageref_count"]
    assert result["summary"]["front_slot_boundary_pass"] is True
    assert result["summary"]["front_slot_roles_rendered"] == ["cover", "abstract_cn", "body"]
    assert result["evidence"]["front_slots"]["boundary_pass"] is True
    assert result["summary"]["update_fields_on_open"] is True
    assert result["summary"]["heading_count"] >= 1
    assert (tmp_path / "structural_qa.json").is_file()


def test_phase111_structural_qa_detects_front_slot_boundary_order_break(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)
    broken = tmp_path / "front_slot_boundary_broken.docx"
    _copy_docx_without_abstract_page_break_before(formatted, broken)

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
    )

    assert result["status"] == "FAIL"
    assert result["summary"]["front_slot_boundary_pass"] is False
    assert any(issue["code"] == "front_slot_boundary_order_invalid" for issue in result["issues"])


def test_phase111_structural_qa_detects_missing_toc_field(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)
    broken = tmp_path / "broken.docx"
    _copy_docx_without_toc_instr(formatted, broken)

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
    )

    assert result["status"] == "FAIL"
    assert any(issue["code"] == "toc_field_missing" for issue in result["issues"])


def test_phase111_structural_qa_blocks_forbidden_visible_text(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)
    broken = tmp_path / "forbidden.docx"
    _copy_docx_with_extra_visible_text(formatted, broken, "目录将在打开文档或导出 PDF 时自动更新")

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
    )

    assert result["status"] == "FAIL"
    assert any(issue["code"] == "forbidden_output_text" for issue in result["issues"])


def test_phase111_structural_qa_detects_unresolved_header_footer_reference(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)
    broken = tmp_path / "broken_section_ref.docx"
    _copy_docx_without_header_footer_rels(formatted, broken)

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
    )

    assert result["status"] == "FAIL"
    assert any(issue["code"] == "section_reference_unresolved" for issue in result["issues"])




def test_phase111_structural_qa_detects_missing_chapter_page_boundary(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)
    broken = tmp_path / "chapter_boundary_broken.docx"
    _copy_docx_without_first_chapter_section_break(formatted, broken)

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
    )

    assert result["status"] == "FAIL"
    assert any(issue["code"] == "first_chapter_section_boundary_missing" for issue in result["issues"])


def test_phase111_structural_qa_warns_when_static_toc_fallback_missing(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)
    broken = tmp_path / "toc_static_missing.docx"
    _copy_docx_without_static_toc_entries(formatted, broken)

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
    )

    assert result["status"] == "WARN"
    assert any(issue["code"] == "toc_static_fallback_missing" for issue in result["issues"])


def test_phase111_structural_qa_detects_toc_pageref_bookmark_mismatch(tmp_path: Path):
    formatted = _render_phase111_docx(tmp_path)
    broken = tmp_path / "toc_bookmark_broken.docx"
    _copy_docx_without_phase111_toc_bookmarks(formatted, broken)

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
    )

    assert result["status"] == "FAIL"
    assert any(issue["code"] == "toc_pageref_bookmark_missing" for issue in result["issues"])


def test_phase111_structural_qa_warns_stale_toc_pageref_visible_results_by_default(tmp_path: Path):
    formatted = _render_phase111_object_docx(tmp_path)

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=formatted,
    )

    assert result["status"] == "WARN"
    assert result["summary"]["toc_static_pageref_count"] >= 3
    assert result["evidence"]["docx"]["toc_pageref_all_visible_pages_are_one"] is True
    issue = next(issue for issue in result["issues"] if issue["code"] == "toc_pageref_visible_results_stale")
    assert issue["severity"] == "warning"


def test_phase111_structural_qa_detects_object_render_counts_below_package_indexes(tmp_path: Path):
    formatted = _render_phase111_object_docx(tmp_path)
    _materialize_toc_pages_for_test(formatted, {"Phase111TocTarget001": "1", "Phase111TocTarget002": "2", "Phase111TocTarget003": "9"})
    initial = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=formatted,
    )
    assert initial["status"] == "PASS"
    assert initial["summary"]["rendered_source_table_count"] == 1
    assert initial["summary"]["rendered_source_image_count"] == 1
    assert initial["summary"]["rendered_equation_count"] == 1
    assert initial["summary"]["equation_placeholder_count"] == 0
    assert initial["summary"]["reference_item_count"] == 1
    assert initial["summary"]["reference_bookmark_count"] == 1
    assert initial["summary"]["inline_citation_ref_field_count"] == 1
    assert initial["summary"]["inline_citation_superscript_count"] == 1

    broken = tmp_path / "object_counts_broken.docx"
    _copy_docx_with_source_objects_removed(formatted, broken)

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
    )

    assert result["status"] == "FAIL"
    codes = {issue["code"] for issue in result["issues"]}
    assert "table_render_count_below_index" in codes
    assert "image_render_count_below_index" in codes
    assert "equation_render_count_below_index" in codes
    assert "reference_count_below_index" in codes


def test_phase111_structural_qa_blocks_missing_reference_bookmarks_and_citation_fields(tmp_path: Path):
    formatted = _render_phase111_object_docx(tmp_path)
    _materialize_toc_pages_for_test(formatted, {"Phase111TocTarget001": "1", "Phase111TocTarget002": "2", "Phase111TocTarget003": "9"})
    broken = tmp_path / "reference_chain_broken.docx"
    _copy_docx_without_reference_bookmarks_and_citation_fields(formatted, broken)

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
    )

    assert result["status"] == "FAIL"
    codes = {issue["code"] for issue in result["issues"]}
    assert "reference_bookmark_count_below_index" in codes
    assert "inline_citation_ref_field_count_below_index" in codes
    assert "inline_citation_superscript_count_below_index" in codes


def test_phase111_structural_qa_detects_missing_figure_caption_rendering(tmp_path: Path):
    formatted = _render_phase111_object_docx(tmp_path)
    _materialize_toc_pages_for_test(formatted, {"Phase111TocTarget001": "1", "Phase111TocTarget002": "2", "Phase111TocTarget003": "9"})
    broken = tmp_path / "figure_caption_broken.docx"
    _copy_docx_without_text(formatted, broken, "图 1-1 示例图")

    result = Phase111StructuralQaChecker().check(
        package_dir=tmp_path / "normalized_md",
        formatted_docx=broken,
    )

    assert result["status"] == "FAIL"
    assert any(issue["code"] == "figure_caption_render_count_below_index" for issue in result["issues"])


def test_phase111_repair_executor_applies_allowed_manifest_repair(tmp_path: Path):
    package = create_sample_markdown_package(tmp_path / "normalized_md")
    plan = Phase111RepairPlan(
        repairs=[
            RepairAction(
                issue="章节未分页",
                target="pagination_policy.between_chapters",
                action="set",
                value="page_break",
                severity="blocking",
            ),
            RepairAction(
                issue="表格边框",
                target="table_policy.default_border_model",
                action="set",
                value="three_line_table",
            ),
        ]
    )
    plan_path = plan.write_json(tmp_path / "repair_plan.json")

    result = Phase111RepairExecutor().apply(
        repair_plan_json=plan_path,
        package_dir=package,
        out_json=tmp_path / "repair_execution.json",
    )
    manifest = Phase111Manifest.read_json(package / "manifest.json")

    assert result["schema_version"] == PHASE111_REPAIR_EXECUTION_SCHEMA_VERSION
    assert result["status"] == "PASS"
    assert result["summary"]["applied_count"] == 2
    assert manifest.pagination_policy.between_chapters == "page_break"
    assert manifest.table_policy.default_border_model == "three_line_table"
    assert (tmp_path / "repair_execution.json").is_file()


def test_phase111_repair_loop_maps_front_slot_boundary_issues(tmp_path: Path):
    from tools.phase111.pipeline import _deterministic_repair_plan

    package = create_sample_markdown_package(tmp_path / "normalized_md")
    structural_qa = {
        "issues": [
            {
                "severity": "blocking",
                "code": "front_slot_render_missing",
                "message": "missing expected front slot",
                "repairable": True,
                "suggested_target": "section_policy.front_slots",
            },
            {
                "severity": "blocking",
                "code": "front_slot_boundary_order_invalid",
                "message": "front slot boundary invalid",
                "repairable": True,
                "suggested_target": "pagination_policy.front_matter",
            },
        ]
    }

    plan = _deterministic_repair_plan(1, structural_qa, {"issues": []})
    plan_path = plan.write_json(tmp_path / "front_slot_repair_plan.json")
    result = Phase111RepairExecutor().apply(
        repair_plan_json=plan_path,
        package_dir=package,
        out_json=tmp_path / "front_slot_repair_execution.json",
    )
    manifest = Phase111Manifest.read_json(package / "manifest.json")

    assert [repair.target for repair in plan.repairs] == [
        "section_policy.front_slots",
        "pagination_policy.front_matter",
    ]
    assert result["status"] == "PASS"
    assert result["summary"]["applied_count"] == 2
    assert manifest.section_policy.front_slots["render_expected_roles"] is True
    assert manifest.section_policy.front_slots["boundary_policy"] == "page_or_section_break_between_slots"
    assert manifest.pagination_policy.front_matter == "page_break"


def test_phase111_repair_executor_blocks_content_repair(tmp_path: Path):
    package = create_sample_markdown_package(tmp_path / "normalized_md")
    plan = Phase111RepairPlan(
        repairs=[
            RepairAction(
                issue="改标题内容",
                target="title_text.english",
                action="set",
                value="Design and Implementation of ...",
            )
        ]
    )
    plan_path = plan.write_json(tmp_path / "repair_plan.json")

    result = Phase111RepairExecutor().apply(repair_plan_json=plan_path, package_dir=package)

    assert result["status"] == "FAIL"
    assert result["summary"]["validation_issue_count"] >= 1
    assert result["summary"]["applied_count"] == 0


def _render_phase111_object_docx(tmp_path: Path) -> Path:
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        body_items=[("p", "模板封面", None), ("p", "摘  要", None), ("p", "第1章 绪论", "Heading1")],
    )
    Phase111TemplateAnalyzer().analyze(template, tmp_path / "template_extracted")
    package = tmp_path / "normalized_md"
    (package / "assets" / "images").mkdir(parents=True)
    (package / "assets" / "equations").mkdir(parents=True)
    (package / "assets" / "images" / "img_001.png").write_bytes(TINY_PNG)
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
        "# 第1章 绪论\n\n## 1.1 研究背景\n\n正文[1]。\n\n[[TABLE:table_001]]\n\n![fig_001](assets/images/img_001.png)\n\n图 1-1 示例图\n\n[[EQUATION:eq_001]]\n",
        encoding="utf-8",
    )
    (package / "REFERENCES.md").write_text("# 参考文献\n\n[1] 张三. 示例文献.\n", encoding="utf-8")
    (package / "table_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_table_index.v1",
                "tables": [{"id": "table_001", "rows": [["指标", "结果"], ["A", "通过"]]}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "figure_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_figure_index.v1",
                "figures": [{"id": "fig_001", "path": "assets/images/img_001.png", "caption": "图 1-1 示例图"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "reference_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_reference_index.v1",
                "references": [{"id": "ref_1", "number": 1, "raw_text": "[1] 张三. 示例文献.", "source": "REFERENCES.md"}],
                "inline_citations": [{"number": 1, "text": "[1]", "file": "01-绪论.md"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "equation_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_equation_index.v1",
                "equations": [
                    {
                        "id": "eq_001",
                        "text": "E=mc^2",
                        "source_type": "omml_xml",
                        "path": "assets/equations/eq_001.xml",
                        "render": "omml",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "structure_index.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_structure_index.v1",
                "status": "PASS",
                "source": "test_fixture",
                "sections": [
                    {"path": "00-摘要.md", "order": 1, "section_type": "abstract_cn", "title": "摘  要", "heading_count": 1},
                    {"path": "00-Abstract.md", "order": 2, "section_type": "abstract_en", "title": "Abstract", "heading_count": 1},
                    {"path": "01-绪论.md", "order": 3, "section_type": "chapter", "title": "第1章 绪论", "heading_count": 2},
                    {"path": "REFERENCES.md", "order": 4, "section_type": "references", "title": "参考文献", "heading_count": 1},
                ],
                "heading_tree": [
                    {"path": "00-摘要.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "摘  要", "section_type": "abstract_cn"},
                    {"path": "00-Abstract.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "Abstract", "section_type": "abstract_en"},
                    {"path": "01-绪论.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "第1章 绪论", "section_type": "chapter"},
                    {"path": "01-绪论.md", "line": 3, "markdown_level": 2, "semantic_level": 2, "text": "1.1 研究背景", "section_type": "chapter"},
                    {"path": "REFERENCES.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "参考文献", "section_type": "references"},
                ],
                "summary": {"section_count": 4, "heading_count": 5, "chapter_count": 1, "reference_recorded": True},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (package / "content_lock_report.json").write_text(
        json.dumps(
            {
                "schema_version": "phase111_content_lock_report.v1",
                "status": "PASS",
                "mode": "test_fixture",
                "ai_status": "SKIP",
                "checked_files": 4,
                "issues": [],
                "summary": {"blocking_count": 0, "checked_files": 4, "content_edit": "forbidden"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    Phase111Renderer().render(
        package_dir=package,
        template_profile_json=tmp_path / "template_extracted" / "template_profile.json",
        output_docx=tmp_path / "render_round_1" / "formatted.docx",
    )
    return tmp_path / "render_round_1" / "formatted.docx"


def _copy_docx_without_toc_instr(source: Path, target: Path) -> None:
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    entries["word/document.xml"] = entries["word/document.xml"].replace(b" TOC ", b" TOX ")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _copy_docx_without_abstract_page_break_before(source: Path, target: Path) -> None:
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries["word/document.xml"])
    body = root.find(".//w:body", namespaces=NS)
    assert body is not None
    for paragraph in body.xpath("./w:p[translate(normalize-space(string(.)), ' ', '')='摘要']", namespaces=NS):
        for node in list(paragraph.xpath("./w:pPr/w:pageBreakBefore", namespaces=NS)):
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
        break
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _copy_docx_with_extra_visible_text(source: Path, target: Path, text: str) -> None:
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    marker = b"</w:body>"
    paragraph = (
        '<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:r><w:t>{text}</w:t></w:r>"
        "</w:p>"
    ).encode("utf-8")
    entries["word/document.xml"] = entries["word/document.xml"].replace(marker, paragraph + marker)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _copy_docx_without_text(source: Path, target: Path, text: str) -> None:
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries["word/document.xml"])
    for para in list(root.xpath(".//w:p", namespaces=NS)):
        para_text = "".join(para.xpath(".//w:t/text()", namespaces=NS)).strip()
        if para_text == text:
            parent = para.getparent()
            if parent is not None:
                parent.remove(para)
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _copy_docx_without_header_footer_rels(source: Path, target: Path) -> None:
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    marker = b"<w:pgSz"
    section_refs = (
        b'<w:headerReference w:type="default" r:id="rIdMissingHeader"/>'
        b'<w:footerReference w:type="default" r:id="rIdMissingFooter"/>'
    )
    entries["word/document.xml"] = entries["word/document.xml"].replace(marker, section_refs + marker, 1)
    rels = entries["word/_rels/document.xml.rels"].decode("utf-8")
    rels = "\n".join(line for line in rels.splitlines() if "/header" not in line and "/footer" not in line)
    entries["word/_rels/document.xml.rels"] = rels.encode("utf-8")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _copy_docx_without_first_chapter_section_break(source: Path, target: Path) -> None:
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    # Remove paragraph-level section breaks. This collapses TOC/body boundary.
    xml = entries["word/document.xml"].decode("utf-8")
    xml = re.sub(r"<w:sectPr[\s\S]*?</w:sectPr>", "", xml, count=1)
    entries["word/document.xml"] = xml.encode("utf-8")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _copy_docx_without_static_toc_entries(source: Path, target: Path) -> None:
    from lxml import etree

    W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    NS = {"w": W_NS}
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries["word/document.xml"])
    body = root.find(".//w:body", namespaces=NS)
    assert body is not None
    children = list(body)
    toc_seen = False
    to_remove = []
    for child in children:
        if etree.QName(child).localname != "p":
            continue
        text = "".join(child.xpath(".//w:t/text()", namespaces=NS)).strip()
        has_instr = bool(child.xpath(".//w:instrText", namespaces=NS))
        has_section = bool(child.xpath("./w:pPr/w:sectPr", namespaces=NS))
        if text.replace(" ", "") == "目录":
            toc_seen = True
            continue
        if toc_seen and has_section:
            break
        has_pageref = bool(child.xpath(".//w:instrText[contains(., 'PAGEREF Phase111TocTarget')]", namespaces=NS))
        if toc_seen and text and (not has_instr or has_pageref):
            to_remove.append(child)
    for child in to_remove:
        body.remove(child)
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _copy_docx_without_phase111_toc_bookmarks(source: Path, target: Path) -> None:
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries["word/document.xml"])
    for node in list(root.xpath(".//w:bookmarkStart[starts-with(@w:name, 'Phase111TocTarget')] | .//w:bookmarkEnd[number(@w:id) >= 111001]", namespaces=NS)):
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _materialize_toc_pages_for_test(source: Path, updates: dict[str, str]) -> None:
    from tools.phase111.field_refresher import TocPageResultMaterializer

    materializer = TocPageResultMaterializer()
    materializer._rewrite_docx_pageref_results(source, updates)


def _copy_docx_without_reference_bookmarks_and_citation_fields(source: Path, target: Path) -> None:
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries["word/document.xml"])
    for node in list(root.xpath(".//w:bookmarkStart[starts-with(@w:name, 'Phase111Ref')] | .//w:bookmarkEnd[number(@w:id) >= 112001]", namespaces=NS)):
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
    for paragraph in root.xpath(".//w:p[.//w:instrText[contains(., 'REF Phase111Ref')]]", namespaces=NS):
        runs = list(paragraph.xpath("./w:r", namespaces=NS))
        for run in runs:
            has_field = bool(run.xpath(".//w:fldChar | .//w:instrText", namespaces=NS))
            is_superscript = bool(run.xpath("./w:rPr/w:vertAlign[@w:val='superscript']", namespaces=NS))
            if has_field or is_superscript:
                paragraph.remove(run)
        paragraph.append(etree.fromstring(f'<w:r xmlns:w="{W_NS}"><w:t>[1]</w:t></w:r>'))
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


def _copy_docx_with_source_objects_removed(source: Path, target: Path) -> None:
    with zipfile.ZipFile(source, "r") as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    root = etree.fromstring(entries["word/document.xml"])
    body = root.find(".//w:body", namespaces={"w": W_NS})
    assert body is not None
    for node in list(root.xpath(".//w:tbl[w:tblPr/w:tblCaption[starts-with(@w:val, 'phase111:table:')]]", namespaces=NS)):
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
    for para in list(root.xpath(".//w:p[.//w:drawing]", namespaces=NS)):
        parent = para.getparent()
        if parent is not None:
            parent.remove(para)
    for para in list(root.xpath(".//w:p", namespaces=NS)):
        text = "".join(para.xpath(".//w:t/text()", namespaces=NS)).strip()
        if para.xpath(".//m:oMath", namespaces=NS) or re.match(r"^\[\d+\]", text):
            parent = para.getparent()
            if parent is not None:
                parent.remove(para)
    entries["word/document.xml"] = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
