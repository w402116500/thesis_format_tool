import json
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx
from tools.app.models import CreateTaskRequest
from tools.app.task_service import TaskService
from tools.core.position_indexer import PositionIndexer
from tools.core.thesis_analyzer import ThesisAnalyzer
from tools.db.database import initialize_database


def _sample_thesis(path: Path) -> Path:
    return create_minimal_docx(
        path,
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Heading1"),
            ("1.1 研究背景", "Heading2"),
            ("这是正文段落。", None),
            ("图 1-1 系统结构", None),
            ("表 1-1 实验结果", None),
            ("参考文献", None),
            ("[1] 张三. 示例文献.", None),
        ],
    )


def test_thesis_analyzer_detects_roles(tmp_path: Path):
    thesis = _sample_thesis(tmp_path / "thesis.docx")
    out_json = tmp_path / "thesis_structure.json"

    structure = ThesisAnalyzer().analyze(thesis, out_json)

    roles = [p.detected_role for p in structure.paragraphs]
    assert roles[:3] == ["heading_1", "heading_2", "body"]
    assert "figure_caption" in roles
    assert "table_caption" in roles
    assert "reference_heading" in roles
    assert "reference_item" in roles
    assert structure.summary["paragraph_count"] == 7
    assert structure.summary["object_count"] == 2
    assert structure.summary["object_counts"]["figure"] == 1
    assert structure.summary["object_counts"]["table"] == 1
    assert [obj.object_type for obj in structure.objects] == ["figure", "table"]
    assert structure.objects[0].caption_paragraph_index == 3
    assert structure.objects[1].caption_paragraph_index == 4
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["summary"]["role_counts"]["heading_1"] == 1
    assert data["objects"][0]["object_type"] == "figure"


def test_position_indexer_builds_stable_positions(tmp_path: Path):
    thesis = _sample_thesis(tmp_path / "thesis.docx")
    structure = ThesisAnalyzer().analyze(thesis)
    out_json = tmp_path / "document_position_index.json"

    index = PositionIndexer().build(structure, document_id="doc1", out_json=out_json)

    assert index.schema_version == 1
    assert len(index.positions) == 9
    assert index.positions[0].position_id == "pos:heading:000000"
    assert index.positions[0].object_type == "heading"
    assert index.positions[3].object_type == "figure_caption"
    assert index.positions[-2].position_id == "pos:figure:000000"
    assert index.positions[-2].object_type == "figure"
    assert index.positions[-2].paragraph_index == 3
    assert index.positions[-1].position_id == "pos:table:000001"
    assert index.positions[-1].object_type == "table"
    assert index.positions[-1].metadata["caption_paragraph_index"] == 4
    assert "style" in index.positions[0].modifiable_fields
    assert "caption_label" in index.positions[-1].modifiable_fields
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["positions"][0]["position_id"] == "pos:heading:000000"
    assert data["positions"][-1]["metadata"]["caption_paragraph_index"] == 4


def test_thesis_analyzer_indexes_physical_drawing_and_table_objects(tmp_path: Path):
    thesis = create_minimal_docx(
        tmp_path / "objects.docx",
        include_heading_styles=True,
        body_items=[
            ("figure", "", None),
            ("p", "图 1-1 系统结构", None),
            ("table", "单元格", None),
            ("p", "表 1-1 实验结果", None),
        ],
    )

    structure = ThesisAnalyzer().analyze(thesis)
    index = PositionIndexer().build(structure, document_id="objects")

    assert structure.summary["object_counts"]["figure"] == 2
    assert structure.summary["object_counts"]["table"] == 2
    assert any(
        obj.anchor_paragraph_index == 0
        and obj.caption_paragraph_index == 0
        and obj.metadata.get("caption_bound") is True
        for obj in structure.objects
    )
    assert any(obj.anchor_paragraph_index == 0 and obj.caption_paragraph_index == 0 for obj in structure.objects)
    assert any(position.object_type == "figure" and position.paragraph_index == 0 for position in index.positions)
    assert any(position.object_type == "table" and position.paragraph_index == 1 for position in index.positions)


def test_thesis_analyzer_indexes_equation_and_header_footer_objects(tmp_path: Path):
    thesis = create_minimal_docx(
        tmp_path / "equation-header-footer.docx",
        include_heading_styles=True,
        body_items=[
            ("p", "第1章 绪论", "Heading1"),
            ("equation", "x=1", None),
        ],
        header_text="学校论文页眉",
        footer_text="第 1 页",
    )

    structure = ThesisAnalyzer().analyze(thesis)
    index = PositionIndexer().build(structure, document_id="equation-header-footer")

    assert structure.summary["object_counts"]["equation"] == 1
    assert structure.summary["object_counts"]["header_footer"] == 2
    assert any(obj.object_type == "equation" and obj.anchor_paragraph_index == 1 for obj in structure.objects)
    assert any(obj.object_type == "header_footer" and "页眉" in obj.reason for obj in structure.objects)
    assert any(position.object_type == "equation" and "numbering" in position.modifiable_fields for position in index.positions)
    assert any(
        position.object_type == "header_footer" and position.metadata["reason"].startswith("检测到")
        for position in index.positions
    )


def test_task_service_analyze_and_index_persists_results(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = _sample_thesis(tmp_path / "thesis.docx")
    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out",
        )
    )

    structure = service.analyze_thesis(state.task_id)
    index = service.build_position_index(state.task_id, structure)

    assert structure.summary["paragraph_count"] == 7
    assert index.summary["position_count"] == 9
    with db.connection() as conn:
        structure_count = conn.execute("SELECT COUNT(*) FROM thesis_structures").fetchone()[0]
        position_count = conn.execute("SELECT COUNT(*) FROM positions WHERE task_id = ?", (state.task_id,)).fetchone()[0]
        object_row = conn.execute(
            "SELECT user_location_label, metadata_json FROM positions WHERE task_id = ? AND object_type = 'table' LIMIT 1",
            (state.task_id,),
        ).fetchone()
        task = conn.execute("SELECT stage, progress FROM tasks WHERE task_id = ?", (state.task_id,)).fetchone()
    assert structure_count == 1
    assert position_count == 9
    assert object_row is not None
    assert "| meta=" not in object_row["user_location_label"]
    assert json.loads(object_row["metadata_json"])["caption_paragraph_index"] == 4
    assert task["stage"] == "indexing_positions"
    assert task["progress"] == 60
