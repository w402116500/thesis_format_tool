from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QTableWidget, QTableWidgetItem, QWidget

from client.desktop.widgets.common import body_label, nav_row, primary_button, scrollable_vertical_page, secondary_button, title_label
from tools.app.models import PositionChangeSummary


class ResultView(QWidget):
    open_output_requested = Signal()
    open_formatted_requested = Signal()
    open_review_docx_requested = Signal()
    open_report_requested = Signal()
    open_comparison_requested = Signal()
    rollback_requested = Signal()
    preview_requested = Signal()
    export_position_summary_requested = Signal()
    restart_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        page, layout = scrollable_vertical_page()
        self.setLayout(page.layout())
        layout = self.layout()
        layout.addWidget(title_label("结果"))
        self.summary = QLabel("尚未生成结果。")
        self.summary.setWordWrap(True)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(220)
        self.details.setPlaceholderText("任务细节会在处理完成后显示。")
        self.position_changes = QTableWidget(0, 6)
        self.position_changes.setHorizontalHeaderLabels(["位置", "对象", "动作", "修改前", "修改后", "状态"])
        self.position_changes.setMinimumHeight(180)
        self.position_changes.setAlternatingRowColors(True)
        self.position_changes.setWordWrap(True)
        self.position_changes.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.position_changes.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(body_label("处理完成后可打开输出目录查看格式化 DOCX、JSON/HTML 报告。"))
        layout.addWidget(self.summary)
        layout.addWidget(self.details)
        layout.addWidget(body_label("结构化位置修改摘要：按每个可修改位置展示，便于后续针对特定位置复核或调整。"))
        layout.addWidget(self.position_changes)
        layout.addStretch(1)
        restart = secondary_button("重新开始")
        restart.clicked.connect(self.restart_requested.emit)
        self.open_formatted = secondary_button("打开格式化论文")
        self.open_formatted.clicked.connect(self.open_formatted_requested.emit)
        self.open_review_docx = secondary_button("打开审阅版")
        self.open_review_docx.clicked.connect(self.open_review_docx_requested.emit)
        open_report = secondary_button("查看报告")
        open_report.clicked.connect(self.open_report_requested.emit)
        self.open_comparison = secondary_button("查看对比摘要")
        self.open_comparison.clicked.connect(self.open_comparison_requested.emit)
        self.rollback = secondary_button("生成回滚副本")
        self.rollback.clicked.connect(self.rollback_requested.emit)
        self.preview_pdf = secondary_button("页面预览/PDF")
        self.preview_pdf.clicked.connect(self.preview_requested.emit)
        self.export_position_summary = secondary_button("导出位置摘要")
        self.export_position_summary.clicked.connect(self.export_position_summary_requested.emit)
        open_output = primary_button("打开输出目录")
        open_output.clicked.connect(self.open_output_requested.emit)
        layout.addWidget(
            nav_row(
                restart,
                self.open_formatted,
                self.open_review_docx,
                open_report,
                self.open_comparison,
                self.rollback,
                self.preview_pdf,
                self.export_position_summary,
                open_output,
            )
        )
        self._set_output_buttons(False, False, False, False)
        self.set_preview_available(False, "未检测到 Word 或 LibreOffice；页面预览/PDF 转换已禁用")
        self.export_position_summary.setEnabled(False)
        self.export_position_summary.setToolTip("当前任务暂无可导出的位置摘要")

    def set_result(self, *, task_id: str, output_dir: Path, message: str, summary: dict | None = None) -> None:
        summary = summary or {}
        lines = [
            f"任务：{task_id}",
            f"输出目录：{output_dir}",
            f"状态：{message}",
        ]
        if summary:
            if summary.get("mode") == "check_only":
                mode_label = "仅检查格式"
            elif summary.get("mode") == "phase111_ai_first" or summary.get("phase111"):
                mode_label = "Phase111 AI-first Markdown 重建"
            elif summary.get("mode") == "phase110_template_skeleton" or summary.get("phase110"):
                mode_label = "Phase110 模板骨架重建"
            elif summary.get("mode") == "template_first_rebuild" or summary.get("template_first_rebuild"):
                mode_label = "模板优先重建"
            else:
                mode_label = "检查并自动修订"
            lines.extend(
                [
                    "",
                    f"处理模式：{mode_label}",
                    f"已应用补丁：{summary.get('applied_count', summary.get('applied', 0))}",
                    f"审阅批注：{summary.get('review_comment_count', 0)}",
                    f"警告数量：{summary.get('warning_count', 0)}",
                    f"阻断数量：{summary.get('blocking_count', 0)}",
                    f"交付状态：{summary.get('delivery_message', '可交付：未发现阻断问题' if summary.get('deliverable', True) else '不可交付：存在阻断问题')}",
                    f"视觉审核：{summary.get('visual_review_status', '未执行')}，问题 {summary.get('visual_review_item_count', 0)} 项",
                ]
            )
            if summary.get("mode") == "phase110_template_skeleton" or summary.get("phase110"):
                phase110 = summary.get("phase110") if isinstance(summary.get("phase110"), dict) else {}
                acceptance_status = summary.get("acceptance_status") or phase110.get("acceptance_status")
                if acceptance_status:
                    gate_counts = summary.get("acceptance_gate_status_counts")
                    if not isinstance(gate_counts, dict):
                        gate_counts = {}
                    lines.append(
                        "Phase110验收："
                        f"{acceptance_status}，"
                        f"章节判断 {'完整' if summary.get('section_judgment_complete') else '未完整'}，"
                        f"已判断 {summary.get('judged_section_node_count', 0)} / {summary.get('section_node_count', 0)} 项，"
                        f"缺失 {summary.get('missing_section_judgment_count', 0)} 项，"
                        f"Gate PASS {gate_counts.get('PASS', 0)} 项"
                    )
                lines.append(
                    f"Phase110：{phase110.get('parity_status', summary.get('status', 'UNKNOWN'))}，章节节点 {summary.get('section_node_count', 0)} 项，空节点 {summary.get('empty_section_node_count', 0)} 项"
                )
                scope_counts = summary.get("section_content_scope_counts")
                if isinstance(scope_counts, dict) and scope_counts:
                    lines.append(
                        "小节内容判断："
                        f"直接内容 {scope_counts.get('direct', 0)} 项，"
                        f"仅子级内容 {scope_counts.get('descendant_only', 0)} 项，"
                        f"对象内容 {scope_counts.get('object_only', 0)} 项，"
                        f"异常/空节点 {summary.get('section_content_warning_count', summary.get('empty_section_node_count', 0))} 项"
                    )
                if summary.get("risky_object_count"):
                    lines.append(
                        f"P2高风险对象：{summary.get('risky_object_count', 0)} 项，策略 {summary.get('risky_object_policy_status', 'UNKNOWN')}，"
                        f"{summary.get('risky_object_policy_action', 'conservative')}"
                    )
                anchor_policy = summary.get("reference_anchor_policy")
                if isinstance(anchor_policy, dict) and anchor_policy:
                    lines.append(
                        "引用锚点保留："
                        f"段落 {anchor_policy.get('paragraphs_preserved', 0)} 项，"
                        f"外链 {anchor_policy.get('external_hyperlinks', 0)} 项，"
                        f"内部链接 {anchor_policy.get('internal_hyperlinks', 0)} 项，"
                        f"书签 {anchor_policy.get('bookmark_starts', 0)} 项，"
                        f"交叉引用字段 {anchor_policy.get('field_references', 0)} 项"
                    )
                numbering_policy = summary.get("list_numbering_policy")
                if isinstance(numbering_policy, dict) and numbering_policy:
                    lines.append(
                        "列表编号保留："
                        f"段落 {numbering_policy.get('paragraphs_preserved', 0)} 项，"
                        f"num 定义 {numbering_policy.get('num_definitions_merged', 0)} 项，"
                        f"abstractNum 定义 {numbering_policy.get('abstract_num_definitions_merged', 0)} 项"
                    )
                package_parts = int(summary.get("source_package_parts_copied") or 0)
                sidecar_rels = int(summary.get("source_sidecar_relationships_copied") or 0)
                part_remaps = int(summary.get("source_package_part_remap_count") or 0)
                nested_rel_remaps = int(summary.get("source_package_part_relationship_remap_count") or 0)
                if package_parts or sidecar_rels or part_remaps or nested_rel_remaps:
                    lines.append(
                        "对象包链路保留："
                        f"package parts {package_parts} 项，"
                        f"sidecar rels {sidecar_rels} 项，"
                        f"part remap {part_remaps} 项，"
                        f"nested rel remap {nested_rel_remaps} 项"
                    )
                caption_field_policy = summary.get("caption_field_policy")
                caption_refs = summary.get("caption_reference_policy")
                if (
                    summary.get("figure_caption_label_count")
                    or summary.get("table_caption_label_count")
                    or summary.get("body_figure_reference_count")
                    or summary.get("body_table_reference_count")
                    or summary.get("caption_sequence_field_count")
                    or (isinstance(caption_refs, dict) and caption_refs)
                    or (isinstance(caption_field_policy, dict) and caption_field_policy)
                ):
                    lines.append(
                        "图表题引用："
                        f"图题 {summary.get('figure_caption_label_count', 0)} 项，"
                        f"表题 {summary.get('table_caption_label_count', 0)} 项，"
                        f"正文图引用 {summary.get('body_figure_reference_count', 0)} 项，"
                        f"正文表引用 {summary.get('body_table_reference_count', 0)} 项，"
                        f"未匹配 {summary.get('unresolved_caption_reference_count', 0)} 项"
                    )
                    if isinstance(caption_field_policy, dict) and caption_field_policy:
                        lines.append(
                            "题注SEQ字段保留："
                            f"段落 {caption_field_policy.get('paragraphs_preserved', 0)} 项，"
                            f"字段 {caption_field_policy.get('sequence_fields', 0)} 项"
                        )
                lines.append(
                    f"Phase110 PDF Gate：{summary.get('pdf_gate_status', '未执行')}，PDF {'已导出' if summary.get('pdf_ok') else '未导出/未执行'}"
                )
            if summary.get("mode") == "phase111_ai_first" or summary.get("phase111"):
                phase111 = summary.get("phase111") if isinstance(summary.get("phase111"), dict) else {}
                lines.append(
                    "Phase111："
                    f"{summary.get('status', phase111.get('status', 'UNKNOWN'))}，"
                    f"package {summary.get('package_validation_status', phase111.get('package_validation_status', 'UNKNOWN'))}，"
                    f"render {summary.get('render_status', phase111.get('render_status', 'UNKNOWN'))}，"
                    f"structural {summary.get('structural_qa_status', phase111.get('structural_qa_status', 'UNKNOWN'))}，"
                    f"visual {summary.get('visual_qa_status', phase111.get('visual_qa_status', 'UNKNOWN'))}"
                )
                lines.append(
                    "Phase111 对象："
                    f"章节 {summary.get('chapter_count', phase111.get('chapter_count', 0))} 项，"
                    f"表格 {summary.get('table_count', phase111.get('table_count', 0))} 项，"
                    f"图片 {summary.get('image_count', phase111.get('image_count', 0))} 项，"
                    f"公式 {summary.get('equation_count', phase111.get('equation_count', 0))} 项"
                )
                lines.append(
                    "Phase111 AI/Gate："
                    f"模型模式 {summary.get('ai_mode', phase111.get('ai_mode', 'UNKNOWN'))}，"
                    f"封面映射 {summary.get('cover_mapping_source', phase111.get('cover_mapping_source', 'UNKNOWN'))}，"
                    f"前置页 {summary.get('front_template_mode', phase111.get('front_template_mode', 'UNKNOWN'))}，"
                    f"Gemini视觉 {summary.get('gemini_visual_qa_status', phase111.get('gemini_visual_qa_status', '未执行'))}"
                )
                lines.append(
                    "Phase111 交付 Gate："
                    f"official {summary.get('official_gate_status', phase111.get('official_gate_status', 'UNKNOWN'))}，"
                    f"content-lock {summary.get('content_lock_status', phase111.get('content_lock_status', 'UNKNOWN'))}，"
                    f"structure-index {summary.get('structure_index_status', phase111.get('structure_index_status', 'UNKNOWN'))}，"
                    f"front-evidence {summary.get('front_section_evidence_status', phase111.get('front_section_evidence_status', 'UNKNOWN'))}"
                )
                provider = summary.get("pdf_export_provider", phase111.get("pdf_export_provider", "未记录"))
                attempts = summary.get("pdf_export_attempts", phase111.get("pdf_export_attempts", []))
                if isinstance(attempts, list):
                    attempts_text = " > ".join(str(item) for item in attempts if item) or "未记录"
                else:
                    attempts_text = str(attempts)
                lines.append(
                    "Phase111 PDF："
                    f"provider {provider or '未记录'}，"
                    f"attempts {attempts_text}，"
                    f"物化目录页码 {summary.get('toc_page_materialization_status', phase111.get('toc_page_materialization_status', 'UNKNOWN'))}"
                )
                lines.append(
                    "Phase111 前置/目录："
                    f"slot {summary.get('front_slot_count', phase111.get('front_slot_count', 0))} 个，"
                    f"封面 {'已识别' if summary.get('front_slot_cover_detected', phase111.get('front_slot_cover_detected', False)) else '未识别'}，"
                    f"目录 {'已识别' if summary.get('front_slot_toc_detected', phase111.get('front_slot_toc_detected', False)) else '未识别'}，"
                    f"TOC fallback {summary.get('toc_static_entry_count', phase111.get('toc_static_entry_count', 0))} 项，"
                    f"PAGEREF {summary.get('toc_static_pageref_count', phase111.get('toc_static_pageref_count', 0))} 项，"
                    f"bookmark {summary.get('toc_bookmark_target_count', phase111.get('toc_bookmark_target_count', 0))} 项"
                )
                lines.append(
                    "Phase111 前置边界："
                    f"{'通过' if summary.get('front_slot_boundary_pass', phase111.get('front_slot_boundary_pass', False)) else '需检查'}，"
                    f"已渲染 {summary.get('front_slot_roles_rendered', phase111.get('front_slot_roles_rendered', []))}，"
                    f"缺失 {summary.get('front_slot_missing_roles', phase111.get('front_slot_missing_roles', []))}"
                )
                if summary.get("front_matter_boundary_policy", phase111.get("front_matter_boundary_policy")) or summary.get("body_start_break_policy", phase111.get("body_start_break_policy")):
                    lines.append(
                        "Phase111 分页策略："
                        f"前置 {summary.get('front_matter_boundary_policy', phase111.get('front_matter_boundary_policy', 'UNKNOWN'))}，"
                        f"正文起点 {summary.get('body_start_break_policy', phase111.get('body_start_break_policy', 'UNKNOWN'))}，"
                        f"章节间 {summary.get('between_chapters_boundary_policy', phase111.get('between_chapters_boundary_policy', 'UNKNOWN'))}"
                    )
                toc_indent_fallback_count = _first_present_int(
                    summary,
                    phase111,
                    "toc_style_visual_indent_fallback_count",
                    "toc_visual_indent_fallback_count",
                )
                lines.append(
                    "Phase111 修复/样式证据："
                    f"轮次 {summary.get('render_round_count', phase111.get('render_round_count', 0))}，"
                    f"修复执行 {summary.get('repair_execution_count', phase111.get('repair_execution_count', 0))} 次，"
                    f"应用 {summary.get('repair_applied_count', phase111.get('repair_applied_count', 0))} 项，"
                    f"TOC样式缩进fallback {toc_indent_fallback_count} 项"
                )
            if summary.get("mode") == "template_first_rebuild" or summary.get("template_first_rebuild"):
                template_first = summary.get("template_first_rebuild") if isinstance(summary.get("template_first_rebuild"), dict) else {}
                pdf_gate = summary.get("pdf_gate") if isinstance(summary.get("pdf_gate"), dict) else {}
                pdf_summary = pdf_gate.get("summary") if isinstance(pdf_gate.get("summary"), dict) else {}
                provider = pdf_summary.get("pdf_export_provider")
                provider_label = {"word_com": "Word COM", "libreoffice": "LibreOffice", "none": "未可用"}.get(provider, provider or "未记录")
                lines.append(
                    f"模板重建：{summary.get('rebuild_status', template_first.get('status', 'UNKNOWN'))}，迁移动作 {summary.get('migration_action_count', template_first.get('migration_action_count', 0))} 项"
                )
                lines.append(
                    f"PDF Gate：{pdf_gate.get('status', '未执行')}，导出工具 {provider_label}，PDF {'已导出' if summary.get('pdf_export_ok') else '未导出/需人工确认'}"
                )
            template_checks = summary.get("template_rule_checks")
            if isinstance(template_checks, dict):
                lines.append(
                    f"模板规则：匹配 {template_checks.get('matched', 0)} 项，不匹配 {template_checks.get('mismatched', 0)} 项"
                )
            page_checks = summary.get("page_rule_checks")
            if isinstance(page_checks, dict):
                lines.append(
                    f"页面规则：匹配 {page_checks.get('matched', 0)} 项，不匹配 {page_checks.get('mismatched', 0)} 项"
                )
            style_definition_checks = summary.get("style_definition_checks")
            if isinstance(style_definition_checks, dict):
                lines.append(
                    f"样式定义：匹配 {style_definition_checks.get('matched', 0)} 项，不匹配 {style_definition_checks.get('mismatched', 0)} 项"
                )
            style_checks = summary.get("style_checks")
            if isinstance(style_checks, dict):
                lines.append(
                    f"应用校验：匹配 {style_checks.get('matched', 0)} 项，不匹配 {style_checks.get('mismatched', 0)} 项"
                )
            word_refresh = summary.get("word_field_refresh")
            if isinstance(word_refresh, dict):
                if word_refresh.get("ok"):
                    refresh_state = "已完成"
                elif word_refresh.get("skipped"):
                    refresh_state = "已跳过"
                else:
                    refresh_state = "未完成"
                lines.append(f"目录/域刷新：{refresh_state}（{word_refresh.get('message', '无详情')}）")
        self.summary.setText("\n".join(lines))

    def set_snapshot(self, snapshot: dict | None) -> None:
        if not snapshot:
            self.details.setPlainText("暂无可展示的任务细节。")
            self._set_output_buttons(False, False, False, False)
            return
        task = snapshot.get("task") if isinstance(snapshot.get("task"), dict) else {}
        review = snapshot.get("review_summary") if isinstance(snapshot.get("review_summary"), dict) else {}
        patches = snapshot.get("patch_summary") if isinstance(snapshot.get("patch_summary"), dict) else {}
        positions = snapshot.get("position_summary") if isinstance(snapshot.get("position_summary"), dict) else {}
        documents = snapshot.get("documents") if isinstance(snapshot.get("documents"), list) else []
        reports = snapshot.get("reports") if isinstance(snapshot.get("reports"), list) else []
        agent_runs = snapshot.get("agent_runs") if isinstance(snapshot.get("agent_runs"), list) else []
        output_paths = snapshot.get("outputs") if isinstance(snapshot.get("outputs"), dict) else {}
        visual_runs = snapshot.get("visual_review_runs") if isinstance(snapshot.get("visual_review_runs"), list) else []
        rebuild_runs = snapshot.get("rebuild_runs") if isinstance(snapshot.get("rebuild_runs"), list) else []
        has_formatted = bool(output_paths.get("formatted_docx"))
        has_review_docx = bool(output_paths.get("review_docx"))
        has_comparison = bool(output_paths.get("comparison_md"))
        can_rollback = has_formatted and patches.get("applied", 0) > 0
        self._set_output_buttons(has_formatted, has_review_docx, has_comparison, can_rollback)
        lines = [
            "结构化任务快照",
            f"- 状态：{task.get('status', '未知')} / {task.get('stage', '未知')} / {task.get('progress', 0)}%",
            f"- 位置索引：{positions.get('total', 0)} 项（low={positions.get('low', 0)}, medium={positions.get('medium', 0)}, high={positions.get('high', 0)}）",
            f"- 人工评审：总计 {review.get('total', 0)} 项，接受 {review.get('accept', 0)}，修改 {review.get('change', 0)}，跳过 {review.get('skip', 0)}，待处理 {review.get('pending', 0)}",
            f"- Patch：总计 {patches.get('total', 0)} 项，applied={patches.get('applied', 0)}，pending={patches.get('pending', 0)}，planned={patches.get('planned', 0)}，failed={patches.get('failed', 0)}",
            f"- 模板重建记录：{len(rebuild_runs)} 条",
            f"- 视觉审核记录：{len(visual_runs)} 条",
            f"- Agent 记录：{len(agent_runs)} 条；文档记录：{len(documents)} 条；报告记录：{len(reports)} 条",
        ]
        if reports:
            summary = reports[0].get("summary_json") if isinstance(reports[0], dict) else None
            if isinstance(summary, dict):
                lines.append(
                    f"- 最新报告：{summary.get('status', 'UNKNOWN')}，警告 {summary.get('warning_count', 0)}，阻断 {summary.get('blocking_count', 0)}"
                )
                if "deliverable" in summary or "delivery_message" in summary:
                    lines.append(
                        f"- 交付状态：{summary.get('delivery_message', '可交付' if summary.get('deliverable', True) else '不可交付')}"
                    )
                template_checks = summary.get("template_rule_checks")
                page_checks = summary.get("page_rule_checks")
                style_definition_checks = summary.get("style_definition_checks")
                if isinstance(template_checks, dict):
                    lines.append(
                        f"- 模板规则检查：匹配 {template_checks.get('matched', 0)}，不匹配 {template_checks.get('mismatched', 0)}"
                    )
                if isinstance(page_checks, dict):
                    lines.append(
                        f"- 页面规则检查：匹配 {page_checks.get('matched', 0)}，不匹配 {page_checks.get('mismatched', 0)}"
                    )
                if isinstance(style_definition_checks, dict):
                    lines.append(
                        f"- 样式定义检查：匹配 {style_definition_checks.get('matched', 0)}，不匹配 {style_definition_checks.get('mismatched', 0)}"
                    )
        if output_paths:
            lines.append("- 原文件未被覆盖；所有结果均写入输出目录。")
            if output_paths.get("formatted_docx"):
                lines.append(f"- 格式化论文：{output_paths.get('formatted_docx')}")
            if output_paths.get("review_docx"):
                lines.append(f"- 审阅版 DOCX：{output_paths.get('review_docx')}")
            if output_paths.get("report_html"):
                lines.append(f"- HTML 报告：{output_paths.get('report_html')}")
            if output_paths.get("phase110_acceptance_report"):
                lines.append(f"- Phase110 验收报告：{output_paths.get('phase110_acceptance_report')}")
            if output_paths.get("phase111_pipeline_summary"):
                lines.append(f"- Phase111 流水线报告：{output_paths.get('phase111_pipeline_summary')}")
            if output_paths.get("phase111_latest_output"):
                lines.append(f"- Phase111 最新输出索引：{output_paths.get('phase111_latest_output')}")
            if output_paths.get("delivery_manifest"):
                lines.append(f"- 交付清单：{output_paths.get('delivery_manifest')}")
            if output_paths.get("latest_output_manifest"):
                lines.append(f"- 最新输出索引：{output_paths.get('latest_output_manifest')}")
            if output_paths.get("comparison_md"):
                lines.append(f"- 对比摘要：{output_paths.get('comparison_md')}")
            if output_paths.get("preview_pdf"):
                lines.append(f"- 页面预览/PDF：{output_paths.get('preview_pdf')}")
            if output_paths.get("pdf_gate_result"):
                lines.append(f"- PDF Gate：{output_paths.get('pdf_gate_result')}")
            if output_paths.get("pdf_visual_review"):
                lines.append(f"- PDF 视觉审核：{output_paths.get('pdf_visual_review')}")
        self.details.setPlainText("\n".join(lines))

    def _set_output_buttons(self, has_formatted: bool, has_review_docx: bool, has_comparison: bool, can_rollback: bool) -> None:
        self.open_formatted.setEnabled(has_formatted)
        self.open_formatted.setToolTip("" if has_formatted else "仅检查模式或当前任务尚未生成格式化论文")
        self.open_review_docx.setEnabled(has_review_docx)
        self.open_review_docx.setToolTip("" if has_review_docx else "当前任务未生成带批注审阅版 DOCX")
        self.open_comparison.setEnabled(has_comparison)
        self.open_comparison.setToolTip("" if has_comparison else "当前任务尚未生成对比摘要")
        self.rollback.setEnabled(can_rollback)
        self.rollback.setToolTip("" if can_rollback else "当前任务没有可回滚的已应用格式修改")

    def set_preview_available(self, available: bool, message: str | None = None) -> None:
        self.preview_pdf.setEnabled(available)
        if available:
            self.preview_pdf.setText("页面预览/PDF")
            self.preview_pdf.setToolTip(message or "可使用 Word COM 或 LibreOffice 转换后预览")
        else:
            self.preview_pdf.setText("页面预览/PDF（已禁用）")
            self.preview_pdf.setToolTip(message or "未检测到 Word 或 LibreOffice；页面预览/PDF 转换已禁用")

    def set_position_changes(self, changes: list[PositionChangeSummary]) -> None:
        rows = changes[:200]
        self.position_changes.setRowCount(len(rows))
        self.export_position_summary.setEnabled(bool(rows))
        if not rows:
            self.position_changes.setToolTip("暂无结构化位置修改记录")
            self.export_position_summary.setToolTip("当前任务暂无可导出的位置摘要")
            return
        self.position_changes.setToolTip("双击或复制单元格内容可记录需复核的位置标签；不显示 OOXML、Prompt 或 API Key。")
        self.export_position_summary.setToolTip("导出一份可读 Markdown，供特定位置复核或问题记录使用")
        for row_index, change in enumerate(rows):
            values = [
                change.location,
                _object_label(change.object_type, change.detected_role),
                _operation_label(change.operation, change.field, change.reason),
                _format_delta(change.before),
                _format_delta(change.after),
                _status_label(change.apply_status, change.review_decision, change.risk_level),
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(_tooltip_for_change(change, value))
                self.position_changes.setItem(row_index, column, item)
        self.position_changes.resizeColumnsToContents()
        self.position_changes.resizeRowsToContents()


def _object_label(object_type: str, detected_role: str | None) -> str:
    if detected_role:
        return f"{object_type}/{detected_role}"
    return object_type


def _operation_label(operation: str | None, field: str | None, reason: str | None) -> str:
    if not operation:
        return reason or "仅建立位置索引"
    labels = {
        "apply_style": "套用样式",
        "confirm_role": "确认角色",
        "confirm_object": "确认对象",
        "choose_style": "选择样式",
    }
    base = labels.get(operation, operation)
    return f"{base}（{field}）" if field else base


def _format_delta(value: dict[str, object]) -> str:
    if not value:
        return "—"
    preferred = []
    for key in ["style_id", "detected_role", "object_type", "target_style_id"]:
        if key in value:
            preferred.append(f"{key}={value[key]}")
    if preferred:
        return "；".join(preferred)
    return "；".join(f"{key}={value[key]}" for key in sorted(value)[:3])


def _status_label(apply_status: str | None, review_decision: str | None, risk_level: str | None) -> str:
    parts = []
    if apply_status:
        parts.append(f"执行：{apply_status}")
    if review_decision:
        parts.append(f"评审：{review_decision}")
    if risk_level:
        parts.append(f"风险：{risk_level}")
    return "；".join(parts) if parts else "未产生修改"


def _first_present_int(primary: dict, secondary: dict, *keys: str) -> int:
    for key in keys:
        for payload in (primary, secondary):
            value = payload.get(key) if isinstance(payload, dict) else None
            if value is not None:
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return 0
    return 0


def _tooltip_for_change(change: PositionChangeSummary, value: str) -> str:
    details = [
        value,
        f"position_id: {change.position_id}",
    ]
    if change.text_preview:
        details.append(f"预览：{change.text_preview}")
    if change.reason:
        details.append(f"说明：{change.reason}")
    return "\n".join(details)
