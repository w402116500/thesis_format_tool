import hashlib
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from tests.fixtures.docx_factory import create_minimal_docx
from tools.core.position_edit import (
    POSITION_EDIT_PLAN_SCHEMA_VERSION,
    PositionEditExecutor,
    PositionEditPlan,
    PositionEditPlanner,
)
from tools.core.position_indexer import PositionIndexer
from tools.core.template_profile import NS, _attr, _read_xml
from tools.core.thesis_analyzer import ThesisAnalyzer


def _paragraph_styles(docx: Path) -> list[str | None]:
    with zipfile.ZipFile(docx) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body = root.find("w:body", NS)
    assert body is not None
    styles: list[str | None] = []
    for paragraph in body.findall("w:p", NS):
        text = "".join(t.text or "" for t in paragraph.findall(".//w:t", NS))
        if text.strip():
            styles.append(_attr(paragraph.find("w:pPr/w:pStyle", NS), "val"))
    return styles


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_position_edit_plan_roundtrip_and_executor_apply_style(tmp_path: Path) -> None:
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Normal"),
            ("这是正文段落。", "Normal"),
        ],
    )
    before_hash = _sha256(thesis)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="doc1")
    position = position_index.positions[0]

    plan = PositionEditPlanner().create_plan(
        task_id="task_demo",
        edit_request_id="editreq_demo",
        position=position,
        user_intent="改成一级标题",
    )
    plan_path = tmp_path / "position_edit_plan.json"
    plan.write_json(plan_path)
    loaded = PositionEditPlan.read_json(plan_path)

    assert loaded.schema_version == POSITION_EDIT_PLAN_SCHEMA_VERSION
    assert loaded.position_id == "pos:heading:000000"
    assert loaded.operations[0].parameters["style_id"] == "Heading1"
    assert "deterministic FormatApplier" in " ".join(loaded.safety_checks)

    output = tmp_path / "edited.docx"
    result = PositionEditExecutor().execute(
        plan=loaded,
        input_docx=thesis,
        output_docx=output,
        position_index=position_index,
        result_json=tmp_path / "apply_result.json",
    )

    assert result.summary["failed"] == 0
    assert result.summary["applied"] == 1
    assert output.exists()
    assert _sha256(thesis) == before_hash
    assert _paragraph_styles(output)[0] == "Heading1"
    assert _paragraph_styles(thesis)[0] == "Normal"


def test_position_edit_rejects_unsupported_object_type(tmp_path: Path) -> None:
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        body_items=[
            ("equation", "x=1", None),
        ],
    )
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="doc1")
    equation_position = next(position for position in position_index.positions if position.object_type == "equation")

    try:
        PositionEditPlanner().create_plan(
            task_id="task_demo",
            edit_request_id="editreq_demo",
            position=equation_position,
            user_intent="修改公式格式",
        )
    except ValueError as exc:
        assert "not safely editable" in str(exc)
    else:
        raise AssertionError("Expected unsupported object type to be rejected")
