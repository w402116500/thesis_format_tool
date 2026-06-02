import json
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from tests.fixtures.docx_factory import create_minimal_docx
from tools.rebuild import (
    RENDER_PLAN_SCHEMA_VERSION,
    REBUILD_RESULT_SCHEMA_VERSION,
    TEMPLATE_SKELETON_MAP_SCHEMA_VERSION,
    TEMPLATE_PARITY_REPORT_SCHEMA_VERSION,
    OpenXmlInventoryScanner,
    RenderPlan,
    RenderPlanner,
    SemanticCandidateExtractor,
    SkeletonFiller,
    TemplateProfileExtractor,
    TemplateParityChecker,
    TemplateParityReport,
    TemplateSkeletonBuilder,
    TemplateSkeletonMap,
)
from tools.rebuild.skeleton_filler import _cover_field_values, _first_cover_break_index, _looks_like_template_cover_title

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}


def _sample_docx(path: Path) -> Path:
    return create_minimal_docx(
        path,
        include_heading_styles=True,
        body_items=[
            ("p", "摘要", None),
            ("p", "本文围绕模板骨架填充展开研究。", None),
            ("p", "关键词：模板；骨架；填充", None),
            ("toc", "目录", None),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "这是第一节正文。", None),
            ("p", "1.1.1 子问题", None),
            ("p", "这是三级小节正文。", None),
            ("p", "1.1.1.1 细分问题", None),
            ("p", "这是四级小节正文。", None),
            ("table", "指标\t结果", None),
            ("p", "表 1-1 实验结果", None),
            ("equation", "E=mc^2", None),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
        header_text="学校论文页眉",
        footer_text="第 1 页",
    )


def _phase110_inputs(tmp_path: Path):
    template = _sample_docx(tmp_path / "template.docx")
    source = _sample_docx(tmp_path / "source.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv, profile_out=tmp_path / "template_profile.json")
    _, model = SemanticCandidateExtractor().extract(source_inv, model_out=tmp_path / "source_semantic_model.json")
    return template, source, profile, model


def test_template_skeleton_builder_preserves_package_and_writes_map(tmp_path: Path):
    template, _, profile, _ = _phase110_inputs(tmp_path)
    skeleton = tmp_path / "template_skeleton.docx"
    map_json = tmp_path / "template_skeleton_map.json"

    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        template_document_id="template",
        out_map=map_json,
    )
    reloaded = TemplateSkeletonMap.read_json(map_json)

    assert skeleton_map.schema_version == TEMPLATE_SKELETON_MAP_SCHEMA_VERSION
    assert reloaded.skeleton_hash == skeleton_map.skeleton_hash
    assert skeleton.exists()
    assert skeleton_map.summary["tail_section_preserved"] is True
    assert skeleton_map.summary["validation"]["ok"] is True
    assert {slot["slot_type"] for slot in skeleton_map.slots} >= {"cover", "abstract", "toc", "body", "references"}
    text = _docx_text(skeleton)
    assert "【正文内容由 source_semantic_model 填充】" in text
    assert "学校论文页眉" not in text  # header text is preserved in header part, not main document body.
    with zipfile.ZipFile(skeleton) as zf:
        assert "word/header1.xml" in zf.namelist()
        assert "word/footer1.xml" in zf.namelist()


def test_render_plan_and_skeleton_filler_create_formatted_docx(tmp_path: Path):
    template, _, profile, model = _phase110_inputs(tmp_path)
    skeleton = tmp_path / "template_skeleton.docx"
    map_json = tmp_path / "template_skeleton_map.json"
    TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=map_json,
    )
    render_plan_json = tmp_path / "render_plan.json"
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=map_json,
        task_id="phase110-test",
        out_json=render_plan_json,
    )
    assert render_plan.schema_version == RENDER_PLAN_SCHEMA_VERSION
    assert RenderPlan.read_json(render_plan_json).summary["chapter_count"] == 1

    formatted = tmp_path / "formatted.docx"
    result_json = tmp_path / "rebuild_result.json"
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=formatted,
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=result_json,
        validate_output=False,
    )

    assert result.schema_version == REBUILD_RESULT_SCHEMA_VERSION
    assert result.deliverable is True
    assert result.summary["validation"]["requested"] is False
    text = _docx_text(formatted)
    assert "第1章 绪论" in text
    assert "1.1 研究背景" in text
    assert "这是第一节正文。" in text
    assert "1.1.1 子问题" in text
    assert "这是三级小节正文。" in text
    assert "1.1.1.1 细分问题" in text
    assert "这是四级小节正文。" in text
    assert "参考文献" in text
    assert "【正文内容由 source_semantic_model 填充】" not in text
    with zipfile.ZipFile(formatted) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    assert root.findall(".//w:tbl", NS)
    assert root.findall(".//{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath")
    assert not any("【表格对象：" in (node.text or "") for node in root.findall(".//w:t", NS))
    assert not any("【公式对象：" in (node.text or "") for node in root.findall(".//w:t", NS))
    body_paragraph = _paragraph_by_text(root, "这是第一节正文。")
    body_run = body_paragraph.find("w:r", NS)
    assert body_run.find("w:rPr/w:sz", NS).attrib[f"{{{W_NS}}}val"] == "24"
    heading = _paragraph_by_text(root, "第1章 绪论")
    heading_run = heading.find("w:r", NS)
    assert heading_run.find("w:rPr/w:sz", NS).attrib[f"{{{W_NS}}}val"] == "32"


def test_phase110_skeleton_cli_roundtrip(tmp_path: Path):
    from tools.cli import main

    template, _, profile, model = _phase110_inputs(tmp_path)
    profile_json = tmp_path / "template_profile.json"
    model_json = tmp_path / "source_semantic_model.json"
    profile.write_json(profile_json)
    model.write_json(model_json)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = tmp_path / "template_skeleton_map.json"
    assert (
        main(
            [
                "phase110-skeleton",
                "--template",
                str(template),
                "--output",
                str(skeleton),
                "--map-out",
                str(skeleton_map),
                "--template-profile",
                str(profile_json),
            ]
        )
        == 0
    )
    render_plan = tmp_path / "render_plan.json"
    assert (
        main(
            [
                "phase110-render-plan",
                "--source-model",
                str(model_json),
                "--template-profile",
                str(profile_json),
                "--skeleton-map",
                str(skeleton_map),
                "--out",
                str(render_plan),
            ]
        )
        == 0
    )
    formatted = tmp_path / "formatted.docx"
    result_json = tmp_path / "rebuild_result.json"
    assert (
        main(
            [
                "phase110-fill-skeleton",
                "--skeleton",
                str(skeleton),
                "--render-plan",
                str(render_plan),
                "--source-model",
                str(model_json),
                "--template-profile",
                str(profile_json),
                "--output",
                str(formatted),
                "--result-json",
                str(result_json),
            ]
        )
        == 0
    )
    assert json.loads(result_json.read_text(encoding="utf-8"))["deliverable"] is True


