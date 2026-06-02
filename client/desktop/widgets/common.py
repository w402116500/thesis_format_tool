"""Shared GUI helpers for the desktop client."""

from __future__ import annotations

try:  # pragma: no cover - import availability depends on runtime env
    from PySide6.QtCore import Signal
    from PySide6.QtWidgets import (
        QFrame,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QScrollArea,
        QVBoxLayout,
        QWidget,
    )
except ModuleNotFoundError as exc:  # pragma: no cover
    raise RuntimeError(
        "PySide6 is required to run the desktop client. Install requirements.txt first."
    ) from exc


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            """
            QFrame#Card {
                border: 1px solid #d8dee9;
                border-radius: 12px;
                background: #ffffff;
                padding: 16px;
            }
            """
        )


def title_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet("font-size: 24px; font-weight: 700; color: #1f2937;")
    label.setWordWrap(True)
    return label


def body_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet("font-size: 14px; color: #4b5563; line-height: 1.5;")
    label.setWordWrap(True)
    return label


def primary_button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setMinimumHeight(40)
    button.setStyleSheet(
        """
        QPushButton {
            background: #2563eb;
            color: white;
            border: none;
            border-radius: 8px;
            padding: 8px 16px;
            font-weight: 600;
        }
        QPushButton:hover { background: #1d4ed8; }
        QPushButton:disabled { background: #9ca3af; }
        """
    )
    return button


def secondary_button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setMinimumHeight(40)
    button.setStyleSheet(
        """
        QPushButton {
            background: #f3f4f6;
            color: #111827;
            border: 1px solid #d1d5db;
            border-radius: 8px;
            padding: 8px 16px;
        }
        QPushButton:hover { background: #e5e7eb; }
        """
    )
    return button


def vertical_page() -> tuple[QWidget, QVBoxLayout]:
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(32, 32, 32, 32)
    layout.setSpacing(16)
    return widget, layout


def scrollable_vertical_page() -> tuple[QWidget, QVBoxLayout]:
    outer = QWidget()
    outer_layout = QVBoxLayout(outer)
    outer_layout.setContentsMargins(0, 0, 0, 0)
    scroll = QScrollArea()
    scroll.setObjectName("PageScrollArea")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    content = QWidget()
    layout = QVBoxLayout(content)
    layout.setContentsMargins(32, 32, 32, 32)
    layout.setSpacing(16)
    scroll.setWidget(content)
    outer_layout.addWidget(scroll)
    return outer, layout


def nav_row(*buttons: QPushButton) -> QWidget:
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addStretch(1)
    for button in buttons:
        layout.addWidget(button)
    return row
