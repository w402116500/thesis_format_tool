from pathlib import Path
import zipfile
from dataclasses import dataclass

from zipfile import BadZipFile

from tools.app.models import CreateTaskRequest, ErrorType, TaskStage, TaskStatus, WorkflowOptions
from tools.app.task_service import TaskService
from tools.db.database import initialize_database


def test_create_task_persists_task_and_documents(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = tmp_path / "template.docx"
    thesis = tmp_path / "thesis.docx"
    output_dir = tmp_path / "out"
    template.write_bytes(b"template")
    thesis.write_bytes(b"thesis")

    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=output_dir,
        )
    )

    assert state.status == TaskStatus.CREATED
    assert state.stage == TaskStage.CREATED
    assert state.progress == 0
    assert output_dir.exists()

    loaded = service.get_task_state(state.task_id)
    assert loaded is not None
    assert loaded.task_id == state.task_id
    assert loaded.message == "任务已创建"

    with db.connection() as conn:
        docs = conn.execute(
            "SELECT kind, file_hash FROM documents WHERE task_id = ? ORDER BY kind",
            (state.task_id,),
        ).fetchall()
    assert [row[0] for row in docs] == ["template", "thesis"]
    assert all(row[1] for row in docs)


def test_create_task_rejects_non_docx(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = tmp_path / "template.txt"
    thesis = tmp_path / "thesis.docx"
    template.write_text("not docx", encoding="utf-8")
    thesis.write_bytes(b"thesis")

    try:
        service.create_task(
            CreateTaskRequest(
                template_path=template,
                thesis_path=thesis,
                output_dir=tmp_path / "out",
            )
        )
    except ValueError as exc:
        assert ".docx" in str(exc)
    else:
        raise AssertionError("Expected ValueError")


def test_task_service_lists_and_clears_history_and_templates(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = tmp_path / "template.docx"
    thesis = tmp_path / "thesis.docx"
    template.write_bytes(b"template")
    thesis.write_bytes(b"thesis")

    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out",
        )
    )
    service.repos.templates.upsert(
        template_name="template",
        file_path=template,
        file_hash="hash-template",
        profile_id="profile-demo",
    )

    history = service.list_history()
    templates = service.list_templates()

    assert history and history[0].task_id == state.task_id
    assert history[0].template_name == "template.docx"
    assert templates and templates[0].template_name == "template"
    assert service.clear_templates() == 1
    assert service.list_templates() == []
    assert service.clear_history() == 1
    assert service.list_history() == []


def test_task_service_exports_redacted_diagnostic_bundle(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)

    result = service.export_diagnostic_bundle(tmp_path / "diagnostics")

    bundle = Path(result.file_path)
    assert bundle.exists()
    assert result.redacted is True
    with zipfile.ZipFile(bundle) as zf:
        names = set(zf.namelist())
    assert {"summary.json", "README.txt"}.issubset(names)
    with db.connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM diagnostics WHERE file_path = ?", (str(bundle),)).fetchone()[0]
    assert count == 1


def test_task_service_lists_and_clears_diagnostic_bundles(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    first = service.export_diagnostic_bundle(tmp_path / "diagnostics")
    missing = service.export_diagnostic_bundle(tmp_path / "diagnostics")
    Path(missing.file_path).unlink()

    diagnostics = service.list_diagnostics()
    assert len(diagnostics) == 2
    assert any(item.diagnostic_id == first.diagnostic_id and item.file_exists for item in diagnostics)
    assert any(item.diagnostic_id == missing.diagnostic_id and not item.file_exists for item in diagnostics)

    result = service.clear_diagnostics()

    assert result.records_deleted == 2
    assert result.files_deleted == 1
    assert result.files_missing == 1
    assert result.files_failed == 0
    assert not Path(first.file_path).exists()
    assert service.list_diagnostics() == []
    with db.connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM diagnostics").fetchone()[0]
    assert count == 0


def test_task_service_clears_only_whitelisted_cache_dirs(tmp_path: Path):
    db = initialize_database(tmp_path / "data" / "app.sqlite")
    service = TaskService(db=db)
    cache = tmp_path / "data" / "cache"
    smoke = tmp_path / "data" / "phase99_smoke"
    diagnostics = tmp_path / "data" / "diagnostics"
    user_output = tmp_path / "data" / "user-output"
    for folder in [cache, smoke, diagnostics, user_output]:
        folder.mkdir(parents=True)
    (cache / "a.tmp").write_bytes(b"abc")
    nested = smoke / "nested"
    nested.mkdir()
    (nested / "b.tmp").write_bytes(b"12345")
    (diagnostics / "keep.zip").write_bytes(b"diag")
    (user_output / "formatted.docx").write_bytes(b"docx")

    result = service.clear_cache_files(tmp_path / "data")

    assert result.roots_scanned == 2
    assert result.files_deleted == 2
    assert result.bytes_deleted == 8
    assert not cache.exists()
    assert not smoke.exists()
    assert (diagnostics / "keep.zip").exists()
    assert (user_output / "formatted.docx").exists()
    assert db.db_path.exists()


def test_run_workflow_can_cancel_at_safe_point(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = tmp_path / "template.docx"
    thesis = tmp_path / "thesis.docx"
    template.write_bytes(b"template")
    thesis.write_bytes(b"thesis")

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=tmp_path / "out"),
        WorkflowOptions(cancel_check=lambda: True),
    )

    assert result.status == TaskStatus.CANCELLED
    assert result.summary["cancelled"] is True
    assert "原文件未被覆盖" in result.message
    state = service.get_task_state(result.task_id)
    assert state is not None
    assert state.status == TaskStatus.CANCELLED
    assert state.stage == TaskStage.FAILED
    assert state.outputs["formatted_docx"] is None