def test_real_docx_phase110_skeleton_render_smoke(tmp_path: Path):
    template = Path("test_thesis/reference_template.docx")
    source = Path("test_thesis/source_thesis.docx")
    if not template.exists() or not source.exists():
        return

    template_inv = OpenXmlInventoryScanner().scan(template, document_id="real-template")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="real-source")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=False,
    )

    assert skeleton_map.summary["validation"]["ok"] is True
    assert result.deliverable is True
    assert result.summary["source_chapter_count"] >= 1
    assert result.summary["body_child_count"] > 50
    assert result.summary["objects_migrated"].get("table", 0) >= 1
    assert result.summary["objects_migrated"].get("figure", 0) >= 1
    assert "绪论" in _docx_text(tmp_path / "formatted.docx")


def test_phase110_template_parity_report(tmp_path: Path):
    template, _, profile, model = _phase110_inputs(tmp_path)
    template_inventory = OpenXmlInventoryScanner().scan(template, document_id="template")
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=False,
    )
    report = TemplateParityChecker().check(
        template_inventory=template_inventory.to_dict(),
        source_semantic_model=model.to_dict(),
        formatted_docx=tmp_path / "formatted.docx",
        rebuild_result=result.to_dict(),
        template_profile=profile.to_dict(),
        report_json=tmp_path / "template_parity_report.json",
        report_html=tmp_path / "template_parity_report.html",
    )
    reloaded = TemplateParityReport.read_json(tmp_path / "template_parity_report.json")

    assert report.schema_version == TEMPLATE_PARITY_REPORT_SCHEMA_VERSION
    assert reloaded.status in {"PASS", "WARNING"}
    assert report.summary["blocking_count"] == 0
    assert (tmp_path / "template_parity_report.html").exists()
    assert any(item["check_id"] == "source_chapter_completeness" and item["status"] == "PASS" for item in report.checks)
    assert any(item["check_id"] == "source_section_content_coverage" and item["status"] == "PASS" for item in report.checks)
    assert any(item["check_id"] == "source_section_content_assignment" and item["status"] == "PASS" for item in report.checks)
    assert any(item["check_id"] == "source_risky_object_policy" and item["status"] == "PASS" for item in report.checks)
    assert any(item["check_id"] == "template_heading_numbering_parity" for item in report.checks)
    assert any(item["check_id"] == "template_effective_format_parity" and item["status"] == "PASS" for item in report.checks)


def test_phase110_risky_note_policy_is_visible_in_parity(tmp_path: Path):
    template = _sample_docx(tmp_path / "template.docx")
    source = _docx_with_note_and_comment_refs(tmp_path / "source-notes-comments.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-risky")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-risky")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=False,
    )
    report = TemplateParityChecker().check(
        template_inventory=template_inv.to_dict(),
        source_semantic_model=model.to_dict(),
        formatted_docx=tmp_path / "formatted.docx",
        rebuild_result=result.to_dict(),
        template_profile=profile.to_dict(),
    )

    assert model.summary["risky_object_policy_status"] == "WARNING"
    assert result.summary["source_risky_object_count"] >= 4
    assert result.summary["skipped_risky_objects"] == {}
    assert result.summary["note_comment_parts_merged"]["footnotes"] == 1
    assert result.summary["note_comment_parts_merged"]["comments"] == 1
    risky_check = next(item for item in report.checks if item["check_id"] == "source_risky_object_policy")
    assert risky_check["status"] == "PASS"
    assert "merged=" in risky_check["message"]
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        assert "word/footnotes.xml" in zf.namelist()
        assert "word/comments.xml" in zf.namelist()
        assert zf.namelist().count("word/footnotes.xml") == 1
        assert zf.namelist().count("word/comments.xml") == 1
        document_root = ET.fromstring(zf.read("word/document.xml"))
        footnotes_root = ET.fromstring(zf.read("word/footnotes.xml"))
        comments_root = ET.fromstring(zf.read("word/comments.xml"))
    assert document_root.findall(".//w:footnoteReference", NS)
    assert document_root.findall(".//w:commentReference", NS)
    assert "合成脚注内容" in "".join(node.text or "" for node in footnotes_root.findall(".//w:t", NS))
    assert "合成批注内容" in "".join(node.text or "" for node in comments_root.findall(".//w:t", NS))


def test_phase110_note_merge_remaps_duplicate_template_ids(tmp_path: Path):
    template = _docx_with_existing_footnote(tmp_path / "template-existing-footnote.docx")
    source = _docx_with_note_and_comment_refs(tmp_path / "source-notes-comments.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-note-collision")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-note-collision")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=False,
    )

    assert result.summary["skipped_risky_objects"] == {}
    assert result.summary["note_comment_parts_merged"]["footnotes"] == 1
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        assert zf.namelist().count("word/footnotes.xml") == 1
        document_root = ET.fromstring(zf.read("word/document.xml"))
        footnotes_root = ET.fromstring(zf.read("word/footnotes.xml"))
    footnote_ids = {node.attrib.get(f"{{{W_NS}}}id") for node in footnotes_root.findall("w:footnote", NS)}
    document_ref_ids = [node.attrib.get(f"{{{W_NS}}}id") for node in document_root.findall(".//w:footnoteReference", NS)]
    assert "2" in footnote_ids
    assert "3" in footnote_ids
    assert "3" in document_ref_ids
    assert "2" not in document_ref_ids
    assert "模板原脚注" in "".join(node.text or "" for node in footnotes_root.findall(".//w:t", NS))
    assert "合成脚注内容" in "".join(node.text or "" for node in footnotes_root.findall(".//w:t", NS))


