from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from client.desktop.widgets.common import body_label, nav_row, primary_button, secondary_button, title_label, vertical_page


class WelcomeView(QWidget):
    start_requested = Signal()
    settings_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        page, layout = vertical_page()
        self.setLayout(page.layout())
        layout = self.layout()
        layout.addWidget(title_label("论文格式检查与自动修订工具"))
        layout.addWidget(
            body_label(
                "上传学校或期刊模板，再上传你的论文。工具会自动检查格式并生成一份格式修订后的新文档，原文件不会被覆盖。"
            )
        )
        layout.addStretch(1)
        start_button = primary_button("开始")
        start_button.clicked.connect(self.start_requested.emit)
        settings_button = secondary_button("设置与历史")
        settings_button.clicked.connect(self.settings_requested.emit)
        layout.addWidget(nav_row(settings_button, start_button))
