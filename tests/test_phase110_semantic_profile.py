import json
import zipfile
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx
from tools.rebuild import (
    CAPTION_REFERENCE_CORPUS_AUDIT_SCHEMA_VERSION,
    OBJECT_PACKAGE_CORPUS_AUDIT_SCHEMA_VERSION,
    OPENXML_INVENTORY_SCHEMA_VERSION,
    PHASE110_ACCEPTANCE_SCHEMA_VERSION,
    PHASE110_TEMPLATE_PROFILE_SCHEMA_VERSION,
    SEMANTIC_CANDIDATES_SCHEMA_VERSION,
    SOURCE_SEMANTIC_MODEL_SCHEMA_VERSION,
    STYLE_ATLAS_SCHEMA_VERSION,
    CaptionReferenceCorpusAudit,
    CaptionReferenceCorpusAuditor,
    ObjectPackageCorpusAudit,
    ObjectPackageCorpusAuditor,
    OpenXmlInventoryScanner,
    Phase110AcceptanceBuilder,
    Phase110AcceptanceReport,
    SemanticCandidateExtractor,
    SourceSemanticModel,
    TemplateProfileExtractor,
)


def _sample_docx(path: Path) -> Path:
    return create_minimal_docx(
        path,
        include_heading_styles=True,
        body_items=[
            ("p", "摘要", None),
            ("p", "本文围绕格式迁移展开研究。", None),
            ("p", "关键词：论文；格式；模板", None),
            ("p", "Abstract", None),
            ("p", "This paper studies deterministic thesis format migration.", None),
            ("p", "Key words: thesis; format; template", None),
            ("toc", "目录", None),
            ("p", "第1章 绪论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "这是第一节正文。", None),
            ("p", "1.1.1 国内研究现状", None),
            ("p", "这是三级小节正文。", None),
            ("p", "1.1.1.1 细分问题", None),
            ("p", "这是四级小节正文。", None),
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
            ("table", "指标\t结果", None),
            ("p", "表 1-1 实验结果", None),
            ("equation", "E=mc^2", None),
            ("p", "1.2 研究意义", "Heading2"),
            ("p", "这是第二节正文。", None),
            ("p", "参考文献", None),
            ("p", "[1] 张三. 示例文献.", None),
        ],
        header_text="学校论文页眉",
        footer_text="第 1 页",
    )


def test_template_profile_extractor_builds_profile_atlas_and_slots(tmp_path: Path):
    docx = _sample_docx(tmp_path / "template.docx")
    inventory = OpenXmlInventoryScanner().scan(docx, document_id="template")

    profile, atlas, slots = TemplateProfileExtractor().extract(
        inventory,
        profile_out=tmp_path / "template_profile.json",
        style_atlas_out=tmp_path / "style_atlas.json",
        slots_out=tmp_path / "template_slots.json",
    )

    assert inventory.schema_version == OPENXML_INVENTORY_SCHEMA_VERSION
    assert profile.schema_version == PHASE110_TEMPLATE_PROFILE_SCHEMA_VERSION
    assert atlas.schema_version == STYLE_ATLAS_SCHEMA_VERSION
    assert slots["schema_version"].endswith("template_slots.v1")
    assert profile.summary["section_count"] == 1
    assert profile.summary["header_footer_part_count"] == 2
    assert atlas.role_styles["heading_1"] == "Heading1"
    assert atlas.role_styles["heading_2"] == "Heading2"
    assert profile.summary["effective_format_role_count"] >= 4
    effective = profile.observed_structure["effective_formats"]
    assert effective["heading_1"]["run"]["size_half_points"] == 32
    assert effective["body"]["run"]["size_half_points"] == 24
    assert "heading_numbering" in profile.observed_structure
    assert "heading_text_patterns" in profile.observed_structure
    slot_types = {slot["slot_type"] for slot in profile.slots}
    assert {"abstract", "keywords", "toc", "body", "references", "page_rules", "header_footer"}.issubset(slot_types)
    assert profile.page["first_section_page_size"]["width_dxa"] == 11906
    assert all("<w:" not in json.dumps(profile.to_dict(), ensure_ascii=False) for _ in [0])


def test_semantic_candidate_extractor_assigns_chapter_sections_and_objects(tmp_path: Path):
    docx = _sample_docx(tmp_path / "source.docx")
    inventory = OpenXmlInventoryScanner().scan(docx, document_id="source")

    candidates, model = SemanticCandidateExtractor().extract(
        inventory,
        candidates_out=tmp_path / "semantic_candidates.json",
        model_out=tmp_path / "source_semantic_model.json",
    )
    reloaded = SourceSemanticModel.read_json(tmp_path / "source_semantic_model.json")

    assert candidates.schema_version == SEMANTIC_CANDIDATES_SCHEMA_VERSION
    assert model.schema_version == SOURCE_SEMANTIC_MODEL_SCHEMA_VERSION
    assert reloaded.summary["chapter_count"] == 1
    assert candidates.summary["role_counts"]["heading_1"] == 1
    assert candidates.summary["role_counts"]["heading_2"] == 2
    assert candidates.summary["role_counts"]["heading_3"] == 1
    assert candidates.summary["role_counts"]["heading_4"] == 1
    assert candidates.summary["role_counts"]["abstract_heading"] == 2
    assert candidates.summary["role_counts"]["figure_caption"] == 1
    assert candidates.summary["role_counts"]["table_object"] == 1
    assert candidates.summary["role_counts"]["reference_item"] == 1

    chapter = model.body["chapters"][0]
    assert chapter["title"] == "第1章 绪论"
    assert [section["title"] for section in chapter["sections"]] == ["1.1 研究背景", "1.2 研究意义"]
    first_section_roles = [block["role"] for block in chapter["sections"][0]["content_blocks"]]
    assert "body_paragraph" in first_section_roles
    subsection = chapter["sections"][0]["subsections"][0]
    assert subsection["title"] == "1.1.1 国内研究现状"
    assert [block["text_preview"] for block in subsection["content_blocks"]] == ["这是三级小节正文。"]
    fourth_level = subsection["subsections"][0]
    assert fourth_level["title"] == "1.1.1.1 细分问题"
    fourth_level_roles = [block["role"] for block in fourth_level["content_blocks"]]
    assert "body_paragraph" in fourth_level_roles
    assert "figure_object" in fourth_level_roles
    assert "table_caption" in fourth_level_roles
    coverage = model.body["section_content_coverage"]
    assert coverage["summary"]["section_node_count"] == 5
    assert coverage["summary"]["leaf_node_count"] == 2
    assert coverage["summary"]["content_block_count"] >= 8
    assert coverage["summary"]["judgment_status_counts"]["PASS"] == 5
    assert coverage["summary"]["section_content_warning_count"] == 0
    assert coverage["summary"]["direct_content_node_count"] >= 4
    first_section_coverage = next(node for node in coverage["nodes"] if node["title"] == "1.1 研究背景")
    assert first_section_coverage["descendant_content_count"] >= 7
    assert first_section_coverage["heading_path"] == ["第1章 绪论", "1.1 研究背景"]
    assert first_section_coverage["content_scope"] == "direct"
    assert first_section_coverage["judgment_status"] == "PASS"
    chapter_coverage = next(node for node in coverage["nodes"] if node["title"] == "第1章 绪论")
    assert chapter_coverage["content_scope"] == "descendant_only"
    assert chapter_coverage["judgment_reasons"] == ["content exists in descendant headings"]
    assert model.summary["section_content_scope_counts"]["descendant_only"] >= 1
    figure = next(item for item in candidates.candidates if item["role"] == "figure_object")
    assert [node["title"] for node in figure["heading_path"]] == [
        "第1章 绪论",
        "1.1 研究背景",
        "1.1.1 国内研究现状",
        "1.1.1.1 细分问题",
    ]
    assert model.references["item_count"] == 1
    assert model.front_matter["abstract_blocks"][0]["text_preview"] == "本文围绕格式迁移展开研究。"
    assert model.front_matter["additional_abstracts"][0]["heading"]["text_preview"] == "Abstract"
    assert model.front_matter["additional_abstracts"][0]["blocks"][0]["text_preview"].startswith("This paper studies")
    assert any(item["role"] == "equation_object" for item in model.objects)
    assert not any(item["role"] == "equation_object" for item in model.risky_objects)
    assert model.confidence["low_confidence_count"] >= 1
    assert "<w:" not in json.dumps(model.to_dict(), ensure_ascii=False)


def test_semantic_candidate_extractor_flags_empty_section_nodes(tmp_path: Path):
    docx = create_minimal_docx(
        tmp_path / "source-empty-section.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "1.1 空小节", "Heading2"),
            ("p", "1.2 有内容小节", "Heading2"),
            ("p", "这是第二节正文。", None),
        ],
    )
    inventory = OpenXmlInventoryScanner().scan(docx, document_id="source-empty-section")

    _, model = SemanticCandidateExtractor().extract(inventory)

    coverage = model.body["section_content_coverage"]
    empty = next(node for node in coverage["nodes"] if node["title"] == "1.1 空小节")
    assert empty["content_scope"] == "empty"
    assert empty["judgment_status"] == "WARNING"
    assert empty["judgment_reasons"] == ["no direct or descendant content under this heading"]
    assert coverage["summary"]["empty_section_node_count"] == 1
    assert coverage["summary"]["section_content_warning_count"] == 1
    assert model.summary["section_content_warning_count"] == 1
    assert model.summary["section_content_scope_counts"]["empty"] == 1