def test_phase110_preserves_hyperlink_bookmark_and_cross_reference_anchors(tmp_path: Path):
    template = _sample_docx(tmp_path / "template.docx")
    source = _docx_with_hyperlink_bookmark_and_ref(tmp_path / "source-anchors.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-anchors")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-anchors")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=False,
    )
    report = TemplateParityChecker().check(
        template_inventory=template_inv.to_dict(),
        source_semantic_model=model.to_dict(),
        formatted_docx=tmp_path / "formatted.docx",
        rebuild_result=result.to_dict(),
        template_profile=profile.to_dict(),
    )

    assert result.summary["skipped_risky_objects"] == {}
    anchor_policy = result.summary["reference_anchor_policy"]
    assert anchor_policy["paragraphs_preserved"] == 4
    assert anchor_policy["external_hyperlinks"] == 1
    assert anchor_policy["internal_hyperlinks"] == 1
    assert anchor_policy["bookmark_starts"] == 1
    assert anchor_policy["bookmark_ends"] == 1
    assert anchor_policy["field_references"] == 1
    risky_check = next(item for item in report.checks if item["check_id"] == "source_risky_object_policy")
    assert risky_check["status"] == "PASS"
    assert "anchors=" in risky_check["message"]
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        document_root = ET.fromstring(zf.read("word/document.xml"))
        rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
    hyperlink = document_root.find(".//w:hyperlink", NS)
    assert hyperlink is not None
    rel_id = hyperlink.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
    assert rel_id
    relationships = {rel.attrib["Id"]: rel.attrib for rel in rels_root}
    assert relationships[rel_id]["Target"] == "https://example.com/phase110"
    assert relationships[rel_id]["TargetMode"] == "External"
    assert document_root.find('.//w:hyperlink[@w:anchor="TargetBookmark"]', NS) is not None
    assert document_root.find('.//w:bookmarkStart[@w:name="TargetBookmark"]', NS) is not None
    assert document_root.find(".//w:bookmarkEnd", NS) is not None
    assert any("PAGEREF TargetBookmark" in (node.text or "") for node in document_root.findall(".//w:instrText", NS))
    anchor_paragraph = _paragraph_by_text(document_root, "外部链接：Phase110链接")
    anchor_run_sizes = [
        run.find("w:rPr/w:sz", NS).attrib[f"{{{W_NS}}}val"]
        for run in anchor_paragraph.findall(".//w:r", NS)
        if run.find("w:t", NS) is not None
    ]
    assert anchor_run_sizes
    assert set(anchor_run_sizes) == {"24"}


def test_phase110_ignores_static_toc_bookmarks_as_reference_anchor_risk(tmp_path: Path):
    template = _sample_docx(tmp_path / "template.docx")
    source = _docx_with_static_toc_bookmarks(tmp_path / "source-static-toc.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-static-toc")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-static-toc")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=False,
    )

    assert model.summary["risky_object_count"] == 0
    assert result.summary["reference_anchor_policy"] == {}
    assert result.summary["objects_migrated"].get("reference_anchor", 0) == 0


def test_phase110_applies_template_heading_numbering_profile(tmp_path: Path):
    template = _numbered_heading_template_docx(tmp_path / "template-numbered.docx")
    source = _sample_docx(tmp_path / "source.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-numbered")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-numbered")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=False,
    )
    report = TemplateParityChecker().check(
        template_inventory=template_inv.to_dict(),
        source_semantic_model=model.to_dict(),
        formatted_docx=tmp_path / "formatted.docx",
        rebuild_result=result.to_dict(),
        template_profile=profile.to_dict(),
    )

    assert profile.observed_structure["heading_numbering"]["heading_1"]["num_id"] == "2"
    assert profile.observed_structure["heading_numbering"]["heading_1"]["suppress_generated_num_pr"] is False
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    first_heading = _paragraph_by_text(root, "绪论")
    assert _paragraph_text(first_heading) == "绪论"
    num_id = first_heading.find("w:pPr/w:numPr/w:numId", NS)
    assert num_id is not None and num_id.attrib[f"{{{W_NS}}}val"] == "2"
    assert any(item["check_id"] == "template_heading_numbering_parity" and item["status"] == "PASS" for item in report.checks)


def test_phase110_suppresses_stale_template_heading_numbering_start_conflict(tmp_path: Path):
    template = _numbered_heading_template_docx(
        tmp_path / "template-stale-numbering.docx",
        numbering_start=3,
        first_heading_text="第1章 绪论",
        second_heading_text="第2章 关键技术",
    )
    source = _sample_docx(tmp_path / "source.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-stale")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-stale")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=False,
    )
    report = TemplateParityChecker().check(
        template_inventory=template_inv.to_dict(),
        source_semantic_model=model.to_dict(),
        formatted_docx=tmp_path / "formatted.docx",
        rebuild_result=result.to_dict(),
        template_profile=profile.to_dict(),
    )

    heading_numbering = profile.observed_structure["heading_numbering"]["heading_1"]
    assert heading_numbering["suppress_generated_num_pr"] is True
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    first_heading = _paragraph_by_text(root, "第1章 绪论")
    assert first_heading.find("w:pPr/w:numPr", NS) is None
    assert any(item["check_id"] == "template_heading_numbering_parity" and item["status"] == "PASS" for item in report.checks)


def test_phase110_applies_template_heading_separator_policy(tmp_path: Path):
    template = _numbered_heading_template_docx(tmp_path / "template-numbered.docx")
    source = _sample_docx(tmp_path / "source.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-separator")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-separator")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        validate_output=False,
    )

    assert profile.observed_structure["heading_text_patterns"]["heading_2"]["number_title_separator"] == "none"
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    assert _paragraph_by_text(root, "1.1研究背景") is not None


def test_phase110_preserves_source_list_numbering_with_numid_remap(tmp_path: Path):
    template = _template_with_existing_numbering_collision(tmp_path / "template-list.docx")
    source = _docx_with_multilevel_list_numbering(tmp_path / "source-list.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-list")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-list")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=True,
    )
    report = TemplateParityChecker().check(
        template_inventory=template_inv.to_dict(),
        source_semantic_model=model.to_dict(),
        formatted_docx=tmp_path / "formatted.docx",
        rebuild_result=result.to_dict(),
        template_profile=profile.to_dict(),
    )

    assert model.summary["list_numbering_paragraph_count"] == 2
    policy = result.summary["list_numbering_policy"]
    assert policy["paragraphs_preserved"] == 2
    assert policy["numbering_part_merged"] == 1
    assert policy["num_definitions_merged"] == 1
    assert policy["abstract_num_definitions_merged"] == 1
    assert policy["num_id_remap"] == {"1": "2"}
    assert policy["abstract_num_id_remap"] == {"1": "2"}
    assert result.summary["skipped_risky_objects"] == {}
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        assert "word/numbering.xml" in zf.namelist()
        assert zf.namelist().count("word/numbering.xml") == 1
        document_root = ET.fromstring(zf.read("word/document.xml"))
        numbering_root = ET.fromstring(zf.read("word/numbering.xml"))
        rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
    item_one = _paragraph_by_text(document_root, "第一条保留编号")
    item_two = _paragraph_by_text(document_root, "子条目保留编号")
    assert item_one.find("w:pPr/w:numPr/w:numId", NS).attrib[f"{{{W_NS}}}val"] == "2"
    assert item_two.find("w:pPr/w:numPr/w:numId", NS).attrib[f"{{{W_NS}}}val"] == "2"
    assert item_one.find("w:pPr/w:numPr/w:ilvl", NS).attrib[f"{{{W_NS}}}val"] == "0"
    assert item_two.find("w:pPr/w:numPr/w:ilvl", NS).attrib[f"{{{W_NS}}}val"] == "1"
    abstract_ids = {node.attrib.get(f"{{{W_NS}}}abstractNumId") for node in numbering_root.findall("w:abstractNum", NS)}
    num_refs = {
        node.attrib.get(f"{{{W_NS}}}numId"): node.find("w:abstractNumId", NS).attrib.get(f"{{{W_NS}}}val")
        for node in numbering_root.findall("w:num", NS)
    }
    rel_types = {rel.attrib.get("Type") for rel in rels_root}
    assert abstract_ids >= {"1", "2"}
    assert num_refs["1"] == "1"
    assert num_refs["2"] == "2"
    assert "http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" in rel_types
    numbering_check = next(item for item in report.checks if item["check_id"] == "source_list_numbering_policy")
    assert numbering_check["status"] == "PASS"


