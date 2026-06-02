from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QLabel, QWidget

from client.desktop.widgets.common import body_label, nav_row, primary_button, scrollable_vertical_page, secondary_button, title_label
from tools.app.models import DiagnosticSummary, HistoryTaskSummary, ProviderCapabilityState, TemplateSummary
from tools.db.database import DEFAULT_DB_PATH
from tools.environment.preflight import PreflightReport, run_preflight


class SettingsView(QWidget):
    refresh_requested = Signal()
    clear_history_requested = Signal()
    clear_cache_requested = Signal()
    clear_templates_requested = Signal()
    clear_diagnostics_requested = Signal()
    export_diagnostics_requested = Signal()
    open_data_dir_requested = Signal()
    regenerate_latest_requested = Signal()
    resume_latest_review_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        page, layout = scrollable_vertical_page()
        self.setLayout(page.layout())
        layout = self.layout()
        layout.addWidget(title_label("设置与环境状态"))
        self.provider_status = QLabel("最近能力：尚未检测。")
        self.provider_status.setWordWrap(True)
        self.status = QLabel("尚未检测。")
        self.status.setWordWrap(True)
        layout.addWidget(body_label("这里展示 DeepSeek/Gemini、Word/LibreOffice/PDF Gate、SQLite、docx_tool 等状态；不会显示 API Key 明文。"))
        layout.addWidget(title_label("Provider 能力"))
        layout.addWidget(self.provider_status)
        layout.addWidget(title_label("环境预检明细"))
        layout.addWidget(self.status)
        self.history = QLabel("最近任务：尚未加载。")
        self.history.setWordWrap(True)
        self.templates = QLabel("模板库：尚未加载。")
        self.templates.setWordWrap(True)
        self.diagnostics = QLabel("诊断包：尚未加载。")
        self.diagnostics.setWordWrap(True)
        layout.addWidget(title_label("最近任务"))
        layout.addWidget(self.history)
        layout.addWidget(title_label("模板库"))
        layout.addWidget(self.templates)
        layout.addWidget(title_label("诊断包"))
        layout.addWidget(self.diagnostics)
        layout.addStretch(1)
        refresh = secondary_button("重新检测能力")
        refresh.clicked.connect(self.refresh_requested.emit)
        clear_history = secondary_button("清理历史任务")
        clear_history.clicked.connect(self.clear_history_requested.emit)
        clear_cache = secondary_button("清理缓存文件")
        clear_cache.clicked.connect(self.clear_cache_requested.emit)
        clear_templates = secondary_button("清理模板记录")
        clear_templates.clicked.connect(self.clear_templates_requested.emit)
        clear_diagnostics = secondary_button("删除诊断包")
        clear_diagnostics.clicked.connect(self.clear_diagnostics_requested.emit)
        diagnostics = secondary_button("导出诊断包")
        diagnostics.clicked.connect(self.export_diagnostics_requested.emit)
        resume_latest_review = secondary_button("继续最近待评审任务")
        resume_latest_review.clicked.connect(self.resume_latest_review_requested.emit)
        regenerate_latest = secondary_button("从最近任务重新生成")
        regenerate_latest.clicked.connect(self.regenerate_latest_requested.emit)
        open_data = primary_button("打开数据目录")
        open_data.clicked.connect(self.open_data_dir_requested.emit)
        layout.addWidget(
            nav_row(
                refresh,
                clear_history,
                clear_cache,
                clear_templates,
                clear_diagnostics,
                diagnostics,
                resume_latest_review,
                regenerate_latest,
                open_data,
            )
        )
        self.refresh()

    def refresh(self) -> None:
        self.set_preflight_report(run_preflight())

    def set_preflight_report(self, report: PreflightReport) -> None:
        lines = ["环境预检：" + ("通过" if report.ok else "存在阻断问题")]
        for check in report.checks:
            state = "OK" if check.ok else "WARN" if check.severity == "warning" else "FAIL"
            lines.append(f"- [{state}] {check.name}: {check.message}")
        lines.append(f"- [INFO] data_dir: {DEFAULT_DB_PATH.parent}")
        self.status.setText("\n".join(lines))

    def set_provider_capabilities(self, state: ProviderCapabilityState | None) -> None:
        if state is None or not state.capabilities:
            self.provider_status.setText(
                "最近能力：尚未检测。点击“重新检测能力”后会显示模型与 PDF 工具状态；API Key 不会显示明文。"
            )
            return
        lines = [
            f"能力总览：{_status_label(state.overall_status)}",
            f"说明：{state.overall_message}",
            f"最近检测：{state.checked_at}",
            "隐私：API Key、Prompt、原始请求体和 PDF/图片内容不会在这里显示。",
        ]
        for capability in state.capabilities:
            lines.append("")
            lines.append(
                f"- [{_status_label(capability.status)}] {capability.display_name}："
                f"{_redact_display_text(capability.user_message)}"
            )
            if capability.model_name:
                lines.append(f"  模型：{_redact_display_text(capability.model_name)}")
            for detail in capability.details:
                lines.append(f"  {_redact_display_text(detail)}")
            if capability.error_message:
                lines.append(f"  处理建议：{_friendly_error(capability.error_message)}")
        self.provider_status.setText("\n".join(lines))

    def set_history(self, tasks: list[HistoryTaskSummary]) -> None:
        if not tasks:
            self.history.setText("最近任务：暂无历史任务。")
            return
        lines = []
        for task in tasks:
            lines.append(
                f"- {task.task_id[:12]} | {task.status}/{task.stage} | {task.progress}% | "
                f"{task.thesis_name or '未知论文'} | 输出：{task.output_dir or '无'}"
            )
        self.history.setText("\n".join(lines))

    def set_templates(self, templates: list[TemplateSummary]) -> None:
        if not templates:
            self.templates.setText("模板库：暂无模板记录。")
            return
        lines = []
        for template in templates:
            lines.append(
                f"- {template.template_name} | 最近使用：{template.last_used_at or template.created_at} | {Path(template.file_path).name}"
            )
        self.templates.setText("\n".join(lines))

    def set_diagnostics(self, diagnostics: list[DiagnosticSummary]) -> None:
        if not diagnostics:
            self.diagnostics.setText("诊断包：暂无导出记录。")
            return
        lines = []
        for item in diagnostics:
            size = _format_size(item.file_size) if item.file_size is not None else "文件缺失"
            redacted = "已脱敏" if item.redacted else "未标记脱敏"
            lines.append(
                f"- {item.diagnostic_id[:16]} | {redacted} | {size} | "
                f"任务：{item.task_id[:12] if item.task_id else '无'} | {Path(item.file_path).name}"
            )
        self.diagnostics.setText("\n".join(lines))


def _format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _status_label(status: str) -> str:
    labels = {
        "READY": "可用",
        "DEGRADED": "可降级",
        "UNAVAILABLE": "不可用",
        "BLOCKING": "阻断",
    }
    return labels.get(status, status)


def _friendly_error(message: str) -> str:
    if not message:
        return ""
    friendly = message.replace("CHAT_MODEL_*", "DeepSeek 文本模型配置").replace("ZA_GEMINI_*", "Gemini 视觉模型配置")
    return _redact_display_text(friendly)


def _redact_display_text(value: str) -> str:
    lowered = value.lower()
    if any(token in lowered for token in ["secret", "api_key=", "authorization:", "bearer "]):
        return "敏感信息已隐藏；请在 .env 中检查对应配置。"
    return value
