from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from tests.fixtures.docx_factory import create_minimal_docx
from client.desktop.main import MainWindow, run_packaged_smoke
from client.desktop.views.result_view import ResultView
from client.desktop.views.file_select_view import SelectedFiles
from client.desktop.views.options_view import OptionsView, ProcessOptions
from client.desktop.workers import WorkerError
from tools.agents.llm_client import ChatModelConfig
from tools.app.models import (
    CreateTaskRequest,
    ErrorType,
    PositionChangeSummary,
    ProviderCapabilityState,
    ProviderCapabilitySummary,
    TaskStage,
    TaskStatus,
    WorkflowOptions,
    WorkflowProgressEvent,
    WorkflowResult,
)
from tools.app.task_service import TaskService
from tools.core.human_review import ReviewDecision
from tools.db.database import initialize_database
from tools.environment.preflight import CheckResult, PreflightReport


@pytest.fixture()
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    yield app


def _sample_files(tmp_path: Path):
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
    return template, thesis, tmp_path / "out"


def test_desktop_window_renders_completed_result_snapshot(qapp, tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=False, check_only=True, review_docx=False)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=False, check_only=True, review_docx=False, run_ooxml_validation=False),
    )
    window._handle_workflow_result(result)
    qapp.processEvents()

    assert result.status == TaskStatus.COMPLETED
    assert window.stack.currentWidget() is window.result_view
    assert "格式检查完成" in window.result_view.summary.text()
    assert "结构化任务快照" in window.result_view.details.toPlainText()
    assert "模板规则" in window.result_view.summary.text()
    assert "页面规则" in window.result_view.summary.text()
    assert "样式定义" in window.result_view.summary.text()
    assert window.result_view.position_changes.rowCount() >= 1
    assert "第" in window.result_view.position_changes.item(0, 0).text()
    assert window.result_view.export_position_summary.isEnabled() is True
    assert window.result_view.open_formatted.isEnabled() is False
    assert window.result_view.open_comparison.isEnabled() is True
    assert "对比摘要" in window.result_view.details.toPlainText()
    window.close()


def test_desktop_window_renders_review_and_resumes(qapp, tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)

    paused = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=True, review_docx=False, run_ooxml_validation=False),
    )
    window._handle_workflow_result(paused)
    qapp.processEvents()

    assert paused.status == TaskStatus.WAITING_REVIEW
    assert window.stack.currentWidget() is window.review_view
    decisions = window.review_view.decisions()
    assert decisions
    assert all(isinstance(decision, ReviewDecision) for decision in decisions)

    result = service.resume_after_review(
        paused.task_id,
        decisions,
        WorkflowOptions(require_review=True, review_docx=False, run_ooxml_validation=False),
    )
    window._handle_workflow_result(result)
    qapp.processEvents()

    assert result.status == TaskStatus.COMPLETED
    assert window.stack.currentWidget() is window.result_view
    assert "格式处理完成" in window.result_view.summary.text()
    assert "人工评审" in window.result_view.details.toPlainText()
    assert "原文件未被覆盖" in window.result_view.details.toPlainText()
    assert window.result_view.position_changes.rowCount() >= 1
    assert window.result_view.open_formatted.isEnabled() is True
    window.close()


def test_review_view_hides_change_choice_for_object_level_cards(qapp):
    from tools.app.models import ReviewCard

    window = MainWindow()
    object_card = ReviewCard(
        review_id="rev-object",
        index=1,
        total=1,
        position="公式对象 1",
        text_preview="公式对象",
        suggested_action="确认对象级位置（不自动改写）",
        reason="对象级位置需要人工确认",
        risk_level="medium",
        choices=["accept", "skip"],
    )

    window.review_view.set_cards([object_card])
    qapp.processEvents()

    radio_texts = [
        button.text()
        for group in window.review_view._choices.values()
        for button in group.buttons()
    ]
    decisions = window.review_view.decisions()
    assert "接受建议" in radio_texts
    assert "跳过此项" in radio_texts
    assert "改为正文" not in radio_texts
    assert decisions == [ReviewDecision(review_id="rev-object", decision="accept")]
    window.close()


def test_review_view_emits_apply_to_similar_decision(qapp):
    from tools.app.models import ReviewCard

    window = MainWindow()
    style_card = ReviewCard(
        review_id="rev-style",
        index=1,
        total=1,
        position="第 1 段",
        text_preview="1.1 研究背景",
        suggested_action="套用样式 Heading2",
        reason="同类标题需要套用模板样式",
        risk_level="medium",
        choices=["accept", "apply_similar", "change", "skip"],
    )

    window.review_view.set_cards([style_card])
    qapp.processEvents()
    buttons = list(next(iter(window.review_view._choices.values())).buttons())
    radio_texts = [button.text() for button in buttons]
    apply_button = next(button for button in buttons if button.property("decision") == "apply_similar")
    apply_button.setChecked(True)

    decisions = window.review_view.decisions()

    assert "应用到类似项" in radio_texts
    assert decisions == [ReviewDecision(review_id="rev-style", decision="accept", apply_to_similar=True)]
    window.close()