def test_phase110_caption_reference_profile_and_seq_field_preservation(tmp_path: Path):
    template = _sample_docx(tmp_path / "template.docx")
    source = _docx_with_caption_sequence_fields(tmp_path / "source-caption-seq.docx")
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-caption")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-caption")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        template_document_id="template-caption",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        task_id="phase110-caption",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
    )
    report = TemplateParityChecker().check(
        template_inventory=template_inv.to_dict(),
        source_semantic_model=model.to_dict(),
        formatted_docx=tmp_path / "formatted.docx",
        rebuild_result=result.to_dict(),
        template_profile=profile.to_dict(),
    )

    caption_policy = model.metadata["caption_reference_policy"]
    assert caption_policy["figure_caption_labels"] == ["图1"]
    assert caption_policy["table_caption_labels"] == ["表1"]
    assert caption_policy["body_figure_reference_labels"] == ["图1"]
    assert caption_policy["body_table_reference_labels"] == ["表1"]
    assert caption_policy["unresolved_caption_reference_count"] == 0
    assert caption_policy["caption_sequence_field_count"] == 2
    assert model.summary["figure_caption_label_count"] == 1
    assert model.summary["table_caption_label_count"] == 1
    assert model.summary["body_figure_reference_count"] == 1
    assert model.summary["body_table_reference_count"] == 1
    assert result.summary["caption_field_policy"]["paragraphs_preserved"] == 2
    assert result.summary["caption_field_policy"]["sequence_fields"] == 2
    caption_check = next(item for item in report.checks if item["check_id"] == "source_caption_reference_policy")
    assert caption_check["status"] == "PASS"
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    instructions = [node.text or "" for node in root.findall(".//w:instrText", NS)]
    assert any("SEQ 图" in value for value in instructions)
    assert any("SEQ 表" in value for value in instructions)


def test_source_relationship_remap_does_not_mutate_template_cover_relationships(tmp_path: Path):
    template = _relationship_collision_docx(tmp_path / "template.docx", "模板封面", "TEMPLATE", include_source_body=False)
    source = _relationship_collision_docx(tmp_path / "source.docx", "源论文图片", "SOURCE", include_source_body=True)
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-collision")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-collision")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )
    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=True,
    )

    assert result.summary["validation"]["ok"] is True
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        document_root = ET.fromstring(zf.read("word/document.xml"))
        rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
    rels = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels_root}
    embed_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
    embed_ids = [node.attrib[embed_attr] for node in document_root.iter() if embed_attr in node.attrib]
    assert "rIdImage1" in embed_ids
    assert rels["rIdImage1"] == "media/template-logo.png"
    assert any(rel_id != "rIdImage1" and rels.get(rel_id) == "media/source-figure.png" for rel_id in embed_ids)


def test_phase110_preserves_nested_chart_package_parts_with_collision_remap(tmp_path: Path):
    template = _chart_collision_docx(tmp_path / "template-chart.docx", include_source_body=False)
    source = _chart_collision_docx(tmp_path / "source-chart.docx", include_source_body=True)
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-chart")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-chart")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )

    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=True,
    )

    assert result.summary["validation"]["ok"] is True
    assert result.summary["objects_migrated"]["figure"] == 1
    assert result.summary["source_sidecar_relationships_copied"] == 1
    assert result.summary["source_package_part_remap"]["word/charts/chart1.xml"] == "word/charts/chart1_phase110_1.xml"
    assert (
        result.summary["source_package_part_relationship_remap"]["word/charts/_rels/chart1.xml.rels"]["word/embeddings/oleObject1.bin"]
        == "word/embeddings/oleObject1_phase110_1.bin"
    )
    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        names = set(zf.namelist())
        document_root = ET.fromstring(zf.read("word/document.xml"))
        rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
        chart_rels_root = ET.fromstring(zf.read("word/charts/_rels/chart1_phase110_1.xml.rels"))
    assert "word/charts/chart1.xml" in names
    assert "word/charts/chart1_phase110_1.xml" in names
    assert "word/charts/_rels/chart1_phase110_1.xml.rels" in names
    assert "word/embeddings/oleObject1.bin" in names
    assert "word/embeddings/oleObject1_phase110_1.bin" in names
    rels = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels_root}
    chart_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    chart_ids = [node.attrib[chart_attr] for node in document_root.iter() if node.tag.endswith("}chart") and chart_attr in node.attrib]
    assert any(rels.get(rel_id) == "charts/chart1_phase110_1.xml" for rel_id in chart_ids)
    chart_rels = {rel.attrib["Id"]: rel.attrib["Target"] for rel in chart_rels_root}
    assert chart_rels["rIdOle1"] == "../embeddings/oleObject1_phase110_1.bin"


def test_phase110_preserves_diagram_relationship_attributes_and_sidecars(tmp_path: Path):
    template = _diagram_collision_docx(tmp_path / "template-diagram.docx", include_source_body=False)
    source = _diagram_collision_docx(tmp_path / "source-diagram.docx", include_source_body=True)
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-diagram")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-diagram")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    _, model = SemanticCandidateExtractor().extract(source_inv)
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )

    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=True,
    )

    assert result.summary["validation"]["ok"] is True
    assert result.summary["objects_migrated"]["figure"] == 1
    assert result.summary["source_sidecar_relationships_copied"] == 1
    assert result.summary["source_package_part_remap"]["word/diagrams/data1.xml"] == "word/diagrams/data1_phase110_1.xml"
    assert result.summary["source_package_part_relationship_remap"]["word/diagrams/_rels/data1.xml.rels"]["word/media/diagramImage.png"] == "word/media/diagramImage_phase110_1.png"

    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        names = set(zf.namelist())
        document_root = ET.fromstring(zf.read("word/document.xml"))
        rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
        diagram_rels_root = ET.fromstring(zf.read("word/diagrams/_rels/data1_phase110_1.xml.rels"))
    assert "word/diagrams/data1.xml" in names
    assert "word/diagrams/data1_phase110_1.xml" in names
    assert "word/diagrams/_rels/data1_phase110_1.xml.rels" in names
    assert "word/media/diagramImage.png" in names
    assert "word/media/diagramImage_phase110_1.png" in names

    rels = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels_root}
    r_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    diagram_refs = [
        node.attrib.get(f"{{{r_ns}}}{attr}")
        for node in document_root.iter()
        for attr in ("dm", "lo", "qs", "cs")
        if node.attrib.get(f"{{{r_ns}}}{attr}")
    ]
    assert len(diagram_refs) == 8
    assert all(rels.get(rel_id, "").startswith("diagrams/") for rel_id in diagram_refs)
    assert any(rel_id != "rIdDm1" and rels.get(rel_id) == "diagrams/data1_phase110_1.xml" for rel_id in diagram_refs)
    assert any(rel_id != "rIdLo1" and rels.get(rel_id) == "diagrams/layout1_phase110_1.xml" for rel_id in diagram_refs)
    assert any(rel_id != "rIdQs1" and rels.get(rel_id) == "diagrams/quickStyle1_phase110_1.xml" for rel_id in diagram_refs)
    assert any(rel_id != "rIdCs1" and rels.get(rel_id) == "diagrams/colors1_phase110_1.xml" for rel_id in diagram_refs)
    diagram_rels = {rel.attrib["Id"]: rel.attrib["Target"] for rel in diagram_rels_root}
    assert diagram_rels["rIdImg1"] == "../media/diagramImage_phase110_1.png"