def test_caption_reference_corpus_audit_aggregates_matched_and_unresolved_refs(tmp_path: Path):
    matched = create_minimal_docx(
        tmp_path / "matched.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "如图1所示，表1列出结果。", None),
            ("p", "图1 系统结构", None),
            ("p", "表1 实验结果", None),
        ],
    )
    unresolved = create_minimal_docx(
        tmp_path / "unresolved.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "如图2所示。", None),
            ("p", "图1 系统结构", None),
        ],
    )

    report = CaptionReferenceCorpusAuditor().audit(
        [matched, unresolved],
        report_json=tmp_path / "caption-reference-corpus.json",
    )
    reloaded = CaptionReferenceCorpusAudit.read_json(tmp_path / "caption-reference-corpus.json")

    assert report.schema_version == CAPTION_REFERENCE_CORPUS_AUDIT_SCHEMA_VERSION
    assert reloaded.summary == report.summary
    assert report.status == "WARNING"
    assert report.summary["input_count"] == 2
    assert report.summary["processed"] == 2
    assert report.summary["warning_count"] == 1
    assert report.summary["figure_caption_label_count"] == 2
    assert report.summary["table_caption_label_count"] == 1
    assert report.summary["body_figure_reference_count"] == 2
    assert report.summary["body_table_reference_count"] == 1
    assert report.summary["unresolved_caption_reference_count"] == 1
    assert report.summary["unresolved_figure_reference_labels"] == ["图2"]
    assert report.documents[0]["status"] == "PASS"
    assert report.documents[1]["status"] == "WARNING"
    assert "text_preview" not in json.dumps(report.to_dict(), ensure_ascii=False)


