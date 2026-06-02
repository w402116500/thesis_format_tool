import json
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from tests.fixtures.docx_factory import create_minimal_docx
from tools.core.format_applier import FormatApplier
from tools.core.format_planner import FormatPlanner
from tools.core.format_verifier import FormatVerifier
from tools.core.human_review import HumanReviewGate, ReviewDecision
from tools.core.patch_builder import PatchBuilder
from tools.core.position_indexer import PositionIndexer
from tools.core.review_docx import ReviewDocxGenerator
from tools.core.template_profile import TemplateProfiler
from tools.core.thesis_analyzer import ThesisAnalyzer


def _sample_pipeline(tmp_path: Path, task_id: str = "task_review"):
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Normal"),
            ("1.1 研究背景", "Heading2"),
            ("这是正文段落。", "Normal"),
            ("图 1-1 系统结构", None),
            ("参考文献", None),
            ("[1] 张三. 示例文献.", None),
        ],
    )
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id=task_id)
    plan = FormatPlanner().create_plan(
        task_id=task_id,
        thread_id=task_id,
        profile=profile,
        structure=structure,
        position_index=position_index,
    )
    queue = HumanReviewGate().build_queue(
        task_id=task_id,
        plan=plan,
        text_previews={p.position_id: p.text_preview for p in position_index.positions},
    )
    approved = HumanReviewGate().apply_decisions(
        plan=plan,
        queue=queue,
        decisions=[ReviewDecision(review_id=item.review_id, decision="accept") for item in queue.items],
    )
    patch_set = PatchBuilder().build(plan=approved, position_index=position_index)
    apply_result = FormatApplier().apply(
        input_docx=thesis,
        output_docx=tmp_path / "formatted.docx",
        patch_set=patch_set,
        position_index=position_index,
    )
    report = FormatVerifier().verify(
        input_docx=thesis,
        formatted_docx=apply_result.output_path,
        template_profile=profile,
        patch_set=patch_set,
        apply_result=apply_result,
        position_index=position_index,
        run_ooxml_validation=False,
    )
    return position_index, patch_set, apply_result, report


def test_review_docx_generator_adds_word_comments(tmp_path: Path):
    position_index, patch_set, apply_result, report = _sample_pipeline(tmp_path)
    output = tmp_path / "review.docx"
    result_json = tmp_path / "review_result.json"

    result = ReviewDocxGenerator().generate(
        source_docx=apply_result.output_path,
        output_docx=output,
        position_index=position_index,
        patch_set=patch_set,
        apply_result=apply_result,
        report=report,
        result_json=result_json,
    )

    assert output.exists()
    assert result.summary["comment_count"] == apply_result.summary["applied"]
    assert result_json.exists()
    assert json.loads(result_json.read_text(encoding="utf-8"))["summary"]["comment_count"] == result.summary["comment_count"]
    with zipfile.ZipFile(output) as zf:
        names = set(zf.namelist())
        assert "word/comments.xml" in names
        assert "word/document.xml" in names
        comments_root = ET.fromstring(zf.read("word/comments.xml"))
        document_root = ET.fromstring(zf.read("word/document.xml"))
    comments = list(comments_root)
    assert len(comments) == result.summary["comment_count"]
    comment_text = "".join(node.text or "" for node in comments_root.iter())
    assert "位置：" in comment_text
    assert "编号 pos:" in comment_text
    assert "已按格式规则修订" in comment_text
    assert "word/document.xml" not in comment_text
    for comment in result.comments:
        assert comment.position_id in comment.text
        assert comment.position_id in comment_text
    marker_tags = [node.tag for node in document_root.iter()]
    assert any(tag.endswith("commentRangeStart") for tag in marker_tags)
    assert any(tag.endswith("commentReference") for tag in marker_tags)
