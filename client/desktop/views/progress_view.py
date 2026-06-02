from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QProgressBar, QWidget

from client.desktop.widgets.common import body_label, nav_row, scrollable_vertical_page, secondary_button, title_label


class ProgressView(QWidget):
    cancel_requested = Signal()
    retry_requested = Signal()
    back_to_files_requested = Signal()
    back_to_options_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        page, layout = scrollable_vertical_page()
        self.setLayout(page.layout())
        layout = self.layout()
        layout.addWidget(title_label("处理进度"))
        self.stage = QLabel("当前阶段：等待开始")
        self.stage.setWordWrap(True)
        self.stage.setStyleSheet("font-size: 15px; font-weight: 600; color: #111827;")
        self.message = QLabel("等待开始")
        self.message.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(body_label("工具会按阶段执行，遇到不确定项会暂停并进入人工评审。"))
        layout.addWidget(self.stage)
        layout.addWidget(self.message)
        layout.addWidget(self.progress)
        self.logs = QPlainTextEdit()
        self.logs.setObjectName("ProgressLog")
        self.logs.setReadOnly(True)
        self.logs.setMinimumHeight(220)
        self.logs.setPlaceholderText("阶段日志会在任务开始后显示。")
        layout.addWidget(body_label("实时日志"))
        layout.addWidget(self.logs, 1)
        layout.addStretch(1)
        self.cancel = secondary_button("取消")
        self.cancel.clicked.connect(self.cancel_requested.emit)
        self.retry = secondary_button("重试")
        self.retry.clicked.connect(self.retry_requested.emit)
        self.back_to_files = secondary_button("返回文件选择")
        self.back_to_files.clicked.connect(self.back_to_files_requested.emit)
        self.back_to_options = secondary_button("返回处理选项")
        self.back_to_options.clicked.connect(self.back_to_options_requested.emit)
        layout.addWidget(nav_row(self.back_to_files, self.back_to_options, self.retry, self.cancel))
        self.set_running()

    def set_state(self, message: str, progress: int) -> None:
        self.message.setText(message)
        self.progress.setValue(progress)

    def reset_logs(self) -> None:
        self.logs.clear()
        self.stage.setText("当前阶段：等待开始")

    def handle_progress_event(self, event: object) -> None:
        if isinstance(event, dict):
            message = str(event.get("message") or "处理中")
            progress = int(event.get("progress") or 0)
            stage = event.get("stage")
            level = str(event.get("level") or "info")
            detail = event.get("detail")
            artifact_path = event.get("artifact_path")
            timestamp = str(event.get("timestamp") or "")
        else:
            message = str(getattr(event, "message", "") or "处理中")
            progress = int(getattr(event, "progress", 0) or 0)
            stage = getattr(event, "stage", None)
            level = str(getattr(event, "level", "info") or "info")
            detail = getattr(event, "detail", None)
            artifact_path = getattr(event, "artifact_path", None)
            timestamp = str(getattr(event, "timestamp", "") or "")
        self.set_state(message, progress)
        if stage:
            self.stage.setText(f"当前阶段：{_stage_label(str(stage))}")
        self.append_log(
            message,
            progress,
            level=level,
            stage=str(stage) if stage else None,
            detail=str(detail) if detail else None,
            artifact_path=str(artifact_path) if artifact_path else None,
            timestamp=timestamp or None,
        )

    def append_log(
        self,
        message: str,
        progress: int,
        *,
        level: str = "info",
        stage: str | None = None,
        detail: str | None = None,
        artifact_path: str | None = None,
        timestamp: str | None = None,
    ) -> None:
        prefix = _level_label(level)
        time_prefix = f"{timestamp} " if timestamp else ""
        stage_part = f"[{_stage_label(stage)}] " if stage else ""
        line = f"{time_prefix}{prefix} {progress:>3}% {stage_part}{message}"
        if detail:
            line += f" | {detail}"
        if artifact_path:
            line += f" | {artifact_path}"
        current = self.logs.toPlainText().splitlines()
        current.append(line)
        if len(current) > 200:
            current = current[-200:]
        self.logs.setPlainText("\n".join(current))
        cursor = self.logs.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.logs.setTextCursor(cursor)

    def set_running(self) -> None:
        self.cancel.setEnabled(True)
        self.retry.setVisible(False)
        self.back_to_files.setVisible(False)
        self.back_to_options.setVisible(False)

    def set_cancelling(self) -> None:
        self.message.setText("正在安全取消；当前阶段到达安全点后会停止。原文件不会被覆盖。")
        self.append_log("用户请求安全取消", self.progress.value(), level="warning", stage="failed")
        self.cancel.setEnabled(False)
        self.retry.setVisible(False)
        self.back_to_files.setVisible(False)
        self.back_to_options.setVisible(False)

    def set_cancelled(self, detail: str = "任务已取消，原文件未被覆盖") -> None:
        self.message.setText(f"{detail}\n\n你可以重试当前任务，或返回文件选择页调整输入文件。")
        self.progress.setValue(0)
        self.stage.setText("当前阶段：已取消")
        self.append_log(detail, 0, level="warning", stage="failed")
        self.cancel.setEnabled(False)
        self.retry.setVisible(True)
        self.retry.setEnabled(True)
        self.back_to_files.setVisible(True)
        self.back_to_options.setVisible(False)

    def set_failed(
        self,
        title: str,
        detail: str,
        *,
        can_retry: bool = True,
        error_type: str | None = None,
        suggest_diagnostics: bool = False,
        can_back_to_options: bool = False,
        recovery_hint: str | None = None,
    ) -> None:
        type_line = f"\n\n错误类型：{error_type}" if error_type else ""
        diagnostics_line = "\n\n建议导出脱敏诊断包并附给维护人员。" if suggest_diagnostics else ""
        recovery_line = f"\n\n{recovery_hint}" if recovery_hint else ""
        self.message.setText(
            f"{title}{type_line}\n\n{detail}{diagnostics_line}{recovery_line}\n\n"
            "原文件未被覆盖。你可以重试当前任务，或返回文件选择页调整输入文件。"
        )
        self.progress.setValue(0)
        self.stage.setText("当前阶段：任务失败")
        self.append_log(f"{title}: {detail}", 0, level="error", stage="failed", detail=error_type)
        self.cancel.setEnabled(False)
        self.retry.setVisible(can_retry)
        self.retry.setEnabled(can_retry)
        self.back_to_files.setVisible(True)
        self.back_to_options.setVisible(can_back_to_options)
        self.back_to_options.setEnabled(can_back_to_options)


def _stage_label(stage: str | None) -> str:
    labels = {
        "created": "创建任务",
        "profiling_template": "读取模板",
        "analyzing_thesis": "分析论文",
        "indexing_positions": "建立索引",
        "planning": "生成结构/计划",
        "human_review": "人工评审",
        "applying": "渲染与导出",
        "verifying": "质量检查",
        "reporting": "生成报告",
        "completed": "完成",
        "failed": "失败/取消",
    }
    return labels.get(stage or "", stage or "处理中")


def _level_label(level: str) -> str:
    labels = {
        "info": "[信息]",
        "warning": "[提醒]",
        "error": "[错误]",
    }
    return labels.get(level, f"[{level}]")