def test_semantic_candidate_extractor_records_p2_note_comment_policy(tmp_path: Path):
    docx = _docx_with_note_and_comment_refs(tmp_path / "source-notes-comments.docx")
    inventory = OpenXmlInventoryScanner().scan(docx, document_id="source-notes-comments")

    _, model = SemanticCandidateExtractor().extract(inventory)

    assert inventory.notes_comments["footnotes"]["present"] is True
    assert inventory.notes_comments["comments"]["present"] is True
    assert model.summary["risky_object_count"] >= 4
    assert model.summary["risky_object_policy_status"] == "WARNING"
    assert model.summary["risky_object_counts"]["body_paragraph"] >= 2
    assert model.summary["risky_object_counts"]["footnotes"] == 1
    assert model.summary["risky_object_counts"]["comments"] == 1
    policy = model.metadata["risky_object_policy"]
    assert policy["action"] == "conservative_visible_anchor_only_requires_manual_or_future_part_merge"
    assert "note reference requires relationship/part merge policy" in policy["reason_counts"]
    assert "comment reference requires comments part policy" in policy["reason_counts"]


def test_phase110_cli_profile_and_semantics(tmp_path: Path):
    from tools.cli import main

    docx = _sample_docx(tmp_path / "cli.docx")
    inventory_json = tmp_path / "openxml_inventory.json"
    assert main(["phase110-inventory", "--input", str(docx), "--out", str(inventory_json), "--document-id", "cli-doc"]) == 0

    profile_out = tmp_path / "template_profile.json"
    style_atlas_out = tmp_path / "style_atlas.json"
    slots_out = tmp_path / "template_slots.json"
    assert (
        main(
            [
                "phase110-template-profile",
                "--inventory",
                str(inventory_json),
                "--profile-out",
                str(profile_out),
                "--style-atlas-out",
                str(style_atlas_out),
                "--slots-out",
                str(slots_out),
            ]
        )
        == 0
    )

    candidates_out = tmp_path / "semantic_candidates.json"
    model_out = tmp_path / "source_semantic_model.json"
    assert (
        main(
            [
                "phase110-source-semantics",
                "--inventory",
                str(inventory_json),
                "--candidates-out",
                str(candidates_out),
                "--model-out",
                str(model_out),
            ]
        )
        == 0
    )
    assert json.loads(profile_out.read_text(encoding="utf-8"))["schema_version"] == PHASE110_TEMPLATE_PROFILE_SCHEMA_VERSION
    assert json.loads(style_atlas_out.read_text(encoding="utf-8"))["schema_version"] == STYLE_ATLAS_SCHEMA_VERSION
    assert json.loads(model_out.read_text(encoding="utf-8"))["summary"]["chapter_count"] == 1


