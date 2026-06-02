from pathlib import Path
import json
import zipfile

from tools.diagnostics.diagnostic_bundle import DiagnosticBundleExporter
from tools.environment.provider_capabilities import probe_provider_capabilities
from tools.environment.preflight import PreflightChecker
from tools.db.database import initialize_database
from tools.app.models import CreateTaskRequest, WorkflowOptions
from tools.app.task_service import TaskService
from tests.fixtures.docx_factory import create_minimal_docx


def test_preflight_reports_blocking_checks_for_project_root():
    report = PreflightChecker(Path.cwd()).run()
    check_names = {check.name for check in report.checks}
    assert "docx_tool" in check_names
    assert "sqlite" in check_names
    assert "model_config" in check_names
    assert "za_gemini_config" in check_names
    assert "data_dir" in check_names


def test_preflight_model_config_reads_env_file_without_exposing_secret(tmp_path: Path, monkeypatch):
    for key in ["CHAT_MODEL_PROVIDER", "CHAT_MODEL_NAME", "CHAT_MODEL_API_KEY", "CHAT_MODEL_BASE_URL"]:
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        "CHAT_MODEL_PROVIDER=deepseek\n"
        "CHAT_MODEL_NAME=deepseek-v4-flash\n"
        "CHAT_MODEL_API_KEY=secret-value\n"
        "CHAT_MODEL_BASE_URL=https://example.invalid\n",
        encoding="utf-8",
    )

    report = PreflightChecker(tmp_path).run()
    model = next(check for check in report.checks if check.name == "model_config")

    assert model.ok is True
    assert "deepseek/deepseek-v4-flash" in model.message
    assert "secret-value" not in model.message


def test_preflight_za_gemini_config_reads_env_file_without_exposing_secret(tmp_path: Path, monkeypatch):
    for key in ["ZA_GEMINI_BASE_URL", "ZA_GEMINI_API_KEY", "ZA_GEMINI_MODEL_NAME"]:
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        "ZA_GEMINI_BASE_URL=https://gateway.example.invalid/v1\n"
        "ZA_GEMINI_API_KEY=gemini-secret-value\n"
        "ZA_GEMINI_MODEL_NAME=gemini-3-flash-preview\n",
        encoding="utf-8",
    )

    report = PreflightChecker(tmp_path).run()
    check = next(check for check in report.checks if check.name == "za_gemini_config")

    assert check.ok is True
    assert "gemini-3-flash-preview" in check.message
    assert "gemini-secret-value" not in check.message


def test_provider_capability_probe_is_user_readable_and_redacted(tmp_path: Path, monkeypatch):
    for key in [
        "CHAT_MODEL_PROVIDER",
        "CHAT_MODEL_NAME",
        "CHAT_MODEL_API_KEY",
        "CHAT_MODEL_BASE_URL",
        "ZA_GEMINI_BASE_URL",
        "ZA_GEMINI_API_KEY",
        "ZA_GEMINI_MODEL_NAME",
    ]:
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        "CHAT_MODEL_PROVIDER=deepseek\n"
        "CHAT_MODEL_NAME=deepseek-v4-flash\n"
        "CHAT_MODEL_API_KEY=deepseek-secret\n"
        "CHAT_MODEL_BASE_URL=https://deepseek.example.invalid\n"
        "ZA_GEMINI_BASE_URL=https://gemini.example.invalid/v1\n"
        "ZA_GEMINI_API_KEY=gemini-secret\n"
        "ZA_GEMINI_MODEL_NAME=gemini-3-flash-preview\n",
        encoding="utf-8",
    )

    snapshot = probe_provider_capabilities(project_root=tmp_path)
    payload = json.dumps(snapshot.to_dict(), ensure_ascii=False)
    names = {capability.provider_name for capability in snapshot.capabilities}

    assert {"deepseek_text_agent", "zatechs_gemini_visual", "word_com_pdf", "libreoffice_pdf", "pdf_gate"} <= names
    assert "deepseek-v4-flash" in payload
    assert "gemini-3-flash-preview" in payload
    assert "deepseek-secret" not in payload
    assert "gemini-secret" not in payload
    assert "api_key_present" in payload


def test_task_service_refreshes_and_persists_provider_capabilities_without_secret(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CHAT_MODEL_PROVIDER", "deepseek")
    monkeypatch.setenv("CHAT_MODEL_NAME", "deepseek-v4-flash")
    monkeypatch.setenv("CHAT_MODEL_API_KEY", "phase98-secret")
    monkeypatch.setenv("CHAT_MODEL_BASE_URL", "https://deepseek.example.invalid")
    monkeypatch.delenv("ZA_GEMINI_API_KEY", raising=False)
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)

    state = service.refresh_provider_capabilities()
    latest = service.latest_provider_capabilities()

    assert state.capabilities
    assert latest is not None
    assert any(capability.provider_name == "deepseek_text_agent" for capability in latest.capabilities)
    with db.connection() as conn:
        rows = conn.execute("SELECT capability_json, error_message FROM provider_capabilities").fetchall()
    stored = json.dumps([dict(row) for row in rows], ensure_ascii=False)
    assert "phase98-secret" not in stored
    assert "deepseek-v4-flash" in stored


