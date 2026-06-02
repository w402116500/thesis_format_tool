import json
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx
from tools.app.models import CreateTaskRequest
from tools.app.task_service import TaskService
from tools.core.template_profile import TemplateProfiler
from tools.db.database import initialize_database


def test_template_profiler_extracts_page_and_styles(tmp_path: Path):
    template = create_minimal_docx(
        tmp_path / "template.docx",
        "正文段落",
        include_heading_styles=True,
    )
    out_json = tmp_path / "format_profile.json"

    profile = TemplateProfiler().extract(template, out_json)

    assert profile.schema_version == 1
    assert profile.template_hash
    assert profile.page.width_dxa == 11906
    assert profile.page.height_dxa == 16838
    assert profile.page.margin_top_cm is not None
    assert "Normal" in profile.styles
    assert "Heading1" in profile.styles
    assert profile.styles["Normal"].font_east_asia == "宋体"
    assert profile.styles["Normal"].font_size_pt == 12
    assert profile.styles["Heading1"].outline_level == 0
    assert profile.role_candidates["body"] == "Normal"
    assert profile.role_candidates["heading_1"] == "Heading1"
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["summary"]["style_count"] >= 3


def test_task_service_profile_template_persists_profile(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(
        tmp_path / "template.docx",
        "正文段落",
        include_heading_styles=True,
    )
    thesis = create_minimal_docx(tmp_path / "thesis.docx", "论文")
    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out",
        )
    )

    profile = service.profile_template(state.task_id)

    assert profile.role_candidates["heading_1"] == "Heading1"
    with db.connection() as conn:
        profile_rows = conn.execute(
            "SELECT profile_json_path, template_hash FROM template_profiles WHERE task_id = ?",
            (state.task_id,),
        ).fetchall()
        template_rows = conn.execute("SELECT template_name, file_hash FROM templates").fetchall()
        task = conn.execute("SELECT stage, progress FROM tasks WHERE task_id = ?", (state.task_id,)).fetchone()
    assert len(profile_rows) == 1
    assert Path(profile_rows[0]["profile_json_path"]).exists()
    assert profile_rows[0]["template_hash"] == profile.template_hash
    assert len(template_rows) == 1
    assert template_rows[0]["file_hash"] == profile.template_hash
    assert task["stage"] == "profiling_template"
    assert task["progress"] == 30


def test_task_service_reuses_template_profile_by_hash(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(
        tmp_path / "template.docx",
        "正文段落",
        include_heading_styles=True,
    )
    thesis = create_minimal_docx(tmp_path / "thesis.docx", "论文")
    first = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out1",
        )
    )
    first_profile = service.profile_template(first.task_id)
    second = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out2",
        )
    )

    reused_profile = service.profile_template(second.task_id)
    second_profile_path = tmp_path / "out2" / second.task_id / "format_profile.json"

    assert reused_profile.template_hash == first_profile.template_hash
    assert second_profile_path.exists()
    with db.connection() as conn:
        profile_rows = conn.execute(
            "SELECT task_id, summary_json FROM template_profiles WHERE template_hash = ? ORDER BY created_at",
            (first_profile.template_hash,),
        ).fetchall()
        template_rows = conn.execute("SELECT file_hash, profile_id FROM templates").fetchall()
    assert len(profile_rows) == 2
    assert len(template_rows) == 1
    assert "reused_from_profile_id" in profile_rows[-1]["summary_json"]