def test_phase110_cli_caption_corpus_audit(tmp_path: Path):
    from tools.cli import main

    docx = create_minimal_docx(
        tmp_path / "caption-cli.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "如表1所示。", None),
            ("p", "表1 结果", None),
        ],
    )
    report = tmp_path / "caption-cli-report.json"

    assert main(["phase110-caption-corpus-audit", "--input", str(docx), "--report", str(report)]) == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["schema_version"] == CAPTION_REFERENCE_CORPUS_AUDIT_SCHEMA_VERSION
    assert data["status"] == "PASS"
    assert data["summary"]["table_caption_label_count"] == 1
    assert data["summary"]["body_table_reference_count"] == 1


def test_object_package_corpus_audit_detects_nested_chart_sidecars(tmp_path: Path):
    chart_docx = _docx_with_chart_embedding_chain(tmp_path / "chart-chain.docx")
    plain_docx = create_minimal_docx(
        tmp_path / "plain.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "普通正文。", None),
        ],
    )

    report = ObjectPackageCorpusAuditor().audit(
        [chart_docx, plain_docx],
        report_json=tmp_path / "object-package-corpus.json",
    )
    reloaded = ObjectPackageCorpusAudit.read_json(tmp_path / "object-package-corpus.json")

    assert report.schema_version == OBJECT_PACKAGE_CORPUS_AUDIT_SCHEMA_VERSION
    assert reloaded.summary == report.summary
    assert report.status == "WARNING"
    assert report.summary["input_count"] == 2
    assert report.summary["processed"] == 2
    assert report.summary["warning_count"] == 1
    assert report.summary["family_counts"]["charts"] == 1
    assert report.summary["family_counts"]["embeddings"] == 1
    assert report.summary["sidecar_relationship_part_count"] == 1
    assert report.summary["nested_relationship_count"] == 1
    assert report.summary["documents_needing_nested_part_merge"] == ["doc-0001"]
    assert report.documents[0]["sidecar_relationship_parts"][0]["object_target_families"]["embeddings"] == 1
    assert "text_preview" not in json.dumps(report.to_dict(), ensure_ascii=False)


