import json
from pathlib import Path

from tools.phase111 import (
    PHASE111_MANIFEST_SCHEMA_VERSION,
    PHASE111_REPAIR_PLAN_SCHEMA_VERSION,
    Phase111Manifest,
    Phase111PackageValidator,
    Phase111RepairPlan,
    Phase111TemplateProfile,
    create_sample_markdown_package,
    create_task_workspace,
)
from tools.phase111.schemas import RepairAction


def test_phase111_manifest_round_trips_default_contract(tmp_path: Path):
    manifest = Phase111Manifest(
        chapter_order=["01-绪论.md", "02-系统设计.md", "REFERENCES.md"],
    )
    out = manifest.write_json(tmp_path / "manifest.json")

    reloaded = Phase111Manifest.read_json(out)

    assert reloaded.schema_version == PHASE111_MANIFEST_SCHEMA_VERSION
    assert reloaded.toc.render_mode == "word_toc_field"
    assert reloaded.pagination_policy.front_matter == "page_break"
    assert reloaded.pagination_policy.between_chapters == "page_break"
    assert reloaded.table_policy.default_border_model == "three_line_table"
    assert reloaded.section_policy.front_slots["mode"] == "template_profile_order"
    assert reloaded.section_policy.cover.source == "reference_cover_ai_mapped"
    assert reloaded.section_policy.cover.header_footer == "none"
    assert reloaded.section_policy.abstract_cn.source == "template_cn_abstract_section"
    assert reloaded.section_policy.abstract_en.source == "template_en_abstract_section"
    assert reloaded.section_policy.toc.render_mode == "word_toc_field_with_static_fallback"
    assert reloaded.section_policy.body.header_footer_donor == "template_first_chapter_section"
    assert reloaded.reference_policy.content_edit == "forbidden"
    assert reloaded.equation_policy.mode == "weak_preserve"