def test_options_view_enables_and_forwards_word_refresh(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    monkeypatch.setenv("CHAT_MODEL_PROVIDER", "deepseek")
    monkeypatch.setenv("CHAT_MODEL_NAME", "deepseek-v4-flash")
    monkeypatch.setenv("CHAT_MODEL_API_KEY", "secret-value")
    monkeypatch.setenv("CHAT_MODEL_BASE_URL", "https://example.invalid")
    window = MainWindow(task_service=service)
    window.selected_options = ProcessOptions(
        auto_fix=True,
        check_only=False,
        review_docx=False,
        refresh_fields=True,
        smart_planning=True,
    )

    options = window._workflow_options()

    assert window.options_view.refresh_fields.isEnabled() is True
    assert window.options_view.smart_planning.isEnabled() is True
    assert options.refresh_fields is True
    assert options.use_llm is True
    assert options.visual_qa is True
    assert options.visual_qa_require_review is True
    assert options.phase110_rebuild is False
    assert options.phase111_rebuild is True
    assert options.template_first_rebuild is False
    assert options.phase111_ai_mode == "deterministic_fallback"
    assert options.phase111_gemini_visual_qa is False
    window.close()


def test_options_view_phase111_mode_overrides_phase110_and_forwards_defaults(qapp, tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    window = MainWindow(task_service=service)
    window.selected_options = ProcessOptions(
        auto_fix=True,
        check_only=False,
        review_docx=False,
        phase111_rebuild=True,
        phase110_rebuild=True,
        template_first_rebuild=True,
        visual_qa=True,
    )

    options = window._workflow_options()

    assert options.phase111_rebuild is True
    assert options.phase110_rebuild is False
    assert options.template_first_rebuild is False
    assert options.phase111_ai_mode == "deterministic_fallback"
    assert options.phase111_cover_mapping_mode == "deterministic_fallback"
    assert options.phase111_collect_vision_evidence is True
    assert options.phase111_gemini_visual_qa is False
    assert options.phase111_max_repair_rounds == 2
    assert options.visual_qa is True
    window.close()


def test_options_view_disables_word_refresh_when_word_missing(qapp):
    view = OptionsView()

    view.refresh_fields.setChecked(True)
    view.set_word_refresh_available(False, "未检测到 Word；将禁用 Word COM 后处理")
    options_seen: list[ProcessOptions] = []
    view.options_selected.connect(options_seen.append)
    view._submit()

    assert view.refresh_fields.isEnabled() is False
    assert view.refresh_fields.isChecked() is False
    assert "已禁用" in view.refresh_fields.text()
    assert options_seen[-1].refresh_fields is False
    assert options_seen[-1].visual_qa is True
    assert options_seen[-1].phase110_rebuild is False
    assert options_seen[-1].phase111_rebuild is True
    assert options_seen[-1].template_first_rebuild is False
    view.set_visual_qa_available(False, "Gemini 未配置；将进入人工 PDF 评审")
    assert view.visual_qa.isEnabled() is True
    assert "人工评审" in view.visual_qa.text()
    view.set_phase111_ai_available(False, "ZA_GEMINI_* 未完整配置；PDF/截图视觉审核会降级为人工评审")
    assert view.phase111_rebuild.isEnabled() is True
    assert "Phase111 Gemini" in view.phase111_status.text()
    assert "未完整配置" in view.phase111_status.text()
    assert "规则兜底" in view.phase111_status.text()
    view.set_phase111_ai_available(
        True,
        "ZetaTechs Gemini 视觉模型配置已加载：gemini-3-flash-preview（API Key 不会显示或入库）",
    )
    assert "已配置" in view.phase111_status.text()
    assert "gemini-3-flash-preview" in view.phase111_status.text()
    view.close()


def test_options_view_modes_are_mutually_exclusive(qapp):
    view = OptionsView()

    assert view.phase111_rebuild.isChecked() is True
    assert view.phase110_rebuild.isChecked() is False
    view.phase110_rebuild.setChecked(True)
    assert view.phase111_rebuild.isChecked() is False
    assert view.phase110_rebuild.isChecked() is True
    view.template_first_rebuild.setChecked(True)
    assert view.phase110_rebuild.isChecked() is False
    assert view.template_first_rebuild.isChecked() is True
    view.compatibility_patch_mode.setChecked(True)
    assert view.template_first_rebuild.isChecked() is False
    assert view.compatibility_patch_mode.isChecked() is True
    view.close()


def test_file_selection_refreshes_word_capability(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    requested_output_dirs: list[Path] = []

    monkeypatch.setattr(
        "client.desktop.main.run_preflight",
        lambda *, output_dir=None: (
            requested_output_dirs.append(Path(output_dir)) if output_dir is not None else None
        ) or PreflightReport(
            ok=True,
            checks=[CheckResult("word", False, "未检测到 Word；将禁用 Word COM 后处理", "warning")],
        ),
    )
    window = MainWindow(task_service=service)

    window._on_files_selected(SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir))
    qapp.processEvents()

    assert requested_output_dirs[-1] == output_dir
    assert window.stack.currentWidget() is window.options_view
    assert window.options_view.refresh_fields.isEnabled() is False
    assert "未完整配置" in window.options_view.phase111_status.text()
    window.close()


def test_file_selection_refreshes_phase111_gemini_status(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    secret = "should-not-appear-in-ui"
    monkeypatch.setenv("ZA_GEMINI_API_KEY", secret)

    monkeypatch.setattr(
        "client.desktop.main.run_preflight",
        lambda *, output_dir=None: PreflightReport(
            ok=True,
            checks=[
                CheckResult("word", True, "检测到 Microsoft Office 目录", "warning"),
                CheckResult(
                    "za_gemini_config",
                    True,
                    "ZetaTechs Gemini 视觉模型配置已加载：gemini-3-flash-preview（API Key 不会显示或入库）",
                    "info",
                ),
            ],
        ),
    )
    window = MainWindow(task_service=service)

    window._on_files_selected(SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir))
    qapp.processEvents()

    text = window.options_view.phase111_status.text()
    assert "Phase111 Gemini" in text
    assert "已配置" in text
    assert "gemini-3-flash-preview" in text
    assert secret not in text
    assert window.options_view.visual_qa.text() == "生成 PDF 后进行视觉审核"
    window.selected_options = ProcessOptions()
    options = window._workflow_options()
    assert options.phase111_rebuild is True
    assert options.phase111_ai_mode == "gemini"
    assert options.phase111_cover_mapping_mode == "gemini"
    assert options.phase111_gemini_visual_qa is True
    window.close()


def test_options_view_smart_planning_degrades_to_rules_without_model_config(qapp, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "client.desktop.main.load_chat_model_config",
        lambda: ChatModelConfig(api_key=None),
    )
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    window = MainWindow(task_service=service)
    window.selected_options = ProcessOptions(smart_planning=True)

    options = window._workflow_options()

    assert options.use_llm is False
    assert options.visual_qa is True
    assert options.phase111_rebuild is True
    assert options.phase110_rebuild is False
    assert options.template_first_rebuild is False
    window.close()


def test_options_view_compatibility_mode_disables_template_first(qapp, tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    window = MainWindow(task_service=service)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, compatibility_patch_mode=True)

    options = window._workflow_options()

    assert options.template_first_rebuild is False
    assert options.phase110_rebuild is False
    assert options.phase111_rebuild is False
    window.close()


def test_preflight_blocking_prevents_start_and_routes_to_settings(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    messages: list[tuple[str, str]] = []
    requested_output_dirs: list[Path] = []

    monkeypatch.setattr(
        "client.desktop.main.run_preflight",
        lambda *, output_dir=None: (
            requested_output_dirs.append(Path(output_dir)) if output_dir is not None else None
        ) or PreflightReport(
            ok=False,
            checks=[CheckResult("output_dir", False, "输出目录不可写，请检查权限", "blocking")],
        ),
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        lambda _parent, title, message: messages.append((title, message)),
    )
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)

    window._on_options_selected(ProcessOptions())
    qapp.processEvents()

    assert window.stack.currentWidget() is window.settings_view
    assert window._active_thread is None
    assert requested_output_dirs == [output_dir]
    assert messages and messages[-1][0] == "环境需要修复"
    assert "输出目录不可写" in messages[-1][1]
    assert "环境预检：存在阻断问题" in window.settings_view.status.text()
    window.close()



def test_result_view_shows_template_first_summary(qapp, tmp_path: Path):
    view = ResultView()

    view.set_result(
        task_id="task-template",
        output_dir=tmp_path,
        message="模板优先重建完成",
        summary={
            "mode": "template_first_rebuild",
            "template_first_rebuild": {"status": "PASS", "migration_action_count": 5},
            "migration_action_count": 5,
            "rebuild_status": "PASS",
            "pdf_export_ok": True,
            "pdf_gate": {"status": "PASS", "summary": {"pdf_export_provider": "word_com"}},
            "deliverable": True,
            "visual_review_status": "未执行",
        },
    )

    text = view.summary.text()
    assert "处理模式：模板优先重建" in text
    assert "模板重建：PASS" in text
    assert "PDF Gate：PASS" in text
    assert "Word COM" in text
    view.close()

def test_result_view_exposes_output_buttons_and_rule_summaries(qapp, tmp_path: Path):
    view = ResultView()
    view.set_preview_available(True, "LibreOffice 可用")
    view.set_result(
        task_id="task-demo",
        output_dir=tmp_path,
        message="格式处理完成",
        summary={
            "mode": "auto_fix",
            "applied_count": 2,
            "template_rule_checks": {"matched": 4, "mismatched": 0},
            "page_rule_checks": {"matched": 8, "mismatched": 1},
            "style_definition_checks": {"matched": 12, "mismatched": 2},
            "style_checks": {"matched": 2, "mismatched": 0},
            "deliverable": False,
            "delivery_message": "不可交付：存在阻断问题，请查看报告并重新修复",
            "word_field_refresh": {"ok": False, "skipped": True, "message": "Word 不可用，已跳过"},
            "visual_review_status": "WARNING",
            "visual_review_item_count": 2,
        },
    )
    view.set_snapshot(
        {
            "task": {"status": "completed", "stage": "completed", "progress": 100},
            "review_summary": {"total": 1, "accept": 1, "change": 0, "skip": 0, "pending": 0},
            "patch_summary": {"total": 2, "applied": 2, "pending": 0, "planned": 0, "failed": 0},
            "position_summary": {"total": 5, "low": 4, "medium": 1, "high": 0},
            "documents": [],
            "reports": [
                {
                    "summary_json": {
                        "status": "WARNING",
                        "warning_count": 1,
                        "blocking_count": 0,
                        "deliverable": False,
                        "delivery_message": "不可交付：存在阻断问题，请查看报告并重新修复",
                        "visual_review_status": "WARNING",
                        "visual_review_item_count": 2,
                    }
                }
            ],
            "agent_runs": [],
            "visual_review_runs": [{"status": "WARNING"}],
            "rebuild_runs": [{"status": "PASS"}],
            "outputs": {
                "formatted_docx": str(tmp_path / "formatted.docx"),
                "review_docx": str(tmp_path / "review.docx"),
                "report_html": str(tmp_path / "report.html"),
                "comparison_md": str(tmp_path / "comparison.md"),
                "phase110_acceptance_report": str(tmp_path / "phase110_acceptance_report.json"),
                "delivery_manifest": str(tmp_path / "delivery_manifest.json"),
                "latest_output_manifest": str(tmp_path / "latest-output.json"),
                "pdf_visual_review": str(tmp_path / "pdf_visual_review.json"),
                "pdf_gate_result": str(tmp_path / "pdf_gate_result.json"),
            },
        }
    )
    qapp.processEvents()

    assert "页面规则" in view.summary.text()
    assert "样式定义" in view.summary.text()
    assert "不可交付" in view.summary.text()
    assert "不可交付" in view.details.toPlainText()
    assert "目录/域刷新" in view.summary.text()
    assert "视觉审核：WARNING，问题 2 项" in view.summary.text()
    assert "视觉审核记录：1 条" in view.details.toPlainText()
    assert "模板重建记录：1 条" in view.details.toPlainText()
    assert "PDF 视觉审核" in view.details.toPlainText()
    assert "原文件未被覆盖" in view.details.toPlainText()
    assert "Phase110 验收报告" in view.details.toPlainText()
    assert "交付清单" in view.details.toPlainText()
    assert "最新输出索引" in view.details.toPlainText()
    assert "对比摘要" in view.details.toPlainText()
    view.set_position_changes(
        [
            PositionChangeSummary(
                position_id="pos:demo:0001",
                location="第 1 段",
                object_type="paragraph",
                detected_role="heading1",
                risk_level="low",
                operation="apply_style",
                field="style",
                before={"style_id": "Normal"},
                after={"style_id": "Heading1"},
                review_decision="approved",
                apply_status="applied",
                reason="套用模板标题样式",
                text_preview="第1章 绪论",
            )
        ]
    )
    assert view.position_changes.rowCount() == 1
    assert view.position_changes.item(0, 0).text() == "第 1 段"
    assert "Heading1" in view.position_changes.item(0, 4).text()
    assert view.export_position_summary.isEnabled() is True
    assert view.open_formatted.isEnabled() is True
    assert view.open_review_docx.isEnabled() is True
    assert view.open_comparison.isEnabled() is True
    assert view.rollback.isEnabled() is True
    assert view.preview_pdf.isEnabled() is True
    view.set_snapshot(
        {
            "task": {"status": "completed", "stage": "completed", "progress": 100},
            "review_summary": {},
            "patch_summary": {"total": 0, "applied": 0},
            "position_summary": {},
            "documents": [],
            "reports": [],
            "agent_runs": [],
            "outputs": {"formatted_docx": str(tmp_path / "formatted.docx")},
        }
    )
    assert view.rollback.isEnabled() is False
    view.set_preview_available(False, "未检测到 LibreOffice；将禁用部分转换/预览能力")
    assert view.preview_pdf.isEnabled() is False
    assert "已禁用" in view.preview_pdf.text()
    view.set_position_changes([])
    assert view.export_position_summary.isEnabled() is False
    view.close()


def test_result_view_disables_preview_when_pdf_tools_missing_after_workflow(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    reports: list[Path | None] = []

    def fake_preflight(*, output_dir=None):
        reports.append(Path(output_dir) if output_dir else None)
        return PreflightReport(
            ok=True,
            checks=[
                CheckResult("word", False, "未检测到 Word；将禁用 Word COM 后处理", "warning"),
                CheckResult("libreoffice", False, "未检测到 LibreOffice；将禁用部分转换/预览能力", "warning"),
            ],
        )

    monkeypatch.setattr("client.desktop.main.run_preflight", fake_preflight)
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    window._handle_workflow_result(result)
    qapp.processEvents()

    assert reports[-1] == output_dir / result.task_id
    assert window.result_view.preview_pdf.isEnabled() is False
    assert "已禁用" in window.result_view.preview_pdf.text()
    assert "LibreOffice" in window.result_view.preview_pdf.toolTip()
    window.close()


def test_result_view_enables_preview_when_word_available_without_libreoffice(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)

    monkeypatch.setattr(
        "client.desktop.main.run_preflight",
        lambda *, output_dir=None: PreflightReport(
            ok=True,
            checks=[
                CheckResult("word", True, "检测到 Microsoft Office 目录", "info"),
                CheckResult("libreoffice", False, "未检测到 LibreOffice；将禁用部分转换/预览能力", "warning"),
            ],
        ),
    )
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    window._handle_workflow_result(result)
    qapp.processEvents()

    assert window.result_view.preview_pdf.isEnabled() is True
    assert "Word COM" in window.result_view.preview_pdf.toolTip()
    window.close()


def test_desktop_preview_generates_pdf_and_opens_it(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    opened: list[str] = []

    monkeypatch.setattr(
        "client.desktop.main.run_preflight",
        lambda *, output_dir=None: PreflightReport(
            ok=True,
            checks=[CheckResult("libreoffice", True, "LibreOffice 可用", "info")],
        ),
    )

    def fake_convert(docx_path, *, output_dir=None, **_kwargs):
        from tools.core.pdf_preview import PdfPreviewResult

        pdf = Path(output_dir) / "formatted.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.4\n")
        return PdfPreviewResult(
            ok=True,
            skipped=False,
            source_docx=str(docx_path),
            pdf_path=str(pdf),
            message="页面预览/PDF 已生成",
            returncode=0,
        )

    monkeypatch.setattr("tools.app.task_service.convert_docx_to_pdf", fake_convert)
    monkeypatch.setattr(
        "client.desktop.main.QDesktopServices.openUrl",
        lambda url: opened.append(url.toLocalFile()) or True,
    )
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    window._handle_workflow_result(result)
    qapp.processEvents()

    assert window.result_view.preview_pdf.isEnabled() is True
    window._preview_current_task()
    qapp.processEvents()

    assert opened and opened[-1].endswith("formatted.pdf")
    assert (output_dir / result.task_id / "preview" / "formatted.pdf").exists()
    state = service.get_task_state(result.task_id)
    assert state is not None
    assert state.outputs["preview_pdf"] == str(output_dir / result.task_id / "preview" / "formatted.pdf")
    assert "页面预览/PDF" in window.result_view.details.toPlainText()
    window.close()


def test_desktop_result_rollback_button_generates_safe_copy(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "information",
        lambda _parent, title, message: messages.append((title, message)),
    )
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    window._handle_workflow_result(result)
    qapp.processEvents()

    assert window.result_view.rollback.isEnabled() is True
    window._rollback_current_task()
    qapp.processEvents()

    assert (output_dir / result.task_id / "rollback-all.docx").exists()
    assert messages and messages[-1][0] == "回滚副本已生成"
    assert "原始论文和当前格式化论文均未被覆盖" in messages[-1][1]
    assert "文档记录" in window.result_view.details.toPlainText()
    window.close()


def test_desktop_result_exports_position_summary(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    messages: list[tuple[str, str]] = []
    opened: list[str] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "information",
        lambda _parent, title, message: messages.append((title, message)),
    )
    monkeypatch.setattr(
        "client.desktop.main.QDesktopServices.openUrl",
        lambda url: opened.append(url.toLocalFile()) or True,
    )
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    window._handle_workflow_result(result)
    qapp.processEvents()

    window._export_position_summary()
    qapp.processEvents()

    summary_path = output_dir / result.task_id / "position-summary.md"
    text = summary_path.read_text(encoding="utf-8")
    assert summary_path.exists()
    assert "结构化位置修改摘要" in text
    assert "<w:" not in text
    assert messages and messages[-1][0] == "位置摘要已导出"
    assert opened and Path(opened[-1]) == summary_path
    window.close()


def test_settings_regenerate_latest_history_task(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "information",
        lambda _parent, title, message: messages.append((title, message)),
    )
    window = MainWindow(task_service=service)

    source = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    window._refresh_settings()
    window._regenerate_latest_history_task()
    qapp.processEvents()

    assert window.current_task_id is not None
    assert window.current_task_id != source.task_id
    regenerated_state = service.get_task_state(window.current_task_id)
    assert regenerated_state is not None
    assert regenerated_state.status == TaskStatus.COMPLETED
    assert regenerated_state.outputs["formatted_docx"] is not None
    assert messages and messages[-1][0] == "重新生成完成"
    assert "原历史任务和原始论文均未被覆盖" in messages[-1][1]
    assert window.current_task_id[:12] in window.settings_view.history.text()
    window.close()


def test_settings_resume_latest_waiting_review_task(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    window = MainWindow(task_service=service)

    paused = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=output_dir),
        WorkflowOptions(require_review=True, run_ooxml_validation=False),
    )
    window._refresh_settings()
    window._resume_latest_waiting_review_task()
    qapp.processEvents()

    assert paused.status == TaskStatus.WAITING_REVIEW
    assert window.current_task_id == paused.task_id
    assert window.stack.currentWidget() is window.review_view
    assert window.review_view.decisions()
    assert window.output_dir == output_dir / paused.task_id
    launched: list[object] = []
    monkeypatch.setattr(window, "_run_worker", lambda worker, completed, failed: launched.append(worker))
    window._on_review_completed(window.review_view.decisions())
    assert launched
    window.close()


def test_settings_view_shows_provider_capabilities_without_api_key(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    secret = "deepseek-secret-value"
    state = ProviderCapabilityState(
        checked_at="2026-05-27T00:00:00+00:00",
        overall_status="DEGRADED",
        overall_message="部分能力不可用，系统会自动降级。",
        capabilities=[
            ProviderCapabilitySummary(
                provider_name="deepseek_text_agent",
                display_name="DeepSeek 文本 Agent",
                category="model",
                status="READY",
                configured=True,
                available=True,
                model_name="deepseek-v4-flash",
                user_message="DeepSeek 文本 Agent 已配置。",
                checked_at="2026-05-27T00:00:00+00:00",
                details=["API Key：已配置", "Base URL：已配置"],
            ),
            ProviderCapabilitySummary(
                provider_name="pdf_gate",
                display_name="PDF Gate",
                category="pdf_gate",
                status="DEGRADED",
                configured=False,
                available=False,
                user_message="PDF 导出工具均不可用；DOCX 仍可生成。",
                checked_at="2026-05-27T00:00:00+00:00",
                details=["Word COM：不可用", "LibreOffice：不可用"],
                error_message=f"缺少工具但不能泄露 {secret}",
            ),
        ],
    )
    monkeypatch.setattr(service, "refresh_provider_capabilities", lambda: state)
    monkeypatch.setattr(
        "client.desktop.main.run_preflight",
        lambda *, output_dir=None: PreflightReport(ok=True, checks=[]),
    )

    window = MainWindow(task_service=service)
    window._refresh_settings()
    qapp.processEvents()

    text = window.settings_view.provider_status.text()
    assert "DeepSeek 文本 Agent" in text
    assert "PDF Gate" in text
    assert "API Key：已配置" in text
    assert "deepseek-v4-flash" in text
    assert secret not in text
    assert "API Key、Prompt、原始请求体" in text
    window.close()


def test_progress_error_state_exposes_retry_and_back_actions(qapp, tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)

    window._handle_worker_error(WorkerError("处理失败", "模拟失败", error_type=ErrorType.RETRYABLE_ERROR.value, task_id="task-failed"))
    qapp.processEvents()

    assert window.current_task_id == "task-failed"
    assert window.stack.currentWidget() is window.progress_view
    assert "模拟失败" in window.progress_view.message.text()
    assert ErrorType.RETRYABLE_ERROR.value in window.progress_view.message.text()
    assert "原文件未被覆盖" in window.progress_view.message.text()
    assert window.progress_view.retry.isHidden() is False
    assert window.progress_view.retry.isEnabled() is True
    assert window.progress_view.back_to_files.isHidden() is False
    assert window.progress_view.back_to_options.isHidden() is False

    window._back_to_files_after_error()
    qapp.processEvents()

    assert window.stack.currentWidget() is window.file_select_view
    window.close()


def test_progress_view_appends_live_event_log(qapp):
    window = MainWindow()
    event = WorkflowProgressEvent(
        message="正在执行结构 QA",
        progress=72,
        stage=TaskStage.VERIFYING.value,
        level="info",
        detail="PASS",
        artifact_path="build/task/structural_qa.json",
        timestamp="2026-06-02T00:00:00+00:00",
    )

    window.progress_view.handle_progress_event(event)
    qapp.processEvents()

    assert window.progress_view.progress.value() == 72
    assert "质量检查" in window.progress_view.stage.text()
    text = window.progress_view.logs.toPlainText()
    assert "正在执行结构 QA" in text
    assert "PASS" in text
    assert "structural_qa.json" in text
    window.close()


def test_progress_error_state_disables_retry_and_suggests_diagnostics_for_corruption(qapp, tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)

    window._handle_worker_error(
        WorkerError(
            "处理失败",
            "DOCX 文件无法读取或已损坏，原文件未被覆盖",
            error_type=ErrorType.DOCX_CORRUPTION_RISK.value,
            task_id="task-bad-docx",
        )
    )
    qapp.processEvents()

    assert window.current_task_id == "task-bad-docx"
    assert ErrorType.DOCX_CORRUPTION_RISK.value in window.progress_view.message.text()
    assert "建议导出脱敏诊断包" in window.progress_view.message.text()
    assert window.progress_view.retry.isVisible() is False
    assert window.progress_view.retry.isEnabled() is False
    assert window.progress_view.back_to_files.isHidden() is False
    assert window.progress_view.back_to_options.isVisible() is False
    window.close()


def test_phase111_model_error_can_return_to_options_with_hint(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    monkeypatch.setattr(
        "client.desktop.main.run_preflight",
        lambda *, output_dir=None: PreflightReport(
            ok=True,
            checks=[
                CheckResult("word", True, "检测到 Microsoft Office 目录", "warning"),
                CheckResult("za_gemini_config", False, "ZA_GEMINI_* 未完整配置；PDF/截图视觉审核会降级为人工评审", "warning"),
            ],
        ),
    )
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, phase111_rebuild=True, phase110_rebuild=False)

    window._handle_worker_error(
        WorkerError(
            "处理失败",
            "模型调用失败或输出不合法，可重试或改用规则模式；原文件未被覆盖",
            error_type=ErrorType.MODEL_ERROR.value,
            task_id="task-phase111-model-error",
        )
    )
    qapp.processEvents()

    text = window.progress_view.message.text()
    assert "Phase111 AI-first 模式依赖 Gemini" in text
    assert "ZA_GEMINI" in text
    assert "Phase110" in text
    assert "建议导出脱敏诊断包" in text
    assert window.progress_view.back_to_options.isHidden() is False
    assert window.progress_view.back_to_options.isEnabled() is True

    window._back_to_options_after_error()
    qapp.processEvents()

    assert window.stack.currentWidget() is window.options_view
    assert window.current_task_id is None
    assert "未完整配置" in window.options_view.phase111_status.text()
    window.close()


def test_progress_active_cancel_requests_worker_cooperative_stop(qapp, tmp_path: Path):
    class _ActiveWorker:
        def __init__(self) -> None:
            self.cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    window = MainWindow(task_service=service)
    worker = _ActiveWorker()
    window._active_thread = object()
    window._active_worker = worker

    window._cancel_current_task()
    qapp.processEvents()

    assert worker.cancelled is True
    assert "安全取消" in window.progress_view.message.text()
    assert window.progress_view.cancel.isEnabled() is False
    window._active_thread = None
    window._active_worker = None
    window.close()


def test_cancelled_workflow_result_stays_on_progress_recovery_page(qapp, tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, output_dir = _sample_files(tmp_path)
    window = MainWindow(task_service=service)
    window.selected_files = SelectedFiles(template_path=template, thesis_path=thesis, output_dir=output_dir)
    window.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)

    result = WorkflowResult(
        task_id="task-cancelled",
        status=TaskStatus.CANCELLED,
        stage=TaskStage.FAILED,
        formatted_docx=None,
        review_docx=None,
        report_json=None,
        report_html=None,
        message="任务已取消，原文件未被覆盖",
        summary={"cancelled": True},
    )
    window._handle_workflow_result(result)
    qapp.processEvents()

    assert window.current_task_id == "task-cancelled"
    assert window.stack.currentWidget() is window.progress_view
    assert "任务已取消" in window.progress_view.message.text()
    assert window.progress_view.retry.isHidden() is False
    assert window.progress_view.back_to_files.isHidden() is False
    window.close()


def test_progress_error_retry_policy_helpers():
    assert MainWindow._can_retry_error(ErrorType.RETRYABLE_ERROR.value) is True
    assert MainWindow._can_retry_error(ErrorType.MODEL_ERROR.value) is True
    assert MainWindow._can_retry_error(ErrorType.USER_ACTION_REQUIRED.value) is True
    assert MainWindow._can_retry_error(ErrorType.DOCX_CORRUPTION_RISK.value) is False
    assert MainWindow._should_suggest_diagnostics(ErrorType.SYSTEM_ERROR.value) is True
    assert MainWindow._should_suggest_diagnostics(ErrorType.MODEL_ERROR.value) is True
    assert MainWindow._should_suggest_diagnostics(ErrorType.USER_ACTION_REQUIRED.value) is False
    assert MainWindow._can_back_to_options_after_error(ErrorType.MODEL_ERROR.value) is True
    assert MainWindow._can_back_to_options_after_error(ErrorType.DOCX_CORRUPTION_RISK.value) is False
    assert "Phase111" in (MainWindow._error_recovery_hint(ErrorType.MODEL_ERROR.value) or "")


def test_settings_view_lists_and_clears_diagnostics(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    bundle = service.export_diagnostic_bundle(tmp_path / "diagnostics")
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "information",
        lambda _parent, title, message: messages.append((title, message)),
    )
    window = MainWindow(task_service=service)

    window._refresh_settings()
    qapp.processEvents()

    assert bundle.diagnostic_id[:16] in window.settings_view.diagnostics.text()
    assert "已脱敏" in window.settings_view.diagnostics.text()

    window._clear_diagnostics()
    qapp.processEvents()

    assert not Path(bundle.file_path).exists()
    assert "暂无导出记录" in window.settings_view.diagnostics.text()
    assert messages and "已删除 1 个诊断包文件" in messages[-1][1]
    window.close()


def test_settings_view_clears_cache_files_without_touching_database(qapp, tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    db = initialize_database(data_dir / "app.sqlite")
    service = TaskService(db=db)
    cache = data_dir / "cache"
    cache.mkdir(parents=True)
    (cache / "preview.tmp").write_bytes(b"1234")
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "information",
        lambda _parent, title, message: messages.append((title, message)),
    )
    window = MainWindow(task_service=service)

    window._clear_cache()
    qapp.processEvents()

    assert not cache.exists()
    assert db.db_path.exists()
    assert messages and "删除 1 个文件" in messages[-1][1]
    assert "数据库、诊断包和用户输出目录不会被此操作删除" in messages[-1][1]
    window.close()


def test_desktop_packaged_smoke_entrypoint(qapp):
    assert run_packaged_smoke() == 0


def test_desktop_packaged_smoke_writes_optional_output_file(qapp, tmp_path: Path, monkeypatch):
    smoke_output = tmp_path / "packaged-smoke-output.txt"
    monkeypatch.setenv("THESIS_FORMAT_TOOL_SMOKE_OUTPUT", str(smoke_output))

    assert run_packaged_smoke() == 0

    text = smoke_output.read_text(encoding="utf-8")
    assert "THESIS_FORMAT_TOOL_SMOKE_OK" in text
    assert "论文格式检查与自动修订工具" in text


def test_result_view_shows_phase110_summary(qapp, tmp_path: Path):
    view = ResultView()

    view.set_result(
        task_id="task-phase110",
        output_dir=tmp_path,
        message="Phase110 模板骨架重建完成",
        summary={
            "mode": "phase110_template_skeleton",
            "status": "PASS",
            "phase110": {"parity_status": "PASS"},
            "acceptance_status": "PASS",
            "acceptance_deliverable": True,
            "acceptance_gate_status_counts": {"PASS": 9},
            "section_judgment_complete": True,
            "judged_section_node_count": 82,
            "missing_section_judgment_count": 0,
            "section_node_count": 82,
            "empty_section_node_count": 0,
            "section_content_warning_count": 0,
            "section_content_scope_counts": {"direct": 70, "descendant_only": 12, "object_only": 0, "empty": 0},
            "risky_object_count": 2,
            "risky_object_policy_status": "WARNING",
            "risky_object_policy_action": "conservative_visible_anchor_only_requires_manual_or_future_part_merge",
            "reference_anchor_policy": {
                "paragraphs_preserved": 2,
                "external_hyperlinks": 1,
                "internal_hyperlinks": 1,
                "bookmark_starts": 1,
                "field_references": 1,
            },
            "list_numbering_policy": {
                "paragraphs_preserved": 3,
                "num_definitions_merged": 1,
                "abstract_num_definitions_merged": 1,
            },
            "caption_reference_policy": {
                "figure_caption_label_count": 4,
                "table_caption_label_count": 2,
                "body_figure_reference_count": 5,
                "body_table_reference_count": 3,
                "unresolved_caption_reference_count": 0,
            },
            "caption_field_policy": {
                "paragraphs_preserved": 2,
                "sequence_fields": 2,
            },
            "figure_caption_label_count": 4,
            "table_caption_label_count": 2,
            "body_figure_reference_count": 5,
            "body_table_reference_count": 3,
            "caption_sequence_field_count": 2,
            "unresolved_caption_reference_count": 0,
            "source_package_parts_copied": 4,
            "source_sidecar_relationships_copied": 1,
            "source_package_part_remap_count": 2,
            "source_package_part_relationship_remap_count": 1,
            "pdf_gate_status": "PASS",
            "pdf_ok": True,
            "deliverable": True,
            "delivery_message": "可交付：Phase110 模板骨架重建未发现阻断问题",
        },
    )

    text = view.summary.text()
    assert "Phase110 模板骨架重建" in text
    assert "Phase110验收：PASS" in text
    assert "已判断 82 / 82 项" in text
    assert "章节节点 82" in text
    assert "小节内容判断" in text
    assert "直接内容 70 项" in text
    assert "P2高风险对象：2 项" in text
    assert "引用锚点保留：段落 2 项" in text
    assert "列表编号保留：段落 3 项" in text
    assert "对象包链路保留：package parts 4 项，sidecar rels 1 项" in text
    assert "图表题引用：图题 4 项，表题 2 项" in text
    assert "题注SEQ字段保留：段落 2 项，字段 2 项" in text
    assert "Phase110 PDF Gate：PASS" in text
    view.close()


def test_result_view_shows_phase111_summary(qapp, tmp_path: Path):
    view = ResultView()

    view.set_result(
        task_id="task-phase111",
        output_dir=tmp_path,
        message="Phase111 AI-first 重建完成",
        summary={
            "mode": "phase111_ai_first",
            "status": "PASS",
            "official_gate_status": "PASS",
            "package_validation_status": "PASS",
            "content_lock_status": "PASS",
            "structure_index_status": "PASS",
            "front_section_evidence_status": "PASS",
            "render_status": "PASS",
            "structural_qa_status": "PASS",
            "visual_qa_status": "PASS",
            "pdf_export_provider": "word_com",
            "pdf_export_attempts": ["word_com"],
            "toc_page_materialization_status": "SKIP",
            "render_round_count": 1,
            "repair_execution_count": 0,
            "repair_applied_count": 0,
            "toc_style_visual_indent_fallback_count": 2,
            "gemini_visual_qa_status": "PASS",
            "ai_mode": "gemini",
            "cover_mapping_source": "gemini",
            "front_template_mode": "reference_cover_ai_mapped",
            "front_slot_count": 4,
            "front_slot_roles": ["cover", "abstract_cn", "toc", "body"],
            "front_slot_cover_detected": True,
            "front_slot_toc_detected": True,
            "front_matter_boundary_policy": "page_break",
            "body_start_break_policy": "section_break_next_page",
            "between_chapters_boundary_policy": "page_break",
            "toc_static_entry_count": 7,
            "toc_static_pageref_count": 7,
            "toc_bookmark_target_count": 7,
            "chapter_count": 7,
            "table_count": 30,
            "image_count": 57,
            "equation_count": 2,
            "deliverable": True,
        },
    )

    text = view.summary.text()
    assert "Phase111 AI-first Markdown 重建" in text
    assert "Phase111：PASS" in text
    assert "表格 30 项" in text
    assert "封面映射 gemini" in text
    assert "Phase111 交付 Gate" in text
    assert "content-lock PASS" in text
    assert "structure-index PASS" in text
    assert "Phase111 PDF：provider word_com" in text
    assert "物化目录页码 SKIP" in text
    assert "Phase111 前置/目录" in text
    assert "slot 4 个" in text
    assert "TOC fallback 7 项" in text
    assert "PAGEREF 7 项" in text
    assert "bookmark 7 项" in text
    assert "Phase111 分页策略" in text
    assert "正文起点 section_break_next_page" in text
    assert "Phase111 修复/样式证据" in text
    assert "TOC样式缩进fallback 2 项" in text
    view.close()


def test_open_report_falls_back_to_phase110_acceptance_json(qapp, tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    state = service.create_task(
        CreateTaskRequest(
            template_path=create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True),
            thesis_path=create_minimal_docx(tmp_path / "thesis.docx", include_heading_styles=True),
            output_dir=tmp_path / "out",
        )
    )
    task_dir = tmp_path / "out" / state.task_id
    task_dir.mkdir(parents=True)
    (task_dir / "formatted.docx").write_bytes(b"not-used")
    acceptance = task_dir / "phase110_acceptance_report.json"
    acceptance.write_text('{"schema_version":"phase110_acceptance.v1","status":"PASS"}', encoding="utf-8")

    opened: list[str] = []
    monkeypatch.setattr(
        "client.desktop.main.QDesktopServices.openUrl",
        lambda url: opened.append(url.toLocalFile()) or True,
    )
    window = MainWindow(task_service=service)
    window.current_task_id = state.task_id

    window._open_report()

    assert opened and Path(opened[-1]) == acceptance
    window.close()
