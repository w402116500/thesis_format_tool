from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QLabel,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from client.desktop.widgets.common import Card, body_label, nav_row, primary_button, secondary_button, title_label, vertical_page
from tools.app.models import ReviewCard
from tools.core.human_review import (
    DECISION_ACCEPT,
    DECISION_APPLY_SIMILAR,
    DECISION_CHANGE,
    DECISION_SKIP,
    ReviewDecision,
)


class ReviewView(QWidget):
    review_completed = Signal(object)
    back_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._choices: dict[str, QButtonGroup] = {}
        page, layout = vertical_page()
        self.setLayout(page.layout())
        layout = self.layout()
        layout.addWidget(title_label("人工评审"))
        self.summary = QLabel("当前没有需要人工确认的格式判断。")
        self.summary.setWordWrap(True)
        layout.addWidget(body_label("请确认低置信度或高风险格式判断。页面只展示位置、片段和建议，不暴露 OOXML、JSON 或模型细节。"))
        layout.addWidget(self.summary)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll_content = QWidget()
        self.cards_layout = QVBoxLayout(self.scroll_content)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(12)
        self.scroll.setWidget(self.scroll_content)
        layout.addWidget(self.scroll, 1)
        layout.addStretch(1)
        back = secondary_button("返回进度")
        back.clicked.connect(self.back_requested.emit)
        self.accept_all = secondary_button("全部接受建议")
        self.accept_all.clicked.connect(self._accept_all)
        done = primary_button("确认并继续")
        done.clicked.connect(self._submit)
        layout.addWidget(nav_row(back, self.accept_all, done))

    def set_summary(self, text: str) -> None:
        self.summary.setText(text)

    def set_cards(self, cards: list[ReviewCard]) -> None:
        self._clear_cards()
        self.summary.setText(f"发现 {len(cards)} 个需要确认的格式判断。")
        if not cards:
            self.cards_layout.addWidget(body_label("当前没有需要人工确认的项目。"))
            return
        for card in cards:
            self._add_card(card)

    def decisions(self) -> list[ReviewDecision]:
        result: list[ReviewDecision] = []
        for review_id, group in self._choices.items():
            button = group.checkedButton()
            decision = button.property("decision") if button is not None else DECISION_ACCEPT
            if decision == DECISION_CHANGE:
                # MVP GUI offers a simple, user-safe "改为正文" choice by
                # overriding the target style to Normal. Rich style pickers can
                # extend this payload later without changing TaskService.
                result.append(
                    ReviewDecision(
                        review_id=review_id,
                        decision=DECISION_CHANGE,
                        final_action={
                            "operation": "apply_style",
                            "field": "style",
                            "after": {"style_id": "Normal"},
                            "risk_level": "medium",
                            "reason": "用户在人工评审中选择改为正文",
                        },
                    )
                )
            else:
                apply_to_similar = decision == DECISION_APPLY_SIMILAR
                result.append(
                    ReviewDecision(
                        review_id=review_id,
                        decision=DECISION_ACCEPT if apply_to_similar else str(decision),
                        apply_to_similar=apply_to_similar,
                    )
                )
        return result

    def _add_card(self, card: ReviewCard) -> None:
        box = Card()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        layout.addWidget(body_label(f"第 {card.index} 项 / 共 {card.total} 项"))
        layout.addWidget(body_label(f"位置：{card.position}"))
        layout.addWidget(body_label(f"原文预览：{card.text_preview or '（无预览）'}"))
        layout.addWidget(body_label(f"建议处理：{card.suggested_action}"))
        layout.addWidget(body_label(f"原因：{card.reason}"))
        layout.addWidget(body_label(f"风险等级：{card.risk_level}"))
        group = QButtonGroup(box)
        group.setExclusive(True)
        choices = _choices_for_card(card)
        for index, (label, decision) in enumerate(choices):
            radio = QRadioButton(label)
            radio.setProperty("decision", decision)
            radio.setChecked(index == 0)
            group.addButton(radio)
            layout.addWidget(radio)
        self._choices[card.review_id] = group
        self.cards_layout.addWidget(box)

    def _clear_cards(self) -> None:
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._choices.clear()

    def _accept_all(self) -> None:
        for group in self._choices.values():
            for button in group.buttons():
                if button.property("decision") == DECISION_ACCEPT:
                    button.setChecked(True)
                    break

    def _submit(self) -> None:
        self.review_completed.emit(self.decisions())


def _choices_for_card(card: ReviewCard) -> list[tuple[str, str]]:
    labels = {
        DECISION_ACCEPT: "接受建议",
        DECISION_APPLY_SIMILAR: "应用到类似项",
        DECISION_CHANGE: "改为正文",
        DECISION_SKIP: "跳过此项",
    }
    allowed = card.choices or [DECISION_ACCEPT, DECISION_SKIP]
    return [(labels.get(choice, choice), choice) for choice in allowed if choice in labels]