def test_phase110_cli_object_package_corpus_audit(tmp_path: Path):
    from tools.cli import main

    docx = _docx_with_chart_embedding_chain(tmp_path / "object-package-cli.docx")
    report = tmp_path / "object-package-cli-report.json"

    assert main(["phase110-object-package-corpus-audit", "--input", str(docx), "--report", str(report)]) == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["schema_version"] == OBJECT_PACKAGE_CORPUS_AUDIT_SCHEMA_VERSION
    assert data["status"] == "WARNING"
    assert data["summary"]["family_counts"]["charts"] == 1
    assert data["summary"]["sidecar_relationship_part_count"] == 1


def test_phase110_acceptance_rollup_requires_section_judgments_and_artifacts(tmp_path: Path):
    pipeline_dir = tmp_path / "phase110-pipeline"
    pipeline_dir.mkdir()
    formatted = create_minimal_docx(pipeline_dir / "formatted.docx", include_heading_styles=True)
    source_model = {
        "schema_version": SOURCE_SEMANTIC_MODEL_SCHEMA_VERSION,
        "summary": {"section_node_count": 2},
        "body": {
            "section_content_coverage": {
                "nodes": [
                    {
                        "node_id": "section-1",
                        "title": "第1章 绪论",
                        "content_scope": "direct",
                        "judgment_status": "PASS",
                    },
                    {
                        "node_id": "section-2",
                        "title": "1.1 研究背景",
                        "content_scope": "direct",
                        "judgment_status": "PASS",
                    },
                ]
            }
        },
    }
    (pipeline_dir / "source_semantic_model.json").write_text(
        json.dumps(source_model, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (pipeline_dir / "template_parity_report.json").write_text(
        json.dumps({"status": "PASS", "summary": {"warning_count": 0, "blocking_count": 0}}, ensure_ascii=False),
        encoding="utf-8",
    )
    (pipeline_dir / "rebuild_result.json").write_text(
        json.dumps({"status": "PASS", "summary": {}}, ensure_ascii=False),
        encoding="utf-8",
    )
    pipeline_summary = {
        "task_id": "acceptance-synthetic",
        "mode": "phase110_template_skeleton",
        "status": "PASS",
        "delivery_status": "deliverable",
        "formatted_docx": str(formatted),
        "template_parity_report": str(pipeline_dir / "template_parity_report.json"),
        "phase110_pipeline_summary": str(pipeline_dir / "phase110_pipeline_summary.json"),
        "chapter_count": 1,
        "section_node_count": 2,
        "section_content_scope_counts": {"direct": 2},
        "section_content_judgment_status_counts": {"PASS": 2},
        "empty_section_node_count": 0,
        "section_content_warning_count": 0,
        "object_count": 0,
        "figure_caption_label_count": 1,
        "table_caption_label_count": 1,
        "body_figure_reference_count": 1,
        "body_table_reference_count": 1,
        "unresolved_caption_reference_count": 0,
        "caption_reference_policy": {"status": "PASS"},
        "caption_reference_parity": {"status": "PASS"},
        "parity_warning_count": 0,
        "parity_blocking_count": 0,
        "warning_count": 0,
        "blocking_count": 0,
        "phase110": {"parity_status": "PASS", "pdf_gate_status": None},
    }
    (pipeline_dir / "phase110_pipeline_summary.json").write_text(
        json.dumps(pipeline_summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    report_path = tmp_path / "phase110-acceptance.json"
    report = Phase110AcceptanceBuilder().build(pipeline_dirs=[pipeline_dir], output_json=report_path)
    reloaded = Phase110AcceptanceReport.read_json(report_path)

    assert report.schema_version == PHASE110_ACCEPTANCE_SCHEMA_VERSION
    assert reloaded.summary == report.summary
    assert report.status == "PASS"
    assert report.deliverable is True
    assert report.summary["formatted_docx_count"] == 1
    assert report.summary["formatted_docx_zip_valid_count"] == 1
    assert report.summary["section_judgment_complete"] is True
    assert report.summary["section_node_count"] == 2
    assert report.summary["judged_section_node_count"] == 2
    assert report.summary["missing_section_judgment_count"] == 0
    assert report.summary["latest_deliverable"]["formatted_docx"] == str(formatted)
    assert report.pipelines[0]["artifact_checks"]["formatted_docx_zip_valid"] is True
    assert report.pipelines[0]["section_judgment"]["judgment_complete"] is True
    assert {gate["gate_id"] for gate in report.gates} >= {
        "formatted_docx_exists",
        "formatted_docx_zip_valid",
        "section_content_judgment_complete",
        "phase110_pipeline_status",
    }
    assert "text_preview" not in json.dumps(report.to_dict(), ensure_ascii=False)


def test_phase110_acceptance_cli_with_caption_corpus_report(tmp_path: Path):
    from tools.cli import main

    pipeline_dir = tmp_path / "phase110-pipeline"
    pipeline_dir.mkdir()
    formatted = create_minimal_docx(pipeline_dir / "formatted.docx", include_heading_styles=True)
    (pipeline_dir / "source_semantic_model.json").write_text(
        json.dumps(
            {
                "schema_version": SOURCE_SEMANTIC_MODEL_SCHEMA_VERSION,
                "body": {
                    "section_content_coverage": {
                        "nodes": [
                            {
                                "node_id": "section-1",
                                "title": "第1章 绪论",
                                "content_scope": "direct",
                                "judgment_status": "PASS",
                            }
                        ]
                    }
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (pipeline_dir / "template_parity_report.json").write_text(
        json.dumps({"status": "PASS", "summary": {}}, ensure_ascii=False),
        encoding="utf-8",
    )
    (pipeline_dir / "rebuild_result.json").write_text(json.dumps({"status": "PASS"}, ensure_ascii=False), encoding="utf-8")
    (pipeline_dir / "phase110_pipeline_summary.json").write_text(
        json.dumps(
            {
                "task_id": "acceptance-cli",
                "mode": "phase110_template_skeleton",
                "status": "PASS",
                "formatted_docx": str(formatted),
                "template_parity_report": str(pipeline_dir / "template_parity_report.json"),
                "section_node_count": 1,
                "caption_reference_policy": {"status": "PASS"},
                "phase110": {"parity_status": "PASS"},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    caption_report = tmp_path / "caption-corpus.json"
    caption_report.write_text(
        json.dumps(
            {
                "schema_version": CAPTION_REFERENCE_CORPUS_AUDIT_SCHEMA_VERSION,
                "status": "PASS",
                "summary": {
                    "input_count": 1,
                    "processed": 1,
                    "failed": 0,
                    "warning_count": 0,
                    "blocking_count": 0,
                    "figure_caption_label_count": 1,
                    "table_caption_label_count": 0,
                    "body_figure_reference_count": 1,
                    "body_table_reference_count": 0,
                    "unresolved_caption_reference_count": 0,
                    "caption_sequence_field_count": 0,
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    object_package_report = tmp_path / "object-package-corpus.json"
    object_package_report.write_text(
        json.dumps(
            {
                "schema_version": OBJECT_PACKAGE_CORPUS_AUDIT_SCHEMA_VERSION,
                "status": "WARNING",
                "summary": {
                    "input_count": 1,
                    "processed": 1,
                    "failed": 0,
                    "warning_count": 1,
                    "blocking_count": 0,
                    "package_part_count": 2,
                    "relationship_count": 2,
                    "nested_relationship_count": 1,
                    "sidecar_relationship_part_count": 1,
                    "sidecar_relationship_count": 1,
                    "family_counts": {"charts": 1, "embeddings": 1, "media": 0, "diagrams": 0},
                    "relationship_family_counts": {"charts": 1, "embeddings": 1, "media": 0, "diagrams": 0},
                    "documents_needing_nested_part_merge": ["doc-0001"],
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    report = tmp_path / "acceptance-cli.json"

    assert (
        main(
            [
                "phase110-acceptance",
                "--pipeline-dir",
                str(pipeline_dir),
                "--caption-corpus-report",
                str(caption_report),
                "--object-package-corpus-report",
                str(object_package_report),
                "--report",
                str(report),
            ]
        )
        == 0
    )
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["schema_version"] == PHASE110_ACCEPTANCE_SCHEMA_VERSION
    assert data["status"] == "WARNING"
    assert data["deliverable"] is True
    assert data["summary"]["pipeline_count"] == 1
    assert data["summary"]["external_report_count"] == 2
    assert data["summary"]["external_report_status_counts"]["WARNING"] == 1
    assert data["external_reports"][0]["status"] == "PASS"
    assert data["external_reports"][1]["kind"] == "object_package_corpus_audit"
    assert data["external_reports"][1]["status"] == "WARNING"
    assert data["external_reports"][1]["summary"]["sidecar_relationship_part_count"] == 1


def test_caption_reference_policy_accepts_chapter_level_figure_family_refs(tmp_path: Path):
    docx = create_minimal_docx(
        tmp_path / "chapter-family-ref.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("p", "1.1 研究背景", "Heading2"),
            ("p", "本章图5展示整体流程。", None),
            ("p", "图5.1 系统流程", None),
        ],
    )
    inventory = OpenXmlInventoryScanner().scan(docx, document_id="family-ref")

    _, model = SemanticCandidateExtractor().extract(inventory)

    policy = model.metadata["caption_reference_policy"]
    assert policy["figure_caption_labels"] == ["图5.1"]
    assert policy["body_figure_reference_labels"] == ["图5"]
    assert policy["unresolved_caption_reference_count"] == 0
    assert policy["status"] == "PASS"


def test_real_docx_phase110_profile_and_semantics_smoke(tmp_path: Path):
    template = Path("test_thesis/reference_template.docx")
    thesis = Path("test_thesis/source_thesis.docx")
    if not template.exists() or not thesis.exists():
        return

    template_inventory = OpenXmlInventoryScanner().scan(template, document_id="real-template")
    source_inventory = OpenXmlInventoryScanner().scan(thesis, document_id="real-source")
    profile, atlas, slots = TemplateProfileExtractor().extract(template_inventory)
    candidates, model = SemanticCandidateExtractor().extract(source_inventory)

    assert profile.summary["style_count"] > 10
    assert profile.summary["section_count"] >= 1
    assert atlas.summary["used_style_count"] >= 1
    assert slots["summary"]["slot_count"] >= 2
    assert candidates.summary["candidate_count"] > 100
    assert model.summary["chapter_count"] >= 1
    assert model.summary["object_count"] >= 1
    assert model.source_refs["body_child_count"] > 100


def _docx_with_chart_embedding_chain(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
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
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>
</w:styles>
""",
        "word/document.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第1章 绪论</w:t></w:r></w:p>
    <w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="审计图表"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart r:id="rIdChart1"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>
    <w:p><w:r><w:t>图 1-1 审计图表</w:t></w:r></w:p>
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
        "word/embeddings/oleObject1.bin": b"SYNTHETIC-OLE",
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
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>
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