def test_phase110_preserves_vml_ole_package_parts_with_collision_remap(tmp_path: Path):
    template = _vml_ole_collision_docx(tmp_path / "template-vml-ole.docx", include_source_body=False)
    source = _vml_ole_collision_docx(tmp_path / "source-vml-ole.docx", include_source_body=True)
    template_inv = OpenXmlInventoryScanner().scan(template, document_id="template-vml-ole")
    source_inv = OpenXmlInventoryScanner().scan(source, document_id="source-vml-ole")
    profile, _, _ = TemplateProfileExtractor().extract(template_inv)
    candidates, model = SemanticCandidateExtractor().extract(source_inv)
    assert candidates.summary["role_counts"]["figure_object"] == 1
    skeleton = tmp_path / "template_skeleton.docx"
    skeleton_map = TemplateSkeletonBuilder().build(
        template_docx=template,
        output_docx=skeleton,
        template_profile=profile.to_dict(),
        out_map=tmp_path / "template_skeleton_map.json",
    )
    render_plan = RenderPlanner().plan(
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        skeleton_map=skeleton_map.to_dict(),
        out_json=tmp_path / "render_plan.json",
    )

    result = SkeletonFiller().fill(
        skeleton_docx=skeleton,
        output_docx=tmp_path / "formatted.docx",
        render_plan=render_plan,
        source_semantic_model=model.to_dict(),
        template_profile=profile.to_dict(),
        result_json=tmp_path / "rebuild_result.json",
        validate_output=True,
    )

    assert result.summary["validation"]["ok"] is True
    assert result.summary["objects_migrated"]["figure"] == 1
    assert result.summary["source_package_part_remap"]["word/media/image1.png"] == "word/media/image1_phase110_1.png"
    assert result.summary["source_package_part_remap"]["word/embeddings/oleObject1.bin"] == "word/embeddings/oleObject1_phase110_1.bin"

    with zipfile.ZipFile(tmp_path / "formatted.docx") as zf:
        names = set(zf.namelist())
        document_root = ET.fromstring(zf.read("word/document.xml"))
        rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
    assert "word/media/image1.png" in names
    assert "word/media/image1_phase110_1.png" in names
    assert "word/embeddings/oleObject1.bin" in names
    assert "word/embeddings/oleObject1_phase110_1.bin" in names

    rels = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels_root}
    r_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    image_ids = [
        node.attrib[f"{{{r_ns}}}id"]
        for node in document_root.iter()
        if node.tag.endswith("}imagedata") and f"{{{r_ns}}}id" in node.attrib
    ]
    ole_ids = [
        node.attrib[f"{{{r_ns}}}id"]
        for node in document_root.iter()
        if node.tag.endswith("}OLEObject") and f"{{{r_ns}}}id" in node.attrib
    ]
    assert any(rel_id != "rIdImage1" and rels.get(rel_id) == "media/image1_phase110_1.png" for rel_id in image_ids)
    assert any(rel_id != "rIdOle1" and rels.get(rel_id) == "embeddings/oleObject1_phase110_1.bin" for rel_id in ole_ids)


def test_phase110_pipeline_cli_body_font_size_override_writes_fourth_size(tmp_path: Path):
    from tools.cli import main

    template = _sample_docx(tmp_path / "template.docx")
    source = _sample_docx(tmp_path / "source.docx")
    out_dir = tmp_path / "phase110-pipeline-fourth-size"

    assert (
        main(
            [
                "phase110-pipeline",
                "--template",
                str(template),
                "--input",
                str(source),
                "--output-dir",
                str(out_dir),
                "--task-id",
                "phase110-pipeline-fourth-size-test",
                "--body-font-size-half-points",
                "28",
            ]
        )
        == 0
    )

    profile = json.loads((out_dir / "template_profile.json").read_text(encoding="utf-8"))
    assert profile["observed_structure"]["effective_formats"]["body"]["run"]["size_half_points"] == 28
    assert profile["summary"]["body_font_size_override_previous_half_points"] == 24
    with zipfile.ZipFile(out_dir / "formatted.docx") as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    body_paragraph = _paragraph_by_text(root, "这是第一节正文。")
    body_run = body_paragraph.find("w:r", NS)
    assert body_run.find("w:rPr/w:sz", NS).attrib[f"{{{W_NS}}}val"] == "28"


def test_phase110_pipeline_cli_roundtrip(tmp_path: Path):
    from tools.cli import main

    template = _sample_docx(tmp_path / "template.docx")
    source = _sample_docx(tmp_path / "source.docx")
    out_dir = tmp_path / "phase110-pipeline"

    assert (
        main(
            [
                "phase110-pipeline",
                "--template",
                str(template),
                "--input",
                str(source),
                "--output-dir",
                str(out_dir),
                "--task-id",
                "phase110-pipeline-test",
            ]
        )
        == 0
    )

    summary = json.loads((out_dir / "phase110_pipeline_summary.json").read_text(encoding="utf-8"))
    parity = json.loads((out_dir / "template_parity_report.json").read_text(encoding="utf-8"))
    profile = json.loads((out_dir / "template_profile.json").read_text(encoding="utf-8"))
    assert profile["observed_structure"]["effective_formats"]["body"]["run"]["size_half_points"] == 28
    assert (out_dir / "formatted.docx").exists()
    assert (out_dir / "template_skeleton.docx").exists()
    assert (out_dir / "render_plan.json").exists()
    assert (out_dir / "rebuild_result.json").exists()
    assert (out_dir / "template_parity_report.html").exists()
    assert summary["status"] in {"PASS", "WARNING"}
    assert summary["parity_blocking_count"] == 0
    assert parity["summary"]["blocking_count"] == 0


