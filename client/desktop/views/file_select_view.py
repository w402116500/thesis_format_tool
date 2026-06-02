from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFileDialog, QFormLayout, QLineEdit, QMessageBox, QWidget

from client.desktop.widgets.common import body_label, nav_row, primary_button, scrollable_vertical_page, secondary_button, title_label


@dataclass(frozen=True)
class SelectedFiles:
    template_path: Path
    thesis_path: Path
    output_dir: Path


class FileSelectView(QWidget):
    files_selected = Signal(object)
    back_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        page, layout = scrollable_vertical_page()
        self.setLayout(page.layout())
        layout = self.layout()
        layout.addWidget(title_label("选择文件"))
        layout.addWidget(body_label("请选择模板 DOCX、待修订论文 DOCX 和输出目录。"))

        form_host = QWidget()
        form = QFormLayout(form_host)
        self.template_edit = QLineEdit()
        self.thesis_edit = QLineEdit()
        self.output_edit = QLineEdit()
        form.addRow("模板 DOCX", self._with_browse(self.template_edit, self._browse_template))
        form.addRow("论文 DOCX", self._with_browse(self.thesis_edit, self._browse_thesis))
        form.addRow("输出目录", self._with_browse(self.output_edit, self._browse_output_dir))
        layout.addWidget(form_host)
        layout.addStretch(1)

        back = secondary_button("返回")
        back.clicked.connect(self.back_requested.emit)
        next_button = primary_button("下一步")
        next_button.clicked.connect(self._submit)
        layout.addWidget(nav_row(back, next_button))

    def _with_browse(self, edit: QLineEdit, handler) -> QWidget:
        from PySide6.QtWidgets import QHBoxLayout, QPushButton

        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(edit)
        button = QPushButton("浏览")
        button.clicked.connect(handler)
        row.addWidget(button)
        return host

    def _browse_template(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择模板 DOCX", "", "Word 文档 (*.docx)")
        if path:
            self.template_edit.setText(path)

    def _browse_thesis(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择论文 DOCX", "", "Word 文档 (*.docx)")
        if path:
            self.thesis_edit.setText(path)

    def _browse_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if path:
            self.output_edit.setText(path)

    def _submit(self) -> None:
        try:
            files = SelectedFiles(
                template_path=Path(self.template_edit.text().strip()),
                thesis_path=Path(self.thesis_edit.text().strip()),
                output_dir=Path(self.output_edit.text().strip()),
            )
            if not files.template_path.is_file() or files.template_path.suffix.lower() != ".docx":
                raise ValueError("请选择有效的模板 DOCX 文件")
            if not files.thesis_path.is_file() or files.thesis_path.suffix.lower() != ".docx":
                raise ValueError("请选择有效的论文 DOCX 文件")
            if not str(files.output_dir):
                raise ValueError("请选择输出目录")
        except Exception as exc:
            QMessageBox.warning(self, "文件选择不完整", str(exc))
            return
        self.files_selected.emit(files)