def test_run_workflow_phase111_routes_to_pipeline_and_registers_outputs(tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = tmp_path / "template.docx"
    thesis = tmp_path / "thesis.docx"
    template.write_bytes(b"template-docx")
    thesis.write_bytes(b"thesis-docx")
    captured: dict[str, object] = {}
    progress_events: list[object] = []

    @dataclass(frozen=True)
    class FakePhase111Result:
        status: str
        task_id: str
        output_dir: str
        summary: dict
        artifacts: dict

        def to_dict(self) -> dict:
            return {
                "status": self.status,
                "task_id": self.task_id,
                "output_dir": self.output_dir,
                "summary": self.summary,
                "artifacts": self.artifacts,
            }

    def fake_run_phase111_pipeline(**kwargs):
        captured.update(kwargs)
        if kwargs.get("progress_callback"):
            kwargs["progress_callback"](
                {
                    "message": "fake pipeline render",
                    "progress": 66,
                    "stage": TaskStage.APPLYING.value,
                    "detail": "render=PASS",
                }
            )
        task_dir = Path(kwargs["output_dir"]) / str(kwargs["task_id"])
        task_dir.mkdir(parents=True, exist_ok=True)
        formatted = task_dir / "formatted.docx"
        formatted.write_bytes(b"fake-formatted-docx")
        pdf = task_dir / "formatted.pdf"
        pdf.write_bytes(b"%PDF-FAKE")
        normalized = task_dir / "normalized_md"
        normalized.mkdir()
        template_extracted = task_dir / "template_extracted"
        template_extracted.mkdir()
        template_profile = template_extracted / "template_profile.json"
        template_profile.write_text("{}", encoding="utf-8")
        cover_mapping = template_extracted / "cover_mapping.json"
        cover_mapping.write_text("{}", encoding="utf-8")
        round_dir = task_dir / "render_rounds" / "round_1"
        visual_dir = round_dir / "visual_qa"
        visual_dir.mkdir(parents=True)
        structural_qa = round_dir / "structural_qa.json"
        structural_qa.write_text("{}", encoding="utf-8")
        visual_qa = visual_dir / "visual_qa.json"
        visual_qa.write_text("{}", encoding="utf-8")
        summary = {
            "status": "PASS",
            "package_validation_status": "PASS",
            "render_status": "PASS",
            "structural_qa_status": "PASS",
            "visual_qa_status": "PASS",
            "ai_mode": kwargs["ai_mode"],
            "cover_mapping_mode": kwargs["cover_mapping_mode"],
            "cover_mapping_source": "gemini",
            "front_template_mode": "reference_cover_ai_mapped",
            "front_slot_count": 4,
            "front_slot_roles": ["cover", "abstract_cn", "toc", "body"],
            "front_slot_cover_detected": True,
            "front_slot_toc_detected": True,
            "front_matter_boundary_policy": "page_break",
            "body_start_break_policy": "section_break_next_page",
            "between_chapters_boundary_policy": "page_break",
            "toc_static_entry_count": 2,
            "toc_static_pageref_count": 2,
            "toc_bookmark_target_count": 2,
            "chapter_count": 1,
            "table_count": 0,
            "image_count": 0,
            "equation_count": 0,
        }
        artifacts = {
            "formatted_docx": str(formatted),
            "formatted_pdf": str(pdf),
            "normalized_md": str(normalized),
            "template_profile": str(template_profile),
            "cover_mapping": str(cover_mapping),
            "structural_qa": str(structural_qa),
            "visual_qa": str(visual_qa),
        }
        result = FakePhase111Result("PASS", str(kwargs["task_id"]), str(task_dir), summary, artifacts)
        (task_dir / "phase111_pipeline_summary.json").write_text(
            __import__("json").dumps(result.to_dict(), ensure_ascii=False),
            encoding="utf-8",
        )
        (Path(kwargs["output_dir"]) / "latest-output.json").write_text(
            __import__("json").dumps({**result.to_dict(), "pipeline_summary": str(task_dir / "phase111_pipeline_summary.json")}, ensure_ascii=False),
            encoding="utf-8",
        )
        return result

    monkeypatch.setattr("tools.app.task_service.run_phase111_pipeline", fake_run_phase111_pipeline)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=tmp_path / "out"),
        WorkflowOptions(
            auto_fix=True,
            check_only=False,
            phase111_rebuild=True,
            phase111_ai_mode="gemini",
            phase111_cover_mapping_mode="gemini",
            phase111_collect_vision_evidence=True,
            phase111_gemini_visual_qa=True,
            phase111_max_repair_rounds=2,
            visual_qa=True,
            progress_callback=progress_events.append,
        ),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.summary["mode"] == "phase111_ai_first"
    assert result.summary["front_slot_count"] == 4
    assert result.summary["front_slot_cover_detected"] is True
    assert result.summary["front_slot_toc_detected"] is True
    assert result.summary["front_matter_boundary_policy"] == "page_break"
    assert result.summary["body_start_break_policy"] == "section_break_next_page"
    assert result.summary["toc_static_pageref_count"] == 2
    assert result.summary["toc_bookmark_target_count"] == 2
    assert result.formatted_docx and Path(result.formatted_docx).exists()
    assert captured["ai_mode"] == "gemini"
    assert captured["cover_mapping_mode"] == "gemini"
    assert captured["collect_vision_evidence"] is True
    assert captured["gemini_visual_qa"] is True
    assert captured["max_repair_rounds"] == 2
    assert callable(captured["progress_callback"])
    assert any(getattr(event, "message", "") == "任务已创建，准备进入 Phase111 AI-first 重建" for event in progress_events)
    assert any(getattr(event, "message", "") == "fake pipeline render" for event in progress_events)
    assert any(getattr(event, "stage", "") == TaskStage.REPORTING.value for event in progress_events)
    assert any(getattr(event, "progress", 0) == 100 for event in progress_events)
    state = service.get_task_state(result.task_id)
    assert state is not None
    assert state.outputs["formatted_pdf"] is not None
    assert state.outputs["phase111_pipeline_summary"] is not None
    assert state.outputs["phase111_latest_output"] == str(tmp_path / "out" / "latest-output.json")
    assert state.outputs["phase111_structural_qa"] is not None
    assert state.outputs["phase111_visual_qa"] is not None
    latest_payload = __import__("json").loads((tmp_path / "out" / "latest-output.json").read_text(encoding="utf-8"))
    assert latest_payload["phase111"]["front_slot_count"] == 4
    assert latest_payload["phase111"]["front_slot_cover_detected"] is True
    assert latest_payload["phase111"]["front_slot_toc_detected"] is True
    assert latest_payload["phase111"]["front_matter_boundary_policy"] == "page_break"
    assert latest_payload["phase111"]["body_start_break_policy"] == "section_break_next_page"
    assert latest_payload["phase111"]["toc_static_entry_count"] == 2
    assert latest_payload["phase111"]["toc_static_pageref_count"] == 2
    assert latest_payload["phase111"]["toc_bookmark_target_count"] == 2


def test_workflow_error_type_classification():
    service = TaskService()

    assert service._workflow_error_type(BadZipFile("bad zip")) == ErrorType.DOCX_CORRUPTION_RISK.value
    assert service._workflow_error_type(TimeoutError("timeout")) == ErrorType.RETRYABLE_ERROR.value
    assert service._workflow_error_type(RuntimeError("Chat model returned invalid JSON")) == ErrorType.MODEL_ERROR.value
    assert service._workflow_error_type(FileNotFoundError("missing")) == ErrorType.USER_ACTION_REQUIRED.value
    assert service._workflow_error_type(RuntimeError("boom")) == ErrorType.SYSTEM_ERROR.value


def test_workflow_error_message_guides_retry_for_model_and_timeout():
    service = TaskService()

    assert "可重试" in service._workflow_error_message(TimeoutError("timeout"))
    assert "模型调用失败" in service._workflow_error_message(RuntimeError("openai failed"))
