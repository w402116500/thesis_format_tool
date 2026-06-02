import json
from pathlib import Path

from tests.fixtures.docx_factory import create_minimal_docx, create_complex_thesis_docx
from tools.agents.format_planning_agent import FormatPlanningAgent, build_sanitized_payload
from tools.agents.llm_client import ChatModelConfig, load_chat_model_config, redact_error_message
from tools.agents.orchestrator import (
    checkpoint_status,
    ensure_checkpoint_database,
    list_fallback_checkpoints,
    make_graph_config,
    record_fallback_checkpoint,
    sqlite_checkpointer_available,
    thread_id_for_task,
)
from tools.app.models import CreateTaskRequest
from tools.app.task_service import TaskService
from tools.core.format_planner import FormatPlan, FormatPlanValidationError, FormatPlanner, validate_format_plan_dict
from tools.core.position_indexer import PositionIndexer
from tools.core.template_profile import TemplateProfiler
from tools.core.thesis_analyzer import ThesisAnalyzer
from tools.db.database import initialize_database


def _sample_inputs(tmp_path: Path):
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
    position_index = PositionIndexer().build(structure, document_id="task_demo")
    return template, thesis, profile, structure, position_index


def test_llm_config_loads_from_env_file_and_redacts_secret(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text(
        "CHAT_MODEL_PROVIDER=deepseek\n"
        "CHAT_MODEL_NAME=deepseek-v4-flash\n"
        "CHAT_MODEL_API_KEY=secret-value\n"
        "CHAT_MODEL_BASE_URL=https://example.invalid\n",
        encoding="utf-8",
    )

    config = load_chat_model_config(env_path=env, environ={})

    assert config.provider == "deepseek"
    assert config.model_name == "deepseek-v4-flash"
    assert config.is_configured
    assert config.redacted()["api_key_present"] is True
    assert "secret-value" not in str(config.redacted())
    assert redact_error_message("failed: secret-value", config) == "failed: ***REDACTED***"


def test_format_planner_creates_valid_position_bound_actions(tmp_path: Path):
    _, _, profile, structure, position_index = _sample_inputs(tmp_path)

    plan = FormatPlanner().create_plan(
        task_id="task_demo",
        thread_id="task_demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )

    assert plan.schema_version == 1
    assert plan.thread_id == "task_demo"
    assert plan.summary["positions_seen"] == len(position_index.positions)
    assert plan.summary["action_count"] == len(plan.actions)
    assert any(action.position_id.startswith("pos:") for action in plan.actions)
    assert all(action.operation in {"apply_style", "choose_style", "confirm_role", "confirm_object"} for action in plan.actions)
    validate_format_plan_dict(plan.to_dict(), root=True)


def test_format_planner_creates_object_level_safety_actions(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template-object-plan.docx", include_heading_styles=True)
    thesis = create_complex_thesis_docx(tmp_path / "thesis-object-plan.docx", body_paragraph_count=3)
    profile = TemplateProfiler().extract(template)
    structure = ThesisAnalyzer().analyze(thesis)
    position_index = PositionIndexer().build(structure, document_id="object-plan-demo")

    plan = FormatPlanner().create_plan(
        task_id="object-plan-demo",
        thread_id="object-plan-demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
    )

    object_positions = {
        position.position_id
        for position in position_index.positions
        if position.object_type in {"figure", "table", "equation", "header_footer"}
    }
    object_actions = [action for action in plan.actions if action.operation == "confirm_object"]

    assert object_positions
    assert {action.position_id for action in object_actions} == object_positions
    assert all(action.review_status == "manual_review" for action in object_actions)
    assert all(action.field == "object_safety" for action in object_actions)
    assert all(action.after["automatic_ooxml_mutation"] is False for action in object_actions)
    assert plan.summary["operation_counts"]["confirm_object"] == len(object_positions)
    validate_format_plan_dict(plan.to_dict(), root=True)


def test_format_plan_validation_rejects_ooxml_and_secret_like_keys():
    valid = {
        "schema_version": 1,
        "prompt_version": "format-planner-v1",
        "task_id": "task1",
        "thread_id": "task1",
        "source": "test",
        "actions": [
            {
                "action_id": "act-0001",
                "position_id": "pos:paragraph:000001",
                "operation": "apply_style",
                "field": "style",
                "before": {"style_id": "Normal"},
                "after": {"style_id": "Heading1"},
                "source": "test",
                "review_status": "approved",
                "risk_level": "low",
                "reason": "test",
            }
        ],
    }
    validate_format_plan_dict(valid, root=True)
    invalid_ooxml = json.loads(json.dumps(valid))
    invalid_ooxml["actions"][0]["after"] = {"style_id": "<w:p/>"}
    try:
        validate_format_plan_dict(invalid_ooxml, root=True)
    except FormatPlanValidationError:
        pass
    else:
        raise AssertionError("Expected OOXML validation failure")

    invalid_secret = json.loads(json.dumps(valid))
    invalid_secret["metadata"] = {"api_key": "secret"}
    try:
        validate_format_plan_dict(invalid_secret, root=True)
    except FormatPlanValidationError:
        pass
    else:
        raise AssertionError("Expected secret-key validation failure")


def test_format_planning_agent_payload_is_sanitized_and_writes_plan(tmp_path: Path):
    _, _, profile, structure, position_index = _sample_inputs(tmp_path)
    out_json = tmp_path / "format_plan.json"

    payload = build_sanitized_payload(profile, structure, position_index, task_id="task_demo", thread_id="task_demo")
    assert "api_key" not in json.dumps(payload, ensure_ascii=False).lower()
    assert "<w:" not in json.dumps(payload, ensure_ascii=False)
    assert payload["position_index"]["positions"][0]["position_id"].startswith("pos:")

    plan = FormatPlanningAgent().run(
        task_id="task_demo",
        profile=profile,
        structure=structure,
        position_index=position_index,
        output_path=out_json,
        use_llm=False,
    )

    assert out_json.exists()
    loaded = FormatPlan.from_dict(json.loads(out_json.read_text(encoding="utf-8")))
    assert loaded.summary == plan.summary
    assert thread_id_for_task("task_demo") == "task_demo"
    assert ensure_checkpoint_database(tmp_path / "checkpoints.sqlite").exists()


def test_format_planning_agent_retries_invalid_llm_output_then_falls_back(tmp_path: Path):
    class BrokenClient:
        is_configured = True
        config = ChatModelConfig(api_key="secret-value")

        def __init__(self) -> None:
            self.calls = 0

        def invoke_json(self, **_kwargs):
            self.calls += 1
            raise RuntimeError("model failed with secret-value")

    _, _, profile, structure, position_index = _sample_inputs(tmp_path)
    client = BrokenClient()

    plan = FormatPlanningAgent(llm_client=client, max_llm_attempts=2).run(
        task_id="task_llm_fallback",
        profile=profile,
        structure=structure,
        position_index=position_index,
        use_llm=True,
    )

    assert client.calls == 2
    assert plan.source == "rule_fallback_after_llm_error"
    assert plan.summary["llm_attempts"] == 2
    assert plan.summary["llm_fallback_used"] is True
    assert plan.metadata["llm_error_summaries"]
    assert "secret-value" not in json.dumps(plan.metadata, ensure_ascii=False)
    assert all(action.position_id.startswith("pos:") for action in plan.actions)
    checkpoints = list_fallback_checkpoints("task_llm_fallback")
    assert any(record.checkpoint_key == "format_planning:llm_attempt:1" for record in checkpoints)
    assert any(record.checkpoint_key == "format_planning:llm_attempt:2" for record in checkpoints)
    assert "secret-value" not in json.dumps([record.payload_summary for record in checkpoints], ensure_ascii=False)


def test_format_planning_agent_accepts_llm_output_after_retry(tmp_path: Path):
    class EventuallyValidClient:
        is_configured = True

        def __init__(self, valid_payload: dict) -> None:
            self.valid_payload = valid_payload
            self.calls = 0

        def invoke_json(self, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return {"schema_version": 1, "source": "llm"}  # missing required fields
            return self.valid_payload

    _, _, profile, structure, position_index = _sample_inputs(tmp_path)
    fallback_plan = FormatPlanner().create_plan(
        task_id="task_llm_retry",
        thread_id="task_llm_retry",
        profile=profile,
        structure=structure,
        position_index=position_index,
        source="llm",
    )
    client = EventuallyValidClient(fallback_plan.to_dict())

    plan = FormatPlanningAgent(llm_client=client, max_llm_attempts=2).run(
        task_id="task_llm_retry",
        profile=profile,
        structure=structure,
        position_index=position_index,
        use_llm=True,
    )

    assert client.calls == 2
    assert plan.source == "llm"
    assert plan.summary["llm_attempts"] == 2
    assert plan.summary["llm_fallback_used"] is False


def test_agent_orchestrator_checkpoint_contract_uses_sqlite_fallback(tmp_path: Path):
    checkpoint_db = tmp_path / "langgraph_checkpoints.sqlite"

    path = ensure_checkpoint_database(checkpoint_db)
    record_fallback_checkpoint(
        thread_id="task_demo",
        checkpoint_key="format_planning:start",
        stage="planning",
        payload_summary={"positions": 6},
        path=path,
    )
    records = list_fallback_checkpoints("task_demo", path=path)
    status = checkpoint_status(path)

    assert path.exists()
    assert make_graph_config("task_demo") == {"configurable": {"thread_id": "task_demo"}}
    assert len(records) == 1
    assert records[0].payload_summary["positions"] == 6
    assert status.fallback_checkpoint_rows == 1
    assert isinstance(sqlite_checkpointer_available(), bool)


def test_task_service_plan_format_persists_agent_runs_and_patches(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, profile, structure, position_index = _sample_inputs(tmp_path)
    state = service.create_task(
        CreateTaskRequest(
            template_path=template,
            thesis_path=thesis,
            output_dir=tmp_path / "out",
        )
    )

    plan = service.plan_format(
        state.task_id,
        profile=profile,
        structure=structure,
        position_index=position_index,
        use_llm=False,
    )

    assert plan.summary["action_count"] == len(plan.actions)
    with db.connection() as conn:
        agent_runs = conn.execute("SELECT status FROM agent_runs WHERE task_id = ? ORDER BY created_at", (state.task_id,)).fetchall()
        patch_rows = conn.execute("SELECT action_id FROM patches WHERE task_id = ?", (state.task_id,)).fetchall()
        task = conn.execute("SELECT stage, progress FROM tasks WHERE task_id = ?", (state.task_id,)).fetchone()
    assert [row["status"] for row in agent_runs] == ["running", "completed"]
    assert len(patch_rows) == len(plan.actions)
    assert all(row["action_id"].startswith(state.task_id + ":") for row in patch_rows)
    assert task["stage"] == "planning"
    assert task["progress"] == 70