def test_phase111_manifest_reads_legacy_section_policy_contract(tmp_path: Path):
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": PHASE111_MANIFEST_SCHEMA_VERSION,
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
                "section_policy": {
                    "front_template": {
                        "source": "source_before_cn_abstract",
                        "preserve": True,
                    },
                    "body": {
                        "start_at": "chapter_1",
                        "start_break": "section_break_next_page",
                        "header_footer_donor": "template_first_chapter_section",
                    },
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    manifest = Phase111Manifest.read_json(path)

    assert manifest.section_policy.front_template.source == "source_before_cn_abstract"
    assert manifest.section_policy.cover.source == "source_before_cn_abstract"
    assert manifest.section_policy.cover.header_footer == "none"
    assert manifest.section_policy.abstract_cn.source == "template_cn_abstract_section"
    assert manifest.section_policy.toc.source == "template_toc_section"
    assert manifest.section_policy.body.source == "template_first_chapter_section"


def test_phase111_manifest_round_trips_expanded_section_policy(tmp_path: Path):
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": PHASE111_MANIFEST_SCHEMA_VERSION,
                "chapter_order": ["01-绪论.md", "REFERENCES.md"],
                "pagination_policy": {"front_matter": "section_break_next_page"},
                "section_policy": {
                    "front_slots": {
                        "mode": "template_profile_order",
                        "render_expected_roles": True,
                        "boundary_policy": "page_or_section_break_between_slots",
                    },
                    "cover": {"source": "reference_cover_ai_mapped", "header_footer": "none", "page_number": "none"},
                    "abstract_cn": {"source": "template_cn_abstract_section", "page_number": "roman"},
                    "abstract_en": {"source": "template_en_abstract_section", "page_number": "roman"},
                    "toc": {"source": "template_toc_section", "render_mode": "word_toc_field_with_static_fallback"},
                    "body": {"source": "template_first_chapter_section", "page_number": "arabic_restart"},
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    manifest = Phase111Manifest.read_json(path)
    out = manifest.write_json(tmp_path / "manifest_roundtrip.json")
    payload = json.loads(out.read_text(encoding="utf-8"))

    assert payload["pagination_policy"]["front_matter"] == "section_break_next_page"
    assert payload["section_policy"]["front_slots"]["boundary_policy"] == "page_or_section_break_between_slots"
    assert payload["section_policy"]["cover"]["page_number"] == "none"
    assert payload["section_policy"]["abstract_cn"]["page_number"] == "roman"
    assert payload["section_policy"]["toc"]["render_mode"] == "word_toc_field_with_static_fallback"
    assert payload["section_policy"]["body"]["page_number"] == "arabic_restart"


def test_phase111_template_profile_reads_legacy_without_front_slots():
    profile = Phase111TemplateProfile.from_dict(
        {
            "source_template_docx": "template.docx",
            "front_template": {
                "mode": "before_cn_abstract",
                "path": "front_matter_template.docx",
            },
            "section_profiles": {
                "body": {"donor": "template_first_chapter_section"},
            },
        }
    )

    assert profile.source_template_docx == "template.docx"
    assert profile.front_template["mode"] == "before_cn_abstract"
    assert profile.front_slot_profile == {}
    assert profile.section_profiles["body"]["donor"] == "template_first_chapter_section"


def test_phase111_sample_package_validates(tmp_path: Path):
    package_dir = create_sample_markdown_package(tmp_path / "normalized_md")

    report = Phase111PackageValidator().validate(package_dir, out_json=tmp_path / "package_validation.json")
    saved = json.loads((tmp_path / "package_validation.json").read_text(encoding="utf-8"))

    assert report.status == "PASS"
    assert report.summary["blocking_count"] == 0
    assert saved["schema_version"] == "phase111_package_validation.v1"
    assert (package_dir / "00-摘要.md").is_file()
    assert (package_dir / "00-Abstract.md").is_file()
    assert (package_dir / "01-绪论.md").is_file()
    assert (package_dir / "REFERENCES.md").is_file()


def test_phase111_package_validator_blocks_missing_chapter(tmp_path: Path):
    package_dir = create_sample_markdown_package(tmp_path / "normalized_md")
    (package_dir / "01-绪论.md").unlink()

    report = Phase111PackageValidator().validate(package_dir)

    assert report.status == "FAIL"
    assert any(issue.code == "chapter_file_not_found" for issue in report.issues)


def test_phase111_package_validator_blocks_unindexed_placeholders(tmp_path: Path):
    package_dir = create_sample_markdown_package(tmp_path / "normalized_md")
    chapter = package_dir / "01-绪论.md"
    chapter.write_text(
        "# 第1章 绪  论\n\n[[TABLE:table_missing]]\n\n[[EQUATION:eq_missing]]\n",
        encoding="utf-8",
    )

    report = Phase111PackageValidator().validate(package_dir)

    assert report.status == "FAIL"
    codes = {issue.code for issue in report.issues}
    assert "table_placeholder_unindexed" in codes
    assert "equation_placeholder_unindexed" in codes


def test_phase111_task_workspace_creates_expected_directories(tmp_path: Path):
    workspace = create_task_workspace(tmp_path, task_id="task_unit")

    assert workspace.root == tmp_path / "task_unit"
    assert (workspace.source_extracted / "pages").is_dir()
    assert (workspace.source_extracted / "assets" / "images").is_dir()
    assert (workspace.template_extracted / "pages").is_dir()
    assert (workspace.ai / "prompts").is_dir()
    assert (workspace.normalized_md / "assets" / "tables").is_dir()
    assert (workspace.render_rounds).is_dir()


def test_phase111_repair_plan_whitelist_allows_format_targets():
    plan = Phase111RepairPlan(
        round=1,
        repairs=[
            RepairAction(
                issue="第2章没有新页开始",
                target="pagination_policy.between_chapters",
                action="set",
                value="page_break",
                severity="blocking",
            ),
            RepairAction(
                issue="图题未居中",
                target="figure_style_profile.caption_align",
                action="set",
                value="center",
            ),
        ],
    )

    assert plan.schema_version == PHASE111_REPAIR_PLAN_SCHEMA_VERSION
    assert plan.validation_issues() == []


def test_phase111_repair_plan_blocks_content_targets():
    plan = Phase111RepairPlan(
        repairs=[
            RepairAction(
                issue="英文题名较短",
                target="title_text.english",
                action="set",
                value="Design and Implementation of ...",
            ),
            RepairAction(
                issue="正文润色",
                target="content.paragraphs[0]",
                action="rewrite",
                value="new text",
            ),
        ],
    )

    issues = plan.validation_issues()

    assert len(issues) >= 2
    assert any(issue.code == "repair_target_not_allowed" for issue in issues)
    assert any(issue.code == "repair_target_forbidden" for issue in issues)
    assert any(issue.code == "repair_action_not_allowed" for issue in issues)