def test_phase110_cover_field_values_split_compact_labeled_text() -> None:
    refs = [{"candidate_id": "cover"}]
    candidates = {
        "cover": {
            "text_preview": (
                "毕业论文（设计）基于示例技术的论文格式处理系统设计与实现"
                "学 院：：示例学院"
                "专 业 班 级：：2022级示例专业1班"
                "学 号：：2022000000"
                "学 生 姓 名：：示例学生"
                "指 导 教 师：：示例导师甲，示例导师乙"
                "二〇二六年四月"
            )
        }
    }

    values = _cover_field_values(refs, candidates)

    assert values["题目"] == "基于示例技术的论文格式处理系统设计与实现"
    assert values["学院"] == "示例学院"
    assert values["专业"] == "示例专业"
    assert values["班级"] == "2022级示例专业1班"
    assert values["学号"] == "2022000000"
    assert values["学生姓名"] == "示例学生"
    assert values["指导教师"] == "示例导师甲，示例导师乙"
    assert values["完成日期"] == "二〇二六年四月"


def test_phase110_cover_field_values_extract_english_title() -> None:
    refs = [{"candidate_id": "cover"}]
    candidates = {
        "cover": {
            "text_preview": (
                "毕业论文（设计）基于示例技术的论文格式处理系统设计与实现 "
                "Graduation Thesis (Project) Blockchain-Based Credit Mutual Recognition System "
                "School：School of Artificial Intelligence and Big Data"
            )
        }
    }

    values = _cover_field_values(refs, candidates)

    assert values["题目"] == "基于示例技术的论文格式处理系统设计与实现"
    assert values["英文题目"] == "Blockchain-Based Credit Mutual Recognition System"


def test_phase110_cover_field_values_keep_first_complete_chinese_values() -> None:
    refs = [{"candidate_id": "cn-cover"}, {"candidate_id": "en-cover"}, {"candidate_id": "declaration"}]
    candidates = {
        "cn-cover": {
            "text_preview": (
                "毕业论文（设计）基于示例技术的论文格式处理系统设计与实现"
                "学 院：：示例学院"
                "专 业 班 级：：2022级示例专业1班"
                "学 号：：2022000000"
                "学 生 姓 名：：示例学生"
                "指 导 教 师：：示例导师甲，示例导师乙"
                "二〇二六年四月"
            )
        },
        "en-cover": {
            "text_preview": (
                "Graduation Thesis (Project)Blockchain-Based Credit Mutual Recognition System"
                "School：：School of Artificial Intelligence a…"
            )
        },
        "declaration": {
            "text_preview": "原创性声明 本人呈交的毕业论文，是在导师的指导下，独立进行研究工作所取得的成果。"
        },
    }

    values = _cover_field_values(refs, candidates)

    assert values["学院"] == "示例学院"
    assert values["指导教师"] == "示例导师甲，示例导师乙"
    assert "Graduation Thesis" not in values["指导教师"]
    assert "原创性声明" not in values["学院"]


def test_phase110_cover_title_replacement_predicate_is_narrow() -> None:
    assert _looks_like_template_cover_title("基于示例框架的模板演示系统设计与实现—")
    assert not _looks_like_template_cover_title("毕业设计（论文）原创性声明")
    assert not _looks_like_template_cover_title("本人郑重声明：所呈交的毕业设计（论文），是本人在指导老师的指导下完成。")
    assert not _looks_like_template_cover_title("本科毕业设计（论文）")


def test_phase110_cover_break_accepts_spaced_chinese_abstract_heading() -> None:
    children = [_test_paragraph("封面题目"), _test_paragraph("摘  要"), _test_paragraph("模板摘要样文")]

    assert _first_cover_break_index(children) == 1


def _docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)
    return "".join(node.text or "" for node in root.findall(".//w:t", NS))


def _paragraph_by_text(root: ET.Element, text: str) -> ET.Element:
    for paragraph in root.findall(".//w:p", NS):
        value = "".join(node.text or "" for node in paragraph.findall(".//w:t", NS))
        if value == text:
            return paragraph
    raise AssertionError(f"paragraph not found: {text}")


def _paragraph_by_style(root: ET.Element, style_id: str) -> ET.Element:
    for paragraph in root.findall(".//w:p", NS):
        style = paragraph.find("w:pPr/w:pStyle", NS)
        if style is not None and style.attrib.get(f"{{{W_NS}}}val") == style_id:
            return paragraph
    raise AssertionError(f"paragraph style not found: {style_id}")


def _paragraph_text(paragraph: ET.Element) -> str:
    return "".join(node.text or "" for node in paragraph.findall(".//w:t", NS)).strip()


def _test_paragraph(text: str) -> ET.Element:
    paragraph = ET.Element(f"{{{W_NS}}}p")
    run = ET.SubElement(paragraph, f"{{{W_NS}}}r")
    text_node = ET.SubElement(run, f"{{{W_NS}}}t")
    text_node.text = text
    return paragraph


