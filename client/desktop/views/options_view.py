from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QWidget

from client.desktop.widgets.common import body_label, nav_row, primary_button, scrollable_vertical_page, secondary_button, title_label


@dataclass(frozen=True)
class ProcessOptions:
    auto_fix: bool = True
    check_only: bool = False
    review_docx: bool = True
    refresh_fields: bool = False
    smart_planning: bool = True
    visual_qa: bool = True
    template_first_rebuild: bool = False
    phase111_rebuild: bool = True
    phase110_rebuild: bool = False
    compatibility_patch_mode: bool = False


class OptionsView(QWidget):
    options_selected = Signal(object)
    back_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        page, layout = scrollable_vertical_page()
        self.setLayout(page.layout())
        layout = self.layout()
        layout.addWidget(title_label("处理选项"))
        layout.addWidget(body_label("默认使用 Phase111 AI-first Markdown 重建：先生成结构化中间件，再由程序按模板渲染 DOCX/PDF。Phase110 和旧链路保留为高级兼容模式。"))
        self.auto_fix = QCheckBox("检查并自动修订")
        self.auto_fix.setChecked(True)
        self.check_only = QCheckBox("仅检查格式，不修改")
        self.template_first_rebuild = QCheckBox("旧版模板优先重建（兼容留存）")
        self.phase111_rebuild = QCheckBox("推荐模式：Phase111 AI-first Markdown 重建")
        self.phase111_rebuild.setChecked(True)
        self.phase111_status = body_label("Phase111 Gemini：等待环境检查结果。")
        self.phase110_rebuild = QCheckBox("兼容模式：Phase110 模板骨架重建")
        self.compatibility_patch_mode = QCheckBox("兼容模式：在论文副本上应用格式修订（高级）")
        self.review_docx = QCheckBox("生成带批注审阅版")
        self.review_docx.setChecked(True)
        self.refresh_fields = QCheckBox("尝试刷新目录/域（需要 Microsoft Word；不可用时自动跳过）")
        self.smart_planning = QCheckBox("启用智能修订建议（模型不可用时自动使用规则模式）")
        self.smart_planning.setChecked(True)
        self.visual_qa = QCheckBox("生成 PDF 后进行视觉审核（不可用时进入人工 PDF 评审）")
        self.visual_qa.setChecked(True)
        for widget in [
            self.auto_fix,
            self.check_only,
            self.phase111_rebuild,
            self.phase111_status,
            self.phase110_rebuild,
            self.template_first_rebuild,
            self.compatibility_patch_mode,
            self.review_docx,
            self.refresh_fields,
            self.smart_planning,
            self.visual_qa,
        ]:
            layout.addWidget(widget)
        self._connect_mode_toggles()
        layout.addStretch(1)
        back = secondary_button("返回")
        back.clicked.connect(self.back_requested.emit)
        start = primary_button("开始处理")
        start.clicked.connect(self._submit)
        layout.addWidget(nav_row(back, start))

    def _submit(self) -> None:
        self.options_selected.emit(
            ProcessOptions(
                auto_fix=self.auto_fix.isChecked(),
                check_only=self.check_only.isChecked(),
                review_docx=self.review_docx.isChecked(),
                refresh_fields=self.refresh_fields.isEnabled() and self.refresh_fields.isChecked(),
                smart_planning=self.smart_planning.isChecked(),
                visual_qa=self.visual_qa.isChecked(),
                template_first_rebuild=(
                    self.template_first_rebuild.isChecked()
                    and not self.phase111_rebuild.isChecked()
                    and not self.phase110_rebuild.isChecked()
                    and not self.compatibility_patch_mode.isChecked()
                ),
                phase111_rebuild=self.phase111_rebuild.isChecked() and not self.compatibility_patch_mode.isChecked(),
                phase110_rebuild=(
                    self.phase110_rebuild.isChecked()
                    and not self.phase111_rebuild.isChecked()
                    and not self.compatibility_patch_mode.isChecked()
                ),
                compatibility_patch_mode=self.compatibility_patch_mode.isChecked(),
            )
        )

    def _connect_mode_toggles(self) -> None:
        self.phase111_rebuild.toggled.connect(lambda checked: self._select_exclusive_mode(self.phase111_rebuild) if checked else None)
        self.phase110_rebuild.toggled.connect(lambda checked: self._select_exclusive_mode(self.phase110_rebuild) if checked else None)
        self.template_first_rebuild.toggled.connect(lambda checked: self._select_exclusive_mode(self.template_first_rebuild) if checked else None)
        self.compatibility_patch_mode.toggled.connect(lambda checked: self._select_exclusive_mode(self.compatibility_patch_mode) if checked else None)

    def _select_exclusive_mode(self, active: QCheckBox) -> None:
        for checkbox in [
            self.phase111_rebuild,
            self.phase110_rebuild,
            self.template_first_rebuild,
            self.compatibility_patch_mode,
        ]:
            if checkbox is active:
                continue
            checkbox.blockSignals(True)
            checkbox.setChecked(False)
            checkbox.blockSignals(False)

    def set_word_refresh_available(self, available: bool, message: str | None = None) -> None:
        self.refresh_fields.setEnabled(available)
        if not available:
            self.refresh_fields.setChecked(False)
            self.refresh_fields.setToolTip(message or "未检测到 Microsoft Word，已禁用目录/域刷新")
            self.refresh_fields.setText("尝试刷新目录/域（未检测到 Microsoft Word，已禁用）")
            return
        self.refresh_fields.setToolTip(message or "可在生成格式化论文后尝试刷新目录、页码和域")
        self.refresh_fields.setText("尝试刷新目录/域（需要 Microsoft Word；不可用时自动跳过）")


    def set_visual_qa_available(self, available: bool, message: str | None = None) -> None:
        self.visual_qa.setEnabled(True)
        if available:
            self.visual_qa.setToolTip(message or "视觉模型配置可用；将对生成的 PDF 执行视觉审核")
            self.visual_qa.setText("生成 PDF 后进行视觉审核")
            return
        self.visual_qa.setToolTip(message or "视觉模型未完整配置；仍可生成 PDF 并进入人工 PDF 评审")
        self.visual_qa.setText("生成 PDF 后进行视觉审核（模型不可用时人工评审）")

    def set_phase111_ai_available(self, available: bool, message: str | None = None) -> None:
        self.phase111_rebuild.setEnabled(True)
        if available:
            text = "Phase111 Gemini：已配置；将使用 Gemini 生成 Markdown 包、封面映射和视觉审核。"
            if message:
                text += f" {message}"
            self.phase111_status.setText(text)
            self.phase111_status.setStyleSheet("font-size: 13px; color: #166534; line-height: 1.5;")
            self.phase111_rebuild.setToolTip(message or "Gemini 已配置，Phase111 可运行真实 AI-first 流程")
            return
        text = (
            "Phase111 Gemini：未完整配置；将使用规则兜底生成结构化中间件，"
            "生成结果建议重点检查封面映射和视觉审核。"
        )
        if message:
            text += f" {message}"
        self.phase111_status.setText(text)
        self.phase111_status.setStyleSheet("font-size: 13px; color: #92400e; line-height: 1.5;")
        self.phase111_rebuild.setToolTip(message or "Gemini 未完整配置；Phase111 可规则兜底，但建议人工复核结果")