def test_preflight_checks_selected_output_dir_writable(tmp_path: Path):
    output_dir = tmp_path / "selected-output"

    report = PreflightChecker(Path.cwd()).run(output_dir=output_dir)
    output_check = next(check for check in report.checks if check.name == "output_dir")

    assert output_check.ok is True
    assert output_dir.is_dir()
    assert not (output_dir / ".write_test").exists()


def test_runtime_paths_support_source_and_packaged_modes(monkeypatch, tmp_path: Path):
    import tools.runtime_paths as runtime_paths

    monkeypatch.setenv("THESIS_FORMAT_TOOL_ROOT", str(tmp_path / "bundle"))
    monkeypatch.setenv("THESIS_FORMAT_TOOL_DATA_DIR", str(tmp_path / "user-data"))

    assert runtime_paths.project_root() == (tmp_path / "bundle").resolve()
    assert runtime_paths.user_data_dir() == (tmp_path / "user-data").resolve()


def test_diagnostic_bundle_is_redacted_zip(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    exporter = DiagnosticBundleExporter(db=db, project_root=Path.cwd())
    result = exporter.export(output_dir=tmp_path / "diagnostics")

    bundle = Path(result.file_path)
    assert bundle.exists()
    assert result.redacted is True
    with zipfile.ZipFile(bundle) as zf:
        assert "summary.json" in zf.namelist()
        summary = json.loads(zf.read("summary.json").decode("utf-8"))
    assert summary["redacted"] is True
    assert "preflight" in summary


def test_task_diagnostic_bundle_includes_redacted_snapshot_and_intermediates(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Normal"),
            ("1.1 研究背景", "Heading2"),
            ("这是正文段落，不应在诊断包中以完整正文形式出现。", "Normal"),
        ],
    )
    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=tmp_path / "out"),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )

    exporter = DiagnosticBundleExporter(db=db, project_root=Path.cwd())
    bundle_result = exporter.export(output_dir=tmp_path / "diagnostics", task_id=result.task_id)

    with zipfile.ZipFile(bundle_result.file_path) as zf:
        names = set(zf.namelist())
        summary = json.loads(zf.read("summary.json").decode("utf-8"))
        snapshot = json.loads(zf.read("task_snapshot.redacted.json").decode("utf-8"))
        position_index = json.loads(zf.read("intermediate/document_position_index.json").decode("utf-8"))
        all_text = "\n".join(
            zf.read(name).decode("utf-8", errors="replace")
            for name in names
            if name.endswith((".json", ".txt"))
        )

    assert "preflight.json" in names
    assert "task_snapshot.redacted.json" in names
    assert "intermediate/format_profile.json" in names
    assert "intermediate/document_position_index.json" in names
    assert "intermediate/report.json" in names
    assert not any(name.endswith(".docx") for name in names)
    assert summary["task"]["task_id"] == result.task_id
    assert summary["task_snapshot"]["position_summary"]["total"] >= 1
    assert snapshot["task"]["task_id"] == result.task_id
    assert position_index["schema_version"] == 1
    assert "CHAT_MODEL_API_KEY" not in all_text
    assert "replace-with-your-api-key" not in all_text
    assert "w:document" not in all_text
    assert "这是正文段落，不应在诊断包中以完整正文形式出现。" not in all_text


def test_diagnostic_redaction_handles_secret_and_prompt_keys(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(tmp_path / "thesis.docx", include_heading_styles=True)
    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=tmp_path / "out"),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    task_dir = tmp_path / "out" / result.task_id
    (task_dir / "format_plan.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "api_key": "super-secret-key",
                "raw_prompt": "full prompt should not be exported",
                "raw_ooxml": "<w:document>secret</w:document>",
                "text_preview": "x" * 120,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    bundle_result = DiagnosticBundleExporter(db=db, project_root=Path.cwd()).export(
        output_dir=tmp_path / "diagnostics",
        task_id=result.task_id,
    )

    with zipfile.ZipFile(bundle_result.file_path) as zf:
        plan = json.loads(zf.read("intermediate/format_plan.json").decode("utf-8"))
        all_text = "\n".join(zf.read(name).decode("utf-8", errors="replace") for name in zf.namelist())

    assert plan["api_key"] == "***REDACTED***"
    assert plan["raw_prompt"] == "***PROMPT_REDACTED***"
    assert plan["raw_ooxml"] == "***CONTENT_REDACTED***"
    assert plan["text_preview"].endswith("…")
    assert "super-secret-key" not in all_text
    assert "full prompt should not be exported" not in all_text
    assert "<w:document>secret</w:document>" not in all_text