def _numbered_heading_template_docx(
    path: Path,
    *,
    numbering_start: int = 1,
    first_heading_text: str = "绪论",
    second_heading_text: str = "关键技术",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>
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
  <Relationship Id="rIdNumbering" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>
</Relationships>
""",
        "word/numbering.xml": f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:abstractNum w:abstractNumId="5">
    <w:lvl w:ilvl="0"><w:start w:val="{numbering_start}"/><w:numFmt w:val="decimal"/><w:lvlText w:val="第%1章"/></w:lvl>
  </w:abstractNum>
  <w:num w:numId="2"><w:abstractNumId w:val="5"/></w:num>
</w:numbering>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="a"><w:name w:val="Normal"/><w:pPr><w:spacing w:line="360" w:lineRule="auto"/><w:ind w:firstLine="480"/></w:pPr><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="1"><w:name w:val="heading 1"/><w:basedOn w:val="a"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:b/><w:sz w:val="32"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="2"><w:name w:val="heading 2"/><w:basedOn w:val="a"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:b/><w:sz w:val="28"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="3"><w:name w:val="heading 3"/><w:basedOn w:val="a"/><w:pPr><w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:b/><w:sz w:val="26"/></w:rPr></w:style>
</w:styles>
""",
        "word/document.xml": f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="1"/><w:numPr><w:ilvl w:val="0"/><w:numId w:val="2"/></w:numPr></w:pPr><w:r><w:t>{first_heading_text}</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="2"/></w:pPr><w:r><w:t>1.1研究背景</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="a"/></w:pPr><w:r><w:t>模板正文样例。</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="1"/><w:numPr><w:ilvl w:val="0"/><w:numId w:val="2"/></w:numPr></w:pPr><w:r><w:t>{second_heading_text}</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="a"/></w:pPr><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _docx_with_note_and_comment_refs(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>
  <Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>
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
  <Relationship Id="rIdFootnotes" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>
  <Relationship Id="rIdComments" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="32"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="28"/></w:rPr></w:style>
</w:styles>
""",
        "word/document.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>1.1 研究背景</w:t></w:r></w:p>
    <w:p><w:r><w:t>带脚注的正文</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>
    <w:p><w:r><w:t>带批注的正文</w:t></w:r><w:r><w:commentReference w:id="0"/></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:p><w:r><w:t>[1] 示例.</w:t></w:r></w:p>
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
        "word/footnotes.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:footnote w:id="2"><w:p><w:r><w:t>合成脚注内容</w:t></w:r></w:p></w:footnote>
</w:footnotes>
""",
        "word/comments.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:comment w:id="0" w:author="QA"><w:p><w:r><w:t>合成批注内容</w:t></w:r></w:p></w:comment>
</w:comments>
""",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _docx_with_existing_footnote(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>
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
  <Relationship Id="rIdFootnotes" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="32"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="28"/></w:rPr></w:style>
</w:styles>
""",
        "word/document.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 模板正文</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>1.1 模板小节</w:t></w:r></w:p>
    <w:p><w:r><w:t>模板示例正文</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
        "word/footnotes.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:footnote w:id="2"><w:p><w:r><w:t>模板原脚注</w:t></w:r></w:p></w:footnote>
</w:footnotes>
""",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _docx_with_hyperlink_bookmark_and_ref(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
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
  <Relationship Id="rIdHyperlink1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.com/phase110" TargetMode="External"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="32"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="28"/></w:rPr></w:style>
</w:styles>
""",
        "word/document.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>1.1 研究背景</w:t></w:r></w:p>
    <w:p><w:r><w:t>外部链接：</w:t></w:r><w:hyperlink r:id="rIdHyperlink1"><w:r><w:t>Phase110链接</w:t></w:r></w:hyperlink></w:p>
    <w:p><w:bookmarkStart w:id="5" w:name="TargetBookmark"/><w:r><w:t>被引用目标段落</w:t></w:r><w:bookmarkEnd w:id="5"/></w:p>
    <w:p><w:r><w:t>内部跳转：</w:t></w:r><w:hyperlink w:anchor="TargetBookmark"><w:r><w:t>查看目标段落</w:t></w:r></w:hyperlink></w:p>
    <w:p><w:r><w:t>目标页码：</w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGEREF TargetBookmark \\h </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:p><w:r><w:t>[1] 示例.</w:t></w:r></w:p>
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _docx_with_static_toc_bookmarks(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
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
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="32"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="28"/></w:rPr></w:style>
</w:styles>
""",
        "word/document.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:r><w:t>目 录</w:t></w:r></w:p>
    <w:p><w:bookmarkStart w:id="10" w:name="_Toc100"/><w:r><w:t>1 绪论 1</w:t></w:r><w:bookmarkEnd w:id="10"/></w:p>
    <w:p><w:fldSimple w:instr=" PAGEREF _Toc100 \\h "><w:r><w:t>1.1 研究背景 2</w:t></w:r></w:fldSimple></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>1.1 研究背景</w:t></w:r></w:p>
    <w:p><w:r><w:t>这是正文内容。</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:p><w:r><w:t>[1] 示例.</w:t></w:r></w:p>
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _template_with_existing_numbering_collision(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>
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
  <Relationship Id="rIdNumbering" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="32"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="28"/></w:rPr></w:style>
</w:styles>
""",
        "word/numbering.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl>
  </w:abstractNum>
  <w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>
</w:numbering>
""",
        "word/document.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 模板正文</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>1.1 模板小节</w:t></w:r></w:p>
    <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>模板原列表</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _docx_with_multilevel_list_numbering(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>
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
  <Relationship Id="rIdNumbering" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="32"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="28"/></w:rPr></w:style>
</w:styles>
""",
        "word/numbering.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1)"/><w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl>
    <w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/><w:lvlText w:val="%2)"/><w:pPr><w:ind w:left="1440" w:hanging="360"/></w:pPr></w:lvl>
  </w:abstractNum>
  <w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>
</w:numbering>
""",
        "word/document.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>1.1 研究背景</w:t></w:r></w:p>
    <w:p><w:r><w:t>列表前正文。</w:t></w:r></w:p>
    <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>第一条保留编号</w:t></w:r></w:p>
    <w:p><w:pPr><w:numPr><w:ilvl w:val="1"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>子条目保留编号</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:p><w:r><w:t>[1] 示例.</w:t></w:r></w:p>
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _docx_with_caption_sequence_fields(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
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
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:rFonts w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="32"/></w:rPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:rFonts w:eastAsia="黑体"/><w:sz w:val="28"/></w:rPr></w:style>
</w:styles>
""",
        "word/document.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>1.1 研究背景</w:t></w:r></w:p>
    <w:p><w:r><w:t>如图1所示，表1给出了统计结果。</w:t></w:r></w:p>
    <w:p><w:r><w:t>图</w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> SEQ 图 \\* ARABIC </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t> 系统架构</w:t></w:r></w:p>
    <w:p><w:r><w:t>表</w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> SEQ 表 \\* ARABIC </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t> 统计结果</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:p><w:r><w:t>[1] 示例.</w:t></w:r></w:p>
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _relationship_collision_docx(path: Path, cover_text: str, image_payload: str, *, include_source_body: bool) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if include_source_body:
        body_xml = f"""
    <w:p><w:r><w:t>源封面字段</w:t></w:r></w:p>
    <w:p><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:r><w:t>1.1 研究背景</w:t></w:r></w:p>
    <w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="源图"/><a:graphic><a:graphicData><pic:pic><pic:blipFill><a:blip r:embed="rIdImage1"/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>
    <w:p><w:r><w:t>图 1-1 源图</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:p><w:r><w:t>[1] 示例.</w:t></w:r></w:p>
"""
        media_name = "source-figure.png"
    else:
        body_xml = f"""
    <w:p><w:r><w:t>{cover_text}</w:t></w:r></w:p>
    <w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="模板Logo"/><a:graphic><a:graphicData><pic:pic><pic:blipFill><a:blip r:embed="rIdImage1"/></pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>
    <w:p><w:r><w:t>模板封面说明</w:t></w:r></w:p>
    <w:p><w:r><w:t>摘 要</w:t></w:r></w:p>
    <w:p><w:r><w:t>模板摘要占位。</w:t></w:r></w:p>
    <w:p><w:r><w:t>第1章 模板正文</w:t></w:r></w:p>
"""
        media_name = "template-logo.png"
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
""",
        "_rels/.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
""",
        "word/_rels/document.xml.rels": f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rIdImage1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/{media_name}"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
</w:styles>
""",
        "word/document.xml": f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">
  <w:body>
{body_xml}
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
        f"word/media/{media_name}": image_payload.encode("utf-8"),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _chart_collision_docx(path: Path, *, include_source_body: bool) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if include_source_body:
        body_xml = """
    <w:p><w:r><w:t>源封面字段</w:t></w:r></w:p>
    <w:p><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:r><w:t>1.1 研究背景</w:t></w:r></w:p>
    <w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="源图表"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart r:id="rIdChart1"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>
    <w:p><w:r><w:t>图 1-1 源图表</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:p><w:r><w:t>[1] 示例.</w:t></w:r></w:p>
"""
        payload = b"SOURCE-OLE"
    else:
        body_xml = """
    <w:p><w:r><w:t>模板封面</w:t></w:r></w:p>
    <w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="模板图表"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart r:id="rIdChart1"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>
    <w:p><w:r><w:t>模板封面说明</w:t></w:r></w:p>
    <w:p><w:r><w:t>摘 要</w:t></w:r></w:p>
    <w:p><w:r><w:t>模板摘要占位。</w:t></w:r></w:p>
    <w:p><w:r><w:t>第1章 模板正文</w:t></w:r></w:p>
"""
        payload = b"TEMPLATE-OLE"
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="bin" ContentType="application/vnd.openxmlformats-officedocument.oleObject"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/charts/chart1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"/>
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
  <Relationship Id="rIdChart1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="charts/chart1.xml"/>
</Relationships>
""",
        "word/charts/_rels/chart1.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdOle1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/package" Target="../embeddings/oleObject1.bin"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
</w:styles>
""",
        "word/document.xml": f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">
  <w:body>
{body_xml}
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
        "word/charts/chart1.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <c:chart><c:autoTitleDeleted val="0"/></c:chart>
  <c:externalData r:id="rIdOle1"/>
</c:chartSpace>
""",
        "word/embeddings/oleObject1.bin": payload,
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _diagram_collision_docx(path: Path, *, include_source_body: bool) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if include_source_body:
        body_xml = """
    <w:p><w:r><w:t>源封面字段</w:t></w:r></w:p>
    <w:p><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:r><w:t>1.1 研究背景</w:t></w:r></w:p>
    <w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="源SmartArt"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/diagram"><dgm:relIds r:dm="rIdDm1" r:lo="rIdLo1" r:qs="rIdQs1" r:cs="rIdCs1"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>
    <w:p><w:r><w:t>图 1-1 源SmartArt</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:p><w:r><w:t>[1] 示例.</w:t></w:r></w:p>
"""
        payload = b"SOURCE-DIAGRAM-IMAGE"
    else:
        body_xml = """
    <w:p><w:r><w:t>模板封面</w:t></w:r></w:p>
    <w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="模板SmartArt"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/diagram"><dgm:relIds r:dm="rIdDm1" r:lo="rIdLo1" r:qs="rIdQs1" r:cs="rIdCs1"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>
    <w:p><w:r><w:t>模板封面说明</w:t></w:r></w:p>
    <w:p><w:r><w:t>摘 要</w:t></w:r></w:p>
    <w:p><w:r><w:t>模板摘要占位。</w:t></w:r></w:p>
    <w:p><w:r><w:t>第1章 模板正文</w:t></w:r></w:p>
"""
        payload = b"TEMPLATE-DIAGRAM-IMAGE"
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/diagrams/data1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.diagramData+xml"/>
  <Override PartName="/word/diagrams/layout1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.diagramLayout+xml"/>
  <Override PartName="/word/diagrams/quickStyle1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.diagramStyle+xml"/>
  <Override PartName="/word/diagrams/colors1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.diagramColors+xml"/>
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
  <Relationship Id="rIdDm1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramData" Target="diagrams/data1.xml"/>
  <Relationship Id="rIdLo1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramLayout" Target="diagrams/layout1.xml"/>
  <Relationship Id="rIdQs1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramQuickStyle" Target="diagrams/quickStyle1.xml"/>
  <Relationship Id="rIdCs1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramColors" Target="diagrams/colors1.xml"/>
</Relationships>
""",
        "word/diagrams/_rels/data1.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/diagramImage.png"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
</w:styles>
""",
        "word/document.xml": f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram">
  <w:body>
{body_xml}
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
        "word/diagrams/data1.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<dgm:dataModel xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <dgm:ptLst/>
  <dgm:cxnLst/>
  <dgm:bg r:embed="rIdImg1"/>
</dgm:dataModel>
""",
        "word/diagrams/layout1.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<dgm:layoutDef xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" uniqueId="phase110-layout"/>
""",
        "word/diagrams/quickStyle1.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<dgm:styleDef xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" uniqueId="phase110-style"/>
""",
        "word/diagrams/colors1.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<dgm:colorsDef xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" uniqueId="phase110-colors"/>
""",
        "word/media/diagramImage.png": payload,
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def _vml_ole_collision_docx(path: Path, *, include_source_body: bool) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if include_source_body:
        body_xml = """
    <w:p><w:r><w:t>源封面字段</w:t></w:r></w:p>
    <w:p><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:r><w:t>1.1 研究背景</w:t></w:r></w:p>
    <w:p><w:r><w:pict><v:shape id="源OLE" type="#_x0000_t75"><v:imagedata r:id="rIdImage1" o:title="source"/></v:shape><o:OLEObject Type="Embed" ProgID="Package" ShapeID="源OLE" r:id="rIdOle1"/></w:pict></w:r></w:p>
    <w:p><w:r><w:t>图 1-1 源OLE对象</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考文献</w:t></w:r></w:p>
    <w:p><w:r><w:t>[1] 示例.</w:t></w:r></w:p>
"""
        image_payload = b"SOURCE-VML-IMAGE"
        ole_payload = b"SOURCE-OLE-PACKAGE"
    else:
        body_xml = """
    <w:p><w:r><w:t>模板封面</w:t></w:r></w:p>
    <w:p><w:r><w:pict><v:shape id="模板OLE" type="#_x0000_t75"><v:imagedata r:id="rIdImage1" o:title="template"/></v:shape><o:OLEObject Type="Embed" ProgID="Package" ShapeID="模板OLE" r:id="rIdOle1"/></w:pict></w:r></w:p>
    <w:p><w:r><w:t>模板封面说明</w:t></w:r></w:p>
    <w:p><w:r><w:t>摘 要</w:t></w:r></w:p>
    <w:p><w:r><w:t>模板摘要占位。</w:t></w:r></w:p>
    <w:p><w:r><w:t>第1章 模板正文</w:t></w:r></w:p>
"""
        image_payload = b"TEMPLATE-VML-IMAGE"
        ole_payload = b"TEMPLATE-OLE-PACKAGE"
    files = {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Default Extension="bin" ContentType="application/vnd.openxmlformats-officedocument.oleObject"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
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
  <Relationship Id="rIdImage1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>
  <Relationship Id="rIdOle1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject" Target="embeddings/oleObject1.bin"/>
</Relationships>
""",
        "word/styles.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
</w:styles>
""",
        "word/document.xml": f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">
  <w:body>
{body_xml}
    <w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>
  </w:body>
</w:document>
""",
        "word/media/image1.png": image_payload,
        "word/embeddings/oleObject1.bin": ole_payload,
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path
