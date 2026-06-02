"""Desktop GUI entry point for Thesis Format Tool."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Callable

try:  # pragma: no cover - depends on local GUI environment
    from PySide6.QtCore import QThread, QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QMessageBox, QStackedWidget
except ModuleNotFoundError as exc:  # pragma: no cover
    raise SystemExit(
        "PySide6 is required to run the desktop client. Install dependencies with: pip install -r requirements.txt"
    ) from exc

from client.desktop.views.file_select_view import FileSelectView, SelectedFiles
from client.desktop.views.options_view import OptionsView, ProcessOptions
from client.desktop.views.progress_view import ProgressView
from client.desktop.views.result_view import ResultView
from client.desktop.views.review_view import ReviewView
from client.desktop.views.settings_view import SettingsView
from client.desktop.views.welcome_view import WelcomeView
from client.desktop.workers import ReviewResumeWorker, WorkflowWorker, WorkerError
from tools.agents.llm_client import load_chat_model_config
from tools.app.models import CreateTaskRequest, ErrorType, TaskStage, TaskStatus, WorkflowOptions, WorkflowResult
from tools.app.task_service import TaskService
from tools.core.human_review import ReviewDecision
from tools.environment.preflight import PreflightReport, run_preflight
from tools.runtime_paths import PROJECT_ROOT, DATA_DIR


class MainWindow(QMainWindow):
    def __init__(self, task_service: TaskService | None = None) -> None:
        super().__init__()
        self.setWindowTitle("论文格式检查与自动修订工具")
        self.resize(920, 640)
        self.setMinimumSize(760, 520)
        self.task_service = task_service or TaskService()
        self.selected_files: SelectedFiles | None = None
        self.selected_options: ProcessOptions | None = None
        self.current_task_id: str | None = None
        self.output_dir: Path | None = None
        self._active_thread: QThread | None = None
        self._active_worker: object | None = None
        self._gemini_available = False

        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)

        self.welcome_view = WelcomeView()
        self.file_select_view = FileSelectView()
        self.options_view = OptionsView()
        self.progress_view = ProgressView()
        self.review_view = ReviewView()
        self.result_view = ResultView()
        self.settings_view = SettingsView()

        for view in [
            self.welcome_view,
            self.file_select_view,
            self.options_view,
            self.progress_view,
            self.review_view,
            self.result_view,
            self.settings_view,
        ]:
            self.stack.addWidget(view)

        self._connect_signals()
        self.stack.setCurrentWidget(self.welcome_view)
        self._refresh_settings()

    def _connect_signals(self) -> None:
        self.welcome_view.start_requested.connect(lambda: self.stack.setCurrentWidget(self.file_select_view))
        self.welcome_view.settings_requested.connect(self._show_settings)
        self.file_select_view.back_requested.connect(lambda: self.stack.setCurrentWidget(self.welcome_view))
        self.file_select_view.files_selected.connect(self._on_files_selected)
        self.options_view.back_requested.connect(lambda: self.stack.setCurrentWidget(self.file_select_view))
        self.options_view.options_selected.connect(self._on_options_selected)
        self.progress_view.cancel_requested.connect(self._cancel_current_task)
        self.progress_view.retry_requested.connect(self._retry_current_task)
        self.progress_view.back_to_files_requested.connect(self._back_to_files_after_error)
        self.progress_view.back_to_options_requested.connect(self._back_to_options_after_error)
        self.review_view.back_requested.connect(lambda: self.stack.setCurrentWidget(self.progress_view))
        self.review_view.review_completed.connect(self._on_review_completed)
        self.result_view.restart_requested.connect(self._restart)
        self.result_view.open_output_requested.connect(self._open_output_dir)
        self.result_view.open_formatted_requested.connect(self._open_formatted_docx)
        self.result_view.open_review_docx_requested.connect(self._open_review_docx)
        self.result_view.open_report_requested.connect(self._open_report)
        self.result_view.open_comparison_requested.connect(self._open_comparison)
        self.result_view.rollback_requested.connect(self._rollback_current_task)
        self.result_view.preview_requested.connect(self._preview_current_task)
        self.result_view.export_position_summary_requested.connect(self._export_position_summary)
        self.settings_view.refresh_requested.connect(self._refresh_settings)
        self.settings_view.clear_history_requested.connect(self._clear_history)
        self.settings_view.clear_cache_requested.connect(self._clear_cache)
        self.settings_view.clear_templates_requested.connect(self._clear_templates)
        self.settings_view.clear_diagnostics_requested.connect(self._clear_diagnostics)
        self.settings_view.export_diagnostics_requested.connect(self._export_diagnostics)
        self.settings_view.open_data_dir_requested.connect(self._open_data_dir)
        self.settings_view.regenerate_latest_requested.connect(self._regenerate_latest_history_task)
        self.settings_view.resume_latest_review_requested.connect(self._resume_latest_waiting_review_task)

    def _on_files_selected(self, files: SelectedFiles) -> None:
        self.selected_files = files
        self.output_dir = files.output_dir
        self._refresh_option_capabilities()
        self.stack.setCurrentWidget(self.options_view)

    def _on_options_selected(self, options: ProcessOptions) -> None:
        self.selected_options = options
        if self.selected_files is None:
            QMessageBox.warning(self, "缺少文件", "请先选择模板、论文和输出目录。")
            self.stack.setCurrentWidget(self.file_select_view)
            return
        report = run_preflight(output_dir=self.selected_files.output_dir)
        if not report.ok:
            self._show_preflight_blocking(report)
            return
        self.stack.setCurrentWidget(self.progress_view)
        self.progress_view.set_running()
        self.progress_view.reset_logs()
        self.progress_view.set_state("正在执行完整格式处理流程", 5)
        self._start_workflow_worker()

    def _start_workflow_worker(self) -> None:
        if self.selected_files is None or self.selected_options is None:
            return
        request = CreateTaskRequest(
            template_path=self.selected_files.template_path,
            thesis_path=self.selected_files.thesis_path,
            output_dir=self.selected_files.output_dir,
        )
        worker = WorkflowWorker(self.task_service, request, self._workflow_options())
        self._run_worker(worker, self._handle_workflow_result, self._handle_worker_error)

    def _on_review_completed(self, decisions: list[ReviewDecision]) -> None:
        if not self.current_task_id:
            QMessageBox.warning(self, "缺少任务", "当前没有可继续的人工评审任务。")
            return
        if self.selected_options is None:
            self.selected_options = ProcessOptions(auto_fix=True, check_only=False, review_docx=False)
        self.stack.setCurrentWidget(self.progress_view)
        self.progress_view.set_running()
        self.progress_view.reset_logs()
        self.progress_view.set_state("正在根据人工评审继续处理", 75)
        worker = ReviewResumeWorker(self.task_service, self.current_task_id, decisions, self._workflow_options())
        self._run_worker(worker, self._handle_workflow_result, self._handle_worker_error)

    def _workflow_options(self) -> WorkflowOptions:
        options = self.selected_options or ProcessOptions()
        phase111_enabled = (
            options.phase111_rebuild
            and not options.compatibility_patch_mode
            and options.auto_fix
            and not options.check_only
        )
        phase111_ai_mode = "gemini" if self._gemini_available else "deterministic_fallback"
        return WorkflowOptions(
            auto_fix=options.auto_fix,
            check_only=options.check_only,
            review_docx=options.review_docx,
            refresh_fields=options.refresh_fields,
            require_review=True,
            use_llm=options.smart_planning and load_chat_model_config().is_configured,
            run_ooxml_validation=False,
            template_first_rebuild=(
                options.template_first_rebuild
                and not phase111_enabled
                and not options.phase110_rebuild
                and not options.compatibility_patch_mode
                and options.auto_fix
                and not options.check_only
            ),
            phase111_rebuild=phase111_enabled,
            phase111_ai_mode=phase111_ai_mode,
            phase111_cover_mapping_mode=phase111_ai_mode,
            phase111_collect_vision_evidence=True,
            phase111_render_extraction_pages=True,
            phase111_gemini_visual_qa=bool(options.visual_qa and self._gemini_available),
            phase111_max_repair_rounds=2,
            phase111_prefer_word_pdf=True,
            phase111_export_pdf=True,
            phase110_rebuild=(
                options.phase110_rebuild
                and not phase111_enabled
                and not options.compatibility_patch_mode
                and options.auto_fix
                and not options.check_only
            ),
            phase110_pdf_gate=True,
            phase110_prefer_word_pdf=True,
            visual_qa=options.visual_qa and not options.check_only and (phase111_enabled or not options.phase110_rebuild),
            visual_qa_require_review=True,
        )

    def _run_worker(
        self,
        worker: WorkflowWorker | ReviewResumeWorker,
        completed_slot: Callable[[WorkflowResult], None],
        failed_slot: Callable[[WorkerError], None],
    ) -> None:
        if self._active_thread is not None:
            QMessageBox.information(self, "正在处理", "当前任务仍在执行，请稍候。")
            return
        thread = QThread(self)
        self._active_thread = thread
        self._active_worker = worker
        worker.moveToThread(thread)
        worker.progress.connect(self.progress_view.set_state)
        worker.progress_event.connect(self.progress_view.handle_progress_event)
        worker.completed.connect(completed_slot)
        worker.failed.connect(failed_slot)
        worker.completed.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_worker)
        thread.start()

    def _clear_worker(self) -> None:
        self._active_worker = None
        self._active_thread = None

    def _handle_workflow_result(self, result: WorkflowResult) -> None:
        self.current_task_id = result.task_id
        if self.selected_files is not None:
            self.output_dir = self.selected_files.output_dir / result.task_id
        self.progress_view.set_state(result.message, 100)
        if result.status == TaskStatus.WAITING_REVIEW:
            review_state = self.task_service.get_review_queue_state_for_task(result.task_id)
            self.review_view.set_cards(review_state.cards)
            self.stack.setCurrentWidget(self.review_view)
            return
        if result.status == TaskStatus.CANCELLED:
            self.progress_view.set_cancelled(result.message)
            self.stack.setCurrentWidget(self.progress_view)
            return
        self.result_view.set_result(
            task_id=result.task_id,
            output_dir=self.output_dir or Path("."),
            message=result.message,
            summary=result.summary,
        )
        self._refresh_result_capabilities()
        self.result_view.set_snapshot(self.task_service.get_workflow_snapshot(result.task_id))
        self.result_view.set_position_changes(self.task_service.list_position_changes(result.task_id))
        self.stack.setCurrentWidget(self.result_view)

    def _handle_worker_error(self, error: WorkerError) -> None:
        if error.task_id:
            self.current_task_id = error.task_id
        can_retry = self._can_retry_error(error.error_type)
        self.progress_view.set_failed(
            error.title,
            error.message,
            can_retry=can_retry,
            error_type=error.error_type,
            suggest_diagnostics=self._should_suggest_diagnostics(error.error_type),
            can_back_to_options=self._can_back_to_options_after_error(error.error_type),
            recovery_hint=self._error_recovery_hint(error.error_type),
        )
        self.stack.setCurrentWidget(self.progress_view)

    @staticmethod
    def _can_retry_error(error_type: str | None) -> bool:
        if error_type in {ErrorType.BLOCKING_ERROR.value, ErrorType.DOCX_CORRUPTION_RISK.value}:
            return False
        return True

    @staticmethod
    def _should_suggest_diagnostics(error_type: str | None) -> bool:
        return error_type in {
            ErrorType.SYSTEM_ERROR.value,
            ErrorType.MODEL_ERROR.value,
            ErrorType.DOCX_CORRUPTION_RISK.value,
        }

    @staticmethod
    def _can_back_to_options_after_error(error_type: str | None) -> bool:
        return error_type in {
            ErrorType.MODEL_ERROR.value,
            ErrorType.RETRYABLE_ERROR.value,
            ErrorType.BLOCKING_ERROR.value,
            ErrorType.SYSTEM_ERROR.value,
        }

    @staticmethod
    def _error_recovery_hint(error_type: str | None) -> str | None:
        if error_type == ErrorType.MODEL_ERROR.value:
            return (
                "Phase111 AI-first 模式依赖 Gemini。请先检查设置页里的 ZA_GEMINI 配置，"
                "或返回处理选项改用推荐的 Phase110 模板骨架重建。"
            )
        if error_type == ErrorType.BLOCKING_ERROR.value:
            return "当前输出未通过交付 Gate。可返回处理选项切换为 Phase110 或调整视觉审核/域刷新选项后重试。"
        if error_type == ErrorType.RETRYABLE_ERROR.value:
            return "这是可重试错误。如果连续失败，可返回处理选项切换处理模式后再运行。"
        if error_type == ErrorType.SYSTEM_ERROR.value:
            return "系统错误通常需要诊断包；也可返回处理选项切换到稳定模式后重试。"
        return None

    def _retry_current_task(self) -> None:
        if self._active_thread is not None:
            QMessageBox.information(self, "正在处理", "当前任务仍在执行，请稍候。")
            return
        if self.selected_files is None or self.selected_options is None:
            QMessageBox.warning(self, "无法重试", "缺少文件或处理选项，请返回文件选择页重新开始。")
            self.stack.setCurrentWidget(self.file_select_view)
            return
        self.current_task_id = None
        self.output_dir = self.selected_files.output_dir
        self.stack.setCurrentWidget(self.progress_view)
        self.progress_view.set_running()
        self.progress_view.reset_logs()
        self.progress_view.set_state("正在重试完整格式处理流程", 5)
        self._start_workflow_worker()

    def _back_to_files_after_error(self) -> None:
        if self._active_thread is not None:
            QMessageBox.information(self, "正在处理", "当前任务仍在执行，请稍候。")
            return
        self.current_task_id = None
        self.output_dir = self.selected_files.output_dir if self.selected_files else None
        self.stack.setCurrentWidget(self.file_select_view)

    def _back_to_options_after_error(self) -> None:
        if self._active_thread is not None:
            QMessageBox.information(self, "正在处理", "当前任务仍在执行，请稍候。")
            return
        if self.selected_files is None:
            QMessageBox.warning(self, "缺少文件", "缺少文件选择上下文，请返回文件选择页重新开始。")
            self.stack.setCurrentWidget(self.file_select_view)
            return
        self.current_task_id = None
        self.output_dir = self.selected_files.output_dir
        self._refresh_option_capabilities()
        self.stack.setCurrentWidget(self.options_view)

    def _cancel_current_task(self) -> None:
        if self._active_thread is not None:
            cancel = getattr(self._active_worker, "cancel", None)
            if callable(cancel):
                cancel()
                self.progress_view.set_cancelling()
                return
            QMessageBox.information(self, "正在处理", "当前阶段正在写入文件，请等待其安全结束后再重新开始。")
            return
        if self.current_task_id:
            self.task_service.update_status(
                self.current_task_id,
                status=TaskStatus.CANCELLED,
                stage=TaskStage.FAILED,
                progress=0,
                error_message="用户取消任务",
            )
        self._restart()

    def _restart(self) -> None:
        self.selected_files = None
        self.selected_options = None
        self.current_task_id = None
        self.output_dir = None
        self.stack.setCurrentWidget(self.welcome_view)

    def _open_output_dir(self) -> None:
        if not self.output_dir:
            QMessageBox.information(self, "无输出目录", "当前没有可打开的输出目录。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output_dir)))

    def _open_task_output(self, output_key: str, empty_title: str, empty_message: str) -> None:
        if not self.current_task_id:
            QMessageBox.information(self, empty_title, empty_message)
            return
        state = self.task_service.get_task_state(self.current_task_id)
        target = state.outputs.get(output_key) if state else None
        if not target:
            QMessageBox.information(self, empty_title, empty_message)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _open_formatted_docx(self) -> None:
        self._open_task_output(
            "formatted_docx",
            "无格式化论文",
            "当前任务尚未生成格式化论文；仅检查模式不会写出 formatted.docx。",
        )

    def _open_review_docx(self) -> None:
        self._open_task_output(
            "review_docx",
            "无审阅版",
            "当前任务未生成带批注审阅版 DOCX，请在处理选项中启用该功能。",
        )

    def _open_report(self) -> None:
        if not self.current_task_id:
            QMessageBox.information(self, "无报告", "当前任务尚未生成报告。")
            return
        state = self.task_service.get_task_state(self.current_task_id)
        outputs = state.outputs if state else {}
        target = (
            outputs.get("report_html")
            or outputs.get("phase111_pipeline_summary")
            or outputs.get("phase111_latest_output")
            or outputs.get("phase110_acceptance_report")
            or outputs.get("phase110_pipeline_summary")
            or outputs.get("delivery_manifest")
        )
        if not target:
            QMessageBox.information(self, "无报告", "当前任务尚未生成 HTML/验收报告。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _open_comparison(self) -> None:
        self._open_task_output("comparison_md", "无对比摘要", "当前任务尚未生成修改前后对比摘要。")

    def _export_position_summary(self) -> None:
        if not self.current_task_id:
            QMessageBox.information(self, "无法导出", "当前没有可导出的位置摘要。")
            return
        try:
            path = self.task_service.write_position_summary_markdown(self.current_task_id)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", f"{exc}\n\n原文件未受影响。")
            return
        QMessageBox.information(
            self,
            "位置摘要已导出",
            (
                f"已生成位置摘要：\n{path}\n\n"
                "该文件只包含位置标签、短预览、结构化动作和状态；不包含 API Key、Prompt、原始 OOXML 或论文全文。"
            ),
        )
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _preview_current_task(self) -> None:
        if not self.current_task_id:
            QMessageBox.information(self, "无可预览任务", "当前没有可预览的任务。")
            return
        state = self.task_service.get_task_state(self.current_task_id)
        existing_pdf = state.outputs.get("preview_pdf") if state else None
        if existing_pdf:
            QDesktopServices.openUrl(QUrl.fromLocalFile(existing_pdf))
            return
        try:
            result = self.task_service.generate_pdf_preview(self.current_task_id)
        except Exception as exc:
            QMessageBox.warning(self, "预览生成失败", f"{exc}\n\n可继续使用报告和对比摘要。")
            return
        if result.ok and result.pdf_path:
            self.result_view.set_snapshot(self.task_service.get_workflow_snapshot(self.current_task_id))
            self.result_view.set_position_changes(self.task_service.list_position_changes(self.current_task_id))
            QDesktopServices.openUrl(QUrl.fromLocalFile(result.pdf_path))
            return
        QMessageBox.information(self, "预览不可用", f"{result.message}\n\n可继续使用报告和对比摘要。")

    def _rollback_current_task(self) -> None:
        if not self.current_task_id:
            QMessageBox.information(self, "无法回滚", "当前没有可回滚的任务。")
            return
        try:
            result = self.task_service.rollback_task(self.current_task_id)
        except Exception as exc:
            QMessageBox.warning(self, "回滚失败", f"{exc}\n\n原文件未受影响。")
            return
        QMessageBox.information(
            self,
            "回滚副本已生成",
            (
                f"已生成回滚副本：\n{result.rolled_back_docx}\n\n"
                "原始论文和当前格式化论文均未被覆盖。"
            ),
        )
        if self.current_task_id:
            self.result_view.set_snapshot(self.task_service.get_workflow_snapshot(self.current_task_id))
            self.result_view.set_position_changes(self.task_service.list_position_changes(self.current_task_id))

    def _regenerate_latest_history_task(self) -> None:
        history = self.task_service.list_history(limit=1)
        if not history:
            QMessageBox.information(self, "无法重新生成", "当前没有历史任务。")
            return
        latest = history[0]
        try:
            result = self.task_service.regenerate_from_history(latest.task_id)
        except Exception as exc:
            QMessageBox.warning(self, "重新生成失败", f"{exc}\n\n原历史任务未受影响。")
            return
        self.current_task_id = result.new_task_id
        state = self.task_service.get_task_state(result.new_task_id)
        if state and latest.output_dir:
            self.output_dir = Path(latest.output_dir) / result.new_task_id
        self._refresh_settings()
        QMessageBox.information(
            self,
            "重新生成完成",
            (
                f"已从最近历史任务重新生成输出：\n{result.new_task_id}\n\n"
                "原历史任务和原始论文均未被覆盖。"
            ),
        )

    def _resume_latest_waiting_review_task(self) -> None:
        task = self.task_service.find_latest_waiting_review_task()
        if task is None:
            QMessageBox.information(self, "无需继续评审", "当前没有等待人工评审的历史任务。")
            return
        try:
            review_state = self.task_service.get_review_queue_state_for_task(task.task_id)
        except Exception as exc:
            QMessageBox.warning(self, "无法恢复评审", f"{exc}\n\n原历史任务未受影响。")
            return
        self.current_task_id = task.task_id
        self.selected_options = self.selected_options or ProcessOptions(auto_fix=True, check_only=False, review_docx=False)
        if task.output_dir:
            self.output_dir = Path(task.output_dir) / task.task_id
        self.review_view.set_cards(review_state.cards)
        self.stack.setCurrentWidget(self.review_view)

    def _show_settings(self) -> None:
        self._refresh_settings()
        self.stack.setCurrentWidget(self.settings_view)

    def _refresh_option_capabilities(self) -> None:
        report = run_preflight(output_dir=self.selected_files.output_dir if self.selected_files else None)
        word = next((check for check in report.checks if check.name == "word"), None)
        self.options_view.set_word_refresh_available(bool(word and word.ok), word.message if word else None)
        gemini = next((check for check in report.checks if check.name == "za_gemini_config"), None)
        self._gemini_available = bool(gemini and gemini.ok)
        self.options_view.set_visual_qa_available(self._gemini_available, gemini.message if gemini else None)
        self.options_view.set_phase111_ai_available(self._gemini_available, gemini.message if gemini else None)

    def _refresh_result_capabilities(self) -> None:
        report = run_preflight(output_dir=self.output_dir)
        libreoffice = next((check for check in report.checks if check.name == "libreoffice"), None)
        word = next((check for check in report.checks if check.name == "word"), None)
        available = bool((word and word.ok) or (libreoffice and libreoffice.ok))
        if word and word.ok:
            message = f"{word.message}；PDF Gate 将优先使用 Word COM"
        elif libreoffice:
            message = libreoffice.message
        else:
            message = None
        self.result_view.set_preview_available(available, message)

    def _show_preflight_blocking(self, report: PreflightReport) -> None:
        blocking = [check for check in report.checks if check.severity == "blocking" and not check.ok]
        message = "当前环境存在阻断问题，请先按设置页提示修复后再开始任务。"
        if blocking:
            message += "\n\n" + "\n".join(f"- {check.name}: {check.message}" for check in blocking)
        self.settings_view.set_preflight_report(report)
        provider_state = self.task_service.latest_provider_capabilities()
        if provider_state is not None:
            self.settings_view.set_provider_capabilities(provider_state)
        self.stack.setCurrentWidget(self.settings_view)
        QMessageBox.warning(self, "环境需要修复", message)

    def _refresh_settings(self) -> None:
        provider_state = self.task_service.refresh_provider_capabilities()
        self.settings_view.set_provider_capabilities(provider_state)
        if provider_state is not None:
            report = run_preflight()
            self.settings_view.set_preflight_report(report)
        else:
            self.settings_view.refresh()
        self.settings_view.set_history(self.task_service.list_history())
        self.settings_view.set_templates(self.task_service.list_templates())
        self.settings_view.set_diagnostics(self.task_service.list_diagnostics())

    def _clear_history(self) -> None:
        count = self.task_service.clear_history()
        self._refresh_settings()
        QMessageBox.information(self, "清理完成", f"已清理 {count} 条历史任务记录。")

    def _clear_cache(self) -> None:
        result = self.task_service.clear_cache_files()
        self._refresh_settings()
        QMessageBox.information(
            self,
            "清理完成",
            (
                f"已扫描 {result.roots_scanned} 个缓存目录，删除 {result.files_deleted} 个文件、"
                f"{result.dirs_deleted} 个目录，释放约 {_format_bytes(result.bytes_deleted)}。"
                f"\n失败项：{result.failures}。数据库、诊断包和用户输出目录不会被此操作删除。"
            ),
        )

    def _clear_templates(self) -> None:
        count = self.task_service.clear_templates()
        self._refresh_settings()
        QMessageBox.information(self, "清理完成", f"已清理 {count} 条模板记录。")

    def _clear_diagnostics(self) -> None:
        result = self.task_service.clear_diagnostics()
        self._refresh_settings()
        QMessageBox.information(
            self,
            "清理完成",
            (
                f"已删除 {result.files_deleted} 个诊断包文件，清理 {result.records_deleted} 条诊断记录。"
                f"\n缺失文件记录：{result.files_missing} 条；删除失败：{result.files_failed} 个。"
            ),
        )

    def _export_diagnostics(self) -> None:
        default_dir = self.task_service.db.db_path.parent / "diagnostics"
        selected = QFileDialog.getExistingDirectory(self, "选择诊断包导出目录", str(default_dir))
        if not selected:
            return
        result = self.task_service.export_diagnostic_bundle(selected, task_id=self.current_task_id)
        QMessageBox.information(
            self,
            "诊断包已导出",
            f"已生成脱敏诊断包：\n{result.file_path}\n\n不会包含 API Key、论文全文、完整 Prompt 或原始 OOXML。",
        )
        self._refresh_settings()

    def _open_data_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.task_service.db.db_path.parent)))


def run_packaged_smoke() -> int:
    """Validate packaged resources without opening an interactive window."""

    from tools.environment.preflight import run_preflight

    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    report = run_preflight()
    payload = {
        "ok": bool(report.ok),
        "window_title": window.windowTitle(),
        "stack_count": window.stack.count(),
        "project_root": str(PROJECT_ROOT),
        "data_dir": str(DATA_DIR),
        "checks": [check.name for check in report.checks],
    }
    marker = "THESIS_FORMAT_TOOL_SMOKE_OK " + json.dumps(payload, ensure_ascii=False, sort_keys=True)
    print(marker, flush=True)
    smoke_output = os.environ.get("THESIS_FORMAT_TOOL_SMOKE_OUTPUT")
    if smoke_output:
        smoke_output_path = Path(smoke_output).expanduser()
        smoke_output_path.parent.mkdir(parents=True, exist_ok=True)
        smoke_output_path.write_text(marker + "\n", encoding="utf-8")
    window.close()
    app.quit()
    return 0 if report.ok and window.stack.count() >= 6 else 2


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def main() -> int:
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    if os.environ.get("THESIS_FORMAT_TOOL_SMOKE") == "1" or "--smoke" in sys.argv:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        code = run_packaged_smoke()
        if getattr(sys, "frozen", False):  # pragma: no cover - packaged runtime behavior
            os._exit(code)
        return code
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
