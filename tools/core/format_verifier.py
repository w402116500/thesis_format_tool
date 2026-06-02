"""Format verification and report generation."""

from __future__ import annotations

import html
import json
import re
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from tools.core.format_applier import ApplyResult
from tools.core.ooxml_package import OoxmlPackage
from tools.core.patch_builder import PatchSet
from tools.core.position_indexer import DocumentPositionIndex
from tools.core.template_profile import TemplateProfile
from tools.core.template_profile import NS, W_NS, _attr, _read_xml
from tools.db.database import utc_now_iso

PAGE_TOLERANCE_DXA = 20
MARGIN_TOLERANCE_CM = 0.05
STYLE_POINT_TOLERANCE = 0.1
STYLE_DXA_TOLERANCE = 20
STYLE_DEFINITION_FIELDS = [
    "outline_level",
    "font_ascii",
    "font_east_asia",
    "font_size_pt",
    "bold",
    "italic",
    "alignment",
    "line_spacing",
    "spacing_before_pt",
    "spacing_after_pt",
    "first_line_indent_dxa",
    "left_indent_dxa",
    "right_indent_dxa",
]
TEXT_RULE_PATTERNS = {
    "heading_1": re.compile(r"^(第\s*[一二三四五六七八九十百千万0-9]+\s*[章节]|Chapter\s+\d+)", re.I),
    "heading_2": re.compile(r"^\d+\.\d+\s+\S+"),
    "heading_3": re.compile(r"^\d+\.\d+\.\d+\s+\S+"),
    "figure_caption": re.compile(r"^(图|Figure)\s*\d+([-.]\d+)*", re.I),
    "table_caption": re.compile(r"^(表|Table)\s*\d+([-.]\d+)*", re.I),
}


@dataclass(frozen=True)
class VerificationIssue:
    severity: str
    code: str
    message: str
    position_id: str | None = None
    action_id: str | None = None


@dataclass(frozen=True)
class VerificationReport:
    schema_version: int
    status: str
    generated_at: str
    input_docx: str
    formatted_docx: str
    issues: list[VerificationIssue] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["issues"] = [asdict(issue) for issue in self.issues]
        return data

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VerificationReport":
        if data.get("schema_version") != 1:
            raise ValueError("unsupported verification report schema_version")
        issues = [VerificationIssue(**dict(item)) for item in data.get("issues", [])]
        return cls(
            schema_version=int(data["schema_version"]),
            status=str(data["status"]),
            generated_at=str(data["generated_at"]),
            input_docx=str(data["input_docx"]),
            formatted_docx=str(data["formatted_docx"]),
            issues=issues,
            summary=dict(data.get("summary") or {}),
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "VerificationReport":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def write_html(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(_render_html(self), encoding="utf-8")
        return output

    def write_comparison_markdown(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(_render_comparison_markdown(self), encoding="utf-8")
        return output


class FormatVerifier:
    def verify(
        self,
        *,
        input_docx: str | Path,
        formatted_docx: str | Path,
        template_profile: TemplateProfile,
        patch_set: PatchSet,
        apply_result: ApplyResult,
        report_json: str | Path | None = None,
        report_html: str | Path | None = None,
        run_ooxml_validation: bool = True,
        position_index: DocumentPositionIndex | None = None,
    ) -> VerificationReport:
        input_path = Path(input_docx)
        formatted_path = Path(formatted_docx)
        issues: list[VerificationIssue] = []
        if not formatted_path.is_file():
            issues.append(VerificationIssue("BLOCKING", "OUTPUT_MISSING", "格式化 DOCX 不存在"))
        for patch_result in apply_result.patch_results:
            if patch_result.status == "failed":
                issues.append(
                    VerificationIssue(
                        "BLOCKING",
                        "PATCH_FAILED",
                        patch_result.message,
                        patch_result.position_id,
                        patch_result.action_id,
                    )
                )
            elif patch_result.status == "skipped":
                issues.append(
                    VerificationIssue(
                        "WARNING",
                        "PATCH_SKIPPED",
                        patch_result.message,
                        patch_result.position_id,
                        patch_result.action_id,
                    )
                )
        if patch_set.summary.get("blocking_count", 0):
            issues.append(VerificationIssue("BLOCKING", "PATCH_BUILD_BLOCKING", "存在未生成可执行补丁的阻断项"))
        if patch_set.summary.get("skipped_count", 0):
            issues.append(VerificationIssue("WARNING", "PATCH_BUILD_SKIPPED", "存在不需要执行或不支持的补丁项"))

        style_checks = {"checked": 0, "matched": 0, "mismatched": 0, "unverifiable": 0}
        template_rule_checks = {"checked": 0, "matched": 0, "mismatched": 0, "unmapped": 0}
        page_rule_checks = {"checked": 0, "matched": 0, "mismatched": 0, "unmapped": 0}
        style_definition_checks = {"checked": 0, "matched": 0, "mismatched": 0, "unmapped": 0}
        text_rule_checks = {"checked": 0, "matched": 0, "mismatched": 0, "unmapped": 0}
        if formatted_path.is_file():
            page_rule_checks = _verify_page_rules(formatted_path, template_profile, issues)
        if position_index is not None and formatted_path.is_file():
            applied_action_ids = {
                result.action_id for result in apply_result.patch_results if result.status == "applied"
            }
            style_checks = _verify_applied_styles(formatted_path, patch_set, position_index, issues, applied_action_ids)
            template_rule_checks = _verify_template_style_rules(
                formatted_path,
                template_profile,
                position_index,
                issues,
            )
            style_definition_checks = _verify_style_definitions(
                formatted_path,
                template_profile,
                issues,
                position_index=position_index,
            )
            text_rule_checks = _verify_text_rules(formatted_path, position_index, issues)
        elif formatted_path.is_file():
            style_definition_checks = _verify_style_definitions(
                formatted_path,
                template_profile,
                issues,
                position_index=None,
            )

        ooxml_validation = None
        if run_ooxml_validation and formatted_path.is_file():
            validation = OoxmlPackage().validate(formatted_path, original_docx=input_path)
            ooxml_validation = {
                "ok": validation.ok,
                "returncode": validation.returncode,
                "message": validation.message,
            }
            if not validation.ok:
                issues.append(VerificationIssue("BLOCKING", "OOXML_VALIDATION_FAILED", validation.message))

        status = _status_from_issues(issues)
        deliverable = status in {"PASS", "WARNING"}
        readable_report = _readable_report_sections(patch_set, apply_result)
        summary = {
            "status": status,
            "deliverable": deliverable,
            "delivery_status": "deliverable" if deliverable else "not_deliverable",
            "delivery_message": "可交付：未发现阻断问题" if deliverable else "不可交付：存在阻断问题，请查看报告并重新修复",
            "applied_count": apply_result.summary.get("applied", 0),
            "failed_count": apply_result.summary.get("failed", 0),
            "skipped_count": apply_result.summary.get("skipped", 0) + patch_set.summary.get("skipped_count", 0),
            "blocking_count": sum(1 for issue in issues if issue.severity == "BLOCKING"),
            "warning_count": sum(1 for issue in issues if issue.severity == "WARNING"),
            "template_hash": template_profile.template_hash,
            "ooxml_validation": ooxml_validation,
            "style_checks": style_checks,
            "template_rule_checks": template_rule_checks,
            "page_rule_checks": page_rule_checks,
            "style_definition_checks": style_definition_checks,
            "text_rule_checks": text_rule_checks,
            **readable_report,
        }
        if apply_result.summary.get("mode"):
            summary["mode"] = apply_result.summary.get("mode")
        if apply_result.summary.get("word_field_refresh"):
            summary["word_field_refresh"] = apply_result.summary.get("word_field_refresh")
        report = VerificationReport(
            schema_version=1,
            status=status,
            generated_at=utc_now_iso(),
            input_docx=str(input_path),
            formatted_docx=str(formatted_path),
            issues=issues,
            summary=summary,
        )
        if report_json:
            report.write_json(report_json)
        if report_html:
            report.write_html(report_html)
        return report


def _status_from_issues(issues: list[VerificationIssue]) -> str:
    if any(issue.severity == "BLOCKING" for issue in issues):
        return "BLOCKING"
    if any(issue.severity == "WARNING" for issue in issues):
        return "WARNING"
    return "PASS"


def _readable_report_sections(patch_set: PatchSet, apply_result: ApplyResult) -> dict[str, list[dict[str, Any]]]:
    patch_records = patch_set.records or patch_set.patches
    patch_by_action_id = {patch.action_id: patch for patch in patch_records}
    result_by_action_id = {result.action_id: result for result in apply_result.patch_results}
    applied_action_ids = {
        result.action_id for result in apply_result.patch_results if result.status == "applied"
    }
    applied_changes: list[dict[str, Any]] = []
    skipped_items: list[dict[str, Any]] = []
    review_records: list[dict[str, Any]] = []

    for patch in patch_records:
        result = result_by_action_id.get(patch.action_id)
        status = result.status if result else patch.apply_status
        message = result.message if result else patch.error_message
        item = {
            "action_id": patch.action_id,
            "position_id": patch.position_id,
            "location": patch.user_location_label or patch.position_id,
            "operation": _operation_label(patch.operation, patch.after),
            "before": patch.before,
            "after": patch.after,
            "status": status,
            "message": message or patch.reason,
        }
        if patch.review_status == "approved" and patch.risk_level in {"medium", "high"}:
            review_records.append(
                {
                    "action_id": patch.action_id,
                    "position_id": patch.position_id,
                    "location": patch.user_location_label or patch.position_id,
                    "operation": _operation_label(patch.operation, patch.after),
                    "risk_level": patch.risk_level,
                    "source": patch.source,
                    "reason": patch.reason,
                    "review_decision": _review_decision_label(patch.reason),
                }
            )
        if patch.action_id in applied_action_ids:
            applied_changes.append(item)
        elif status in {"skipped", "blocked"} or patch.apply_status in {"skipped", "blocked"}:
            skipped_items.append(
                {
                    "action_id": patch.action_id,
                    "position_id": patch.position_id,
                    "location": patch.user_location_label or patch.position_id,
                    "operation": _operation_label(patch.operation, patch.after),
                    "reason": message or patch.error_message or patch.reason,
                }
            )

    for result in apply_result.patch_results:
        if result.status != "skipped" or result.action_id in patch_by_action_id:
            continue
        skipped_items.append(
            {
                "action_id": result.action_id,
                "position_id": result.position_id,
                "location": result.position_id,
                "operation": "未执行补丁",
                "reason": result.message,
            }
        )
    for warning in patch_set.warnings:
        skipped_items.append(
            {
                "action_id": None,
                "position_id": None,
                "location": "全局",
                "operation": "未生成可执行补丁",
                "reason": warning,
            }
        )

    return {
        "change_summaries": applied_changes,
        "review_records": review_records,
        "skipped_items": skipped_items,
    }


def _operation_label(operation: str, after: dict[str, Any] | None = None) -> str:
    after = after or {}
    if operation == "apply_style":
        style_id = after.get("style_id")
        return f"套用样式 {style_id}" if style_id else "套用样式"
    if operation == "confirm_role":
        return "确认结构角色"
    if operation == "confirm_object":
        return "确认对象级位置（不自动改写）"
    if operation == "choose_style":
        return "选择合适样式"
    return operation


def _review_decision_label(reason: str | None) -> str:
    if reason and "应用到类似项" in reason:
        return "应用到类似项"
    return "人工确认"


def _render_html(report: VerificationReport) -> str:
    issue_anchor_map = _issue_anchor_map(report.issues)
    issue_rows = "".join(
        "<tr>"
        f"<td>{html.escape(issue.severity)}</td>"
        f"<td>{html.escape(issue.code)}</td>"
        f"<td>{_issue_position_cell(issue, issue_anchor_map.get(index))}</td>"
        f"<td>{html.escape(issue.message)}</td>"
        "</tr>"
        for index, issue in enumerate(report.issues, start=1)
    ) or '<tr><td colspan="4">未发现阻断问题。</td></tr>'
    change_rows = _rows_for_change_summary(report.summary.get("change_summaries"), issue_anchor_map)
    review_rows = _rows_for_review_summary(report.summary.get("review_records"), issue_anchor_map)
    skipped_rows = _rows_for_skipped_summary(report.summary.get("skipped_items"), issue_anchor_map)
    visual_rows = _rows_for_visual_review_summary(report.summary.get("visual_review_items"), issue_anchor_map)
    visual_summary = report.summary.get("visual_review") if isinstance(report.summary.get("visual_review"), dict) else {}
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>论文格式检查报告</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; margin: 32px; color: #1f2937; }}
    .status {{ display: inline-block; padding: 6px 12px; border-radius: 999px; background: #eef2ff; font-weight: 700; }}
    table {{ border-collapse: collapse; width: 100%; margin-top: 16px; }}
    th, td {{ border: 1px solid #d1d5db; padding: 8px; text-align: left; }}
    th {{ background: #f9fafb; }}
  </style>
</head>
<body>
  <h1>论文格式检查报告</h1>
  <p>状态：<span class="status">{html.escape(report.status)}</span></p>
  <p>生成时间：{html.escape(report.generated_at)}</p>
  <h2>摘要</h2>
  <ul>
    <li>已应用补丁：{report.summary.get('applied_count', 0)}</li>
    <li>模板规则检查：{report.summary.get('template_rule_checks', {}).get('matched', 0)} 项匹配，{report.summary.get('template_rule_checks', {}).get('mismatched', 0)} 项不匹配</li>
    <li>页面规则检查：{report.summary.get('page_rule_checks', {}).get('matched', 0)} 项匹配，{report.summary.get('page_rule_checks', {}).get('mismatched', 0)} 项不匹配</li>
    <li>样式定义检查：{report.summary.get('style_definition_checks', {}).get('matched', 0)} 项匹配，{report.summary.get('style_definition_checks', {}).get('mismatched', 0)} 项不匹配</li>
    <li>编号/图表题规则检查：{report.summary.get('text_rule_checks', {}).get('matched', 0)} 项匹配，{report.summary.get('text_rule_checks', {}).get('mismatched', 0)} 项不匹配</li>
    <li>警告数量：{report.summary.get('warning_count', 0)}</li>
    <li>阻断数量：{report.summary.get('blocking_count', 0)}</li>
    <li>交付状态：{html.escape(str(report.summary.get('delivery_message', '未知')))}</li>
    <li>视觉审核：{html.escape(str(visual_summary.get('status', '未执行')))}，问题 {html.escape(str(report.summary.get('visual_review_item_count', 0)))} 项</li>
  </ul>
  <h2>视觉审核摘要</h2>
  <table>
    <thead><tr><th>页码/位置</th><th>级别</th><th>类型</th><th>说明</th><th>建议</th></tr></thead>
    <tbody>{visual_rows}</tbody>
  </table>
  <h2>修改前后摘要</h2>
  <table>
    <thead><tr><th>位置</th><th>动作</th><th>修改前</th><th>修改后</th><th>状态</th><th>说明</th></tr></thead>
    <tbody>{change_rows}</tbody>
  </table>
  <h2>人工确认记录</h2>
  <table>
    <thead><tr><th>位置</th><th>动作</th><th>风险</th><th>来源</th><th>原因</th></tr></thead>
    <tbody>{review_rows}</tbody>
  </table>
  <h2>跳过项列表</h2>
  <table>
    <thead><tr><th>位置</th><th>动作</th><th>原因</th></tr></thead>
    <tbody>{skipped_rows}</tbody>
  </table>
  <h2>问题列表</h2>
  <table>
    <thead><tr><th>级别</th><th>代码</th><th>位置</th><th>说明</th></tr></thead>
    <tbody>{issue_rows}</tbody>
  </table>
  <p>位置链接用于在本报告内定位同一 `position_id` 的修改或跳过项；审阅版 DOCX 批注也使用同一位置编号。</p>
</body>
</html>
"""



def _rows_for_visual_review_summary(items: Any, issue_anchor_map: dict[int, str] | None = None) -> str:
    if not isinstance(items, list) or not items:
        return '<tr><td colspan="5">未执行视觉审核或未发现视觉问题。</td></tr>'
    rows: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        position_id = str(item.get("position_id") or "")
        location = _visual_location_label(item)
        anchor = f"pos-{_slug_id(position_id)}" if position_id else None
        issue_link = _first_issue_link(position_id, issue_anchor_map or {}) if position_id else None
        suffix = f' <a href="#{issue_link}" title="定位到此位置的问题">查看问题</a>' if issue_link else ""
        location_cell = f'<span id="{anchor}" data-position-id="{html.escape(position_id)}">{html.escape(location)}</span>{suffix}' if anchor else html.escape(location)
        rows.append(
            "<tr>"
            f"<td>{location_cell}</td>"
            f"<td>{html.escape(str(item.get('severity') or ''))}</td>"
            f"<td>{html.escape(str(item.get('issue_type') or ''))}</td>"
            f"<td>{html.escape(str(item.get('description') or ''))}</td>"
            f"<td>{html.escape(str(item.get('suggestion') or ''))}</td>"
            "</tr>"
        )
    return "".join(rows) or '<tr><td colspan="5">未执行视觉审核或未发现视觉问题。</td></tr>'


def _visual_location_label(item: dict[str, Any]) -> str:
    parts = []
    if item.get("page"):
        parts.append(f"第 {item.get('page')} 页")
    if item.get("region"):
        parts.append(str(item.get("region")))
    if item.get("position_id"):
        parts.append(str(item.get("position_id")))
    return " / ".join(parts) if parts else "PDF 视觉审核"


def _render_comparison_markdown(report: VerificationReport) -> str:
    lines = [
        "# 论文格式处理对比摘要",
        "",
        f"- 状态：{report.status}",
        f"- 生成时间：{report.generated_at}",
        f"- 已应用补丁：{report.summary.get('applied_count', 0)}",
        f"- 警告数量：{report.summary.get('warning_count', 0)}",
        f"- 阻断数量：{report.summary.get('blocking_count', 0)}",
        f"- 交付状态：{report.summary.get('delivery_message', '未知')}",
        f"- 视觉审核：{report.summary.get('visual_review_status', '未执行')}，问题 {report.summary.get('visual_review_item_count', 0)} 项",
        "",
        "> 本摘要仅包含格式处理的结构化摘要和位置预览，不包含 API Key、论文全文、完整 Prompt 或原始 OOXML。",
        "",
        "## 视觉审核摘要",
        "",
        _markdown_visual_review_items(report.summary.get("visual_review_items")),
        "",
        "## 修改前后摘要",
        "",
        _markdown_change_items(report.summary.get("change_summaries")),
        "",
        "## 人工确认记录",
        "",
        _markdown_review_items(report.summary.get("review_records")),
        "",
        "## 跳过项列表",
        "",
        _markdown_skipped_items(report.summary.get("skipped_items")),
        "",
        "## 问题列表",
        "",
        _markdown_issues(report.issues),
        "",
    ]
    return "\n".join(lines)



def _markdown_visual_review_items(items: Any) -> str:
    if not isinstance(items, list) or not items:
        return "未执行视觉审核或未发现视觉问题。"
    lines: list[str] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        lines.extend(
            [
                f"{index}. 位置：{_visual_location_label(item)}",
                f"   - 级别：{item.get('severity', '')}",
                f"   - 类型：{item.get('issue_type', '')}",
                f"   - 说明：{item.get('description', '')}",
                f"   - 建议：{item.get('suggestion', '') or '人工确认'}",
            ]
        )
    return "\n".join(lines) if lines else "未执行视觉审核或未发现视觉问题。"


def _markdown_change_items(items: Any) -> str:
    if not isinstance(items, list) or not items:
        return "暂无已应用修改。"
    lines: list[str] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        lines.extend(
            [
                f"### {index}. {_safe_markdown(item.get('location') or item.get('position_id') or '未知位置')}",
                "",
                f"- 动作：{_safe_markdown(item.get('operation') or '')}",
                f"- 修改前：`{_safe_markdown(_compact_json(item.get('before')))}`",
                f"- 修改后：`{_safe_markdown(_compact_json(item.get('after')))}`",
                f"- 状态：{_safe_markdown(item.get('status') or '')}",
                f"- 说明：{_safe_markdown(item.get('message') or '')}",
                "",
            ]
        )
    return "\n".join(lines).strip() or "暂无已应用修改。"


def _markdown_review_items(items: Any) -> str:
    if not isinstance(items, list) or not items:
        return "暂无人工确认记录。"
    lines: list[str] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        lines.extend(
            [
                f"{index}. **{_safe_markdown(item.get('location') or item.get('position_id') or '未知位置')}**："
                f"{_safe_markdown(item.get('operation') or '')}"
                f"；决策：{_safe_markdown(item.get('review_decision') or '人工确认')}"
                f"；风险：{_safe_markdown(item.get('risk_level') or '')}"
                f"；来源：{_safe_markdown(item.get('source') or '')}"
                f"；原因：{_safe_markdown(item.get('reason') or '')}",
            ]
        )
    return "\n".join(lines) or "暂无人工确认记录。"


def _markdown_skipped_items(items: Any) -> str:
    if not isinstance(items, list) or not items:
        return "暂无跳过项。"
    lines: list[str] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        lines.append(
            f"{index}. **{_safe_markdown(item.get('location') or item.get('position_id') or '全局')}**："
            f"{_safe_markdown(item.get('operation') or '')}"
            f"；原因：{_safe_markdown(item.get('reason') or item.get('message') or '')}"
        )
    return "\n".join(lines) or "暂无跳过项。"


def _markdown_issues(issues: list[VerificationIssue]) -> str:
    if not issues:
        return "未发现阻断问题。"
    lines = []
    for index, issue in enumerate(issues, start=1):
        lines.append(
            f"{index}. [{_safe_markdown(issue.severity)}] {_safe_markdown(issue.code)}"
            f" @ {_safe_markdown(issue.position_id or '全局')}：{_safe_markdown(issue.message)}"
        )
    return "\n".join(lines)


def _safe_markdown(value: Any) -> str:
    text = str(value)
    return text.replace("\r", " ").replace("\n", " ").strip()


def _issue_anchor_map(issues: list[VerificationIssue]) -> dict[int, str]:
    counts: dict[str, int] = {}
    anchors: dict[int, str] = {}
    for index, issue in enumerate(issues, start=1):
        if not issue.position_id:
            continue
        counts[issue.position_id] = counts.get(issue.position_id, 0) + 1
        anchors[index] = f"issue-{_slug_id(issue.position_id)}-{counts[issue.position_id]}"
    return anchors


def _issue_position_cell(issue: VerificationIssue, anchor: str | None) -> str:
    label = html.escape(issue.position_id or "全局")
    if not anchor or not issue.position_id:
        return label
    return f'<a id="{anchor}" href="#pos-{_slug_id(issue.position_id)}" title="定位到同一位置的修改/跳过项">{label}</a>'


def _position_cell(item: dict[str, Any], issue_anchor_map: dict[int, str] | None = None) -> str:
    label = html.escape(str(item.get("location") or item.get("position_id") or ""))
    position_id = item.get("position_id")
    if not position_id:
        return label
    position_id = str(position_id)
    anchor = f"pos-{_slug_id(position_id)}"
    issue_link = _first_issue_link(position_id, issue_anchor_map or {})
    suffix = f' <a href="#{issue_link}" title="定位到此位置的问题">查看问题</a>' if issue_link else ""
    return f'<span id="{anchor}" data-position-id="{html.escape(position_id)}">{label}</span>{suffix}'


def _first_issue_link(position_id: str, issue_anchor_map: dict[int, str]) -> str | None:
    slug = f"issue-{_slug_id(position_id)}-"
    for anchor in issue_anchor_map.values():
        if anchor.startswith(slug):
            return anchor
    return None


def _slug_id(value: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in value).strip("-") or "global"


def _rows_for_change_summary(items: Any, issue_anchor_map: dict[int, str] | None = None) -> str:
    if not isinstance(items, list) or not items:
        return '<tr><td colspan="6">暂无已应用修改。</td></tr>'
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rows.append(
            "<tr>"
            f"<td>{_position_cell(item, issue_anchor_map)}</td>"
            f"<td>{html.escape(str(item.get('operation') or ''))}</td>"
            f"<td>{html.escape(_compact_json(item.get('before')))}</td>"
            f"<td>{html.escape(_compact_json(item.get('after')))}</td>"
            f"<td>{html.escape(str(item.get('status') or ''))}</td>"
            f"<td>{html.escape(str(item.get('message') or ''))}</td>"
            "</tr>"
        )
    return "".join(rows) or '<tr><td colspan="6">暂无已应用修改。</td></tr>'


def _rows_for_review_summary(items: Any, issue_anchor_map: dict[int, str] | None = None) -> str:
    if not isinstance(items, list) or not items:
        return '<tr><td colspan="5">暂无人工确认记录。</td></tr>'
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rows.append(
            "<tr>"
            f"<td>{_position_cell(item, issue_anchor_map)}</td>"
            f"<td>{html.escape(str(item.get('operation') or ''))}</td>"
            f"<td>{html.escape(str(item.get('risk_level') or ''))}</td>"
            f"<td>{html.escape(str(item.get('source') or ''))}</td>"
            f"<td>{html.escape(str(item.get('review_decision') or '人工确认'))}；{html.escape(str(item.get('reason') or ''))}</td>"
            "</tr>"
        )
    return "".join(rows) or '<tr><td colspan="5">暂无人工确认记录。</td></tr>'


def _rows_for_skipped_summary(items: Any, issue_anchor_map: dict[int, str] | None = None) -> str:
    if not isinstance(items, list) or not items:
        return '<tr><td colspan="3">暂无跳过项。</td></tr>'
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rows.append(
            "<tr>"
            f"<td>{_position_cell(item, issue_anchor_map)}</td>"
            f"<td>{html.escape(str(item.get('operation') or ''))}</td>"
            f"<td>{html.escape(str(item.get('reason') or item.get('message') or ''))}</td>"
            "</tr>"
        )
    return "".join(rows) or '<tr><td colspan="3">暂无跳过项。</td></tr>'


def _compact_json(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _verify_applied_styles(
    formatted_docx: Path,
    patch_set: PatchSet,
    position_index: DocumentPositionIndex,
    issues: list[VerificationIssue],
    applied_action_ids: set[str],
) -> dict[str, int]:
    style_map = _paragraph_style_map(formatted_docx)
    position_map = {position.position_id: position for position in position_index.positions}
    summary = {"checked": 0, "matched": 0, "mismatched": 0, "unverifiable": 0}
    for patch in patch_set.patches:
        if patch.action_id not in applied_action_ids:
            continue
        if patch.operation != "apply_style" or patch.field != "style":
            continue
        target_style = patch.after.get("style_id")
        if not isinstance(target_style, str) or not target_style:
            summary["unverifiable"] += 1
            continue
        position = position_map.get(patch.position_id)
        if position is None or position.paragraph_index is None:
            summary["unverifiable"] += 1
            issues.append(
                VerificationIssue(
                    "BLOCKING",
                    "STYLE_TARGET_UNVERIFIABLE",
                    "无法根据 position_id 定位样式校验目标",
                    patch.position_id,
                    patch.action_id,
                )
            )
            continue
        summary["checked"] += 1
        actual_style = style_map.get(position.paragraph_index)
        if actual_style == target_style:
            summary["matched"] += 1
        else:
            summary["mismatched"] += 1
            issues.append(
                VerificationIssue(
                    "BLOCKING",
                    "STYLE_PARITY_MISMATCH",
                    f"样式应用结果不一致：期望 {target_style!r}，实际 {actual_style!r}",
                    patch.position_id,
                    patch.action_id,
                )
            )
    return summary


def _verify_page_rules(
    formatted_docx: Path,
    template_profile: TemplateProfile,
    issues: list[VerificationIssue],
) -> dict[str, int]:
    actual = _page_settings(formatted_docx)
    expected = {
        "width_dxa": template_profile.page.width_dxa,
        "height_dxa": template_profile.page.height_dxa,
        "orientation": template_profile.page.orientation,
        "margin_top_cm": template_profile.page.margin_top_cm,
        "margin_bottom_cm": template_profile.page.margin_bottom_cm,
        "margin_left_cm": template_profile.page.margin_left_cm,
        "margin_right_cm": template_profile.page.margin_right_cm,
        "header_cm": template_profile.page.header_cm,
        "footer_cm": template_profile.page.footer_cm,
    }
    summary = {"checked": 0, "matched": 0, "mismatched": 0, "unmapped": 0}
    for field, expected_value in expected.items():
        if expected_value is None:
            summary["unmapped"] += 1
            continue
        actual_value = actual.get(field)
        if actual_value is None:
            summary["unmapped"] += 1
            continue
        summary["checked"] += 1
        if _page_value_matches(field, expected_value, actual_value):
            summary["matched"] += 1
        else:
            summary["mismatched"] += 1
            issues.append(
                VerificationIssue(
                    "WARNING",
                    "PAGE_RULE_MISMATCH",
                    f"页面设置与模板不一致：{field} 期望 {expected_value!r}，实际 {actual_value!r}",
                    None,
                    None,
                )
            )
    return summary


def _page_value_matches(field: str, expected: Any, actual: Any) -> bool:
    if field.endswith("_dxa"):
        try:
            return abs(int(expected) - int(actual)) <= PAGE_TOLERANCE_DXA
        except (TypeError, ValueError):
            return False
    if field.endswith("_cm"):
        try:
            return abs(float(expected) - float(actual)) <= MARGIN_TOLERANCE_CM
        except (TypeError, ValueError):
            return False
    return expected == actual


def _verify_style_definitions(
    formatted_docx: Path,
    template_profile: TemplateProfile,
    issues: list[VerificationIssue],
    *,
    position_index: DocumentPositionIndex | None = None,
) -> dict[str, int]:
    actual_styles = _style_definitions(formatted_docx)
    expected_style_ids = _expected_style_ids_for_definition_check(template_profile, position_index)
    summary = {"checked": 0, "matched": 0, "mismatched": 0, "unmapped": 0}
    for style_id in expected_style_ids:
        expected_style = template_profile.styles.get(style_id)
        actual_style = actual_styles.get(style_id)
        if expected_style is None or actual_style is None:
            summary["unmapped"] += len(STYLE_DEFINITION_FIELDS)
            if expected_style is not None and actual_style is None:
                issues.append(
                    VerificationIssue(
                        "WARNING",
                        "STYLE_DEFINITION_MISSING",
                        f"目标文档缺少模板样式定义：{style_id}",
                        None,
                        None,
                    )
                )
            continue
        for field in STYLE_DEFINITION_FIELDS:
            expected_value = getattr(expected_style, field)
            if expected_value is None:
                summary["unmapped"] += 1
                continue
            actual_value = actual_style.get(field)
            if actual_value is None:
                summary["unmapped"] += 1
                continue
            summary["checked"] += 1
            if _style_value_matches(field, expected_value, actual_value):
                summary["matched"] += 1
            else:
                summary["mismatched"] += 1
                issues.append(
                    VerificationIssue(
                        "WARNING",
                        "STYLE_DEFINITION_MISMATCH",
                        f"样式定义与模板不一致：{style_id}.{field} 期望 {expected_value!r}，实际 {actual_value!r}",
                        None,
                        None,
                    )
                )
    return summary


def _expected_style_ids_for_definition_check(
    template_profile: TemplateProfile,
    position_index: DocumentPositionIndex | None,
) -> list[str]:
    if position_index is None:
        return sorted(
            style_id
            for style_id in set(template_profile.role_candidates.values())
            if isinstance(style_id, str) and style_id
        )
    style_ids: set[str] = set()
    for position in position_index.positions:
        if position.object_type in {"figure", "table", "equation", "header_footer"} or position.detected_role in {"figure", "table", "equation", "header_footer"}:
            continue
        style_id = _expected_style_for_role(position.detected_role, template_profile)
        if isinstance(style_id, str) and style_id:
            style_ids.add(style_id)
    return sorted(style_ids)


def _style_value_matches(field: str, expected: Any, actual: Any) -> bool:
    if field.endswith("_pt"):
        try:
            return abs(float(expected) - float(actual)) <= STYLE_POINT_TOLERANCE
        except (TypeError, ValueError):
            return False
    if field.endswith("_dxa"):
        try:
            return abs(int(expected) - int(actual)) <= STYLE_DXA_TOLERANCE
        except (TypeError, ValueError):
            return False
    return expected == actual


def _verify_template_style_rules(
    formatted_docx: Path,
    template_profile: TemplateProfile,
    position_index: DocumentPositionIndex,
    issues: list[VerificationIssue],
) -> dict[str, int]:
    style_map = _paragraph_style_map(formatted_docx)
    summary = {"checked": 0, "matched": 0, "mismatched": 0, "unmapped": 0}
    for position in position_index.positions:
        if position.object_type in {"figure", "table", "equation", "header_footer"} or position.detected_role in {"figure", "table", "equation", "header_footer"}:
            continue
        if position.paragraph_index is None:
            summary["unmapped"] += 1
            continue
        expected_style = _expected_style_for_role(position.detected_role, template_profile)
        if expected_style is None:
            summary["unmapped"] += 1
            continue
        summary["checked"] += 1
        actual_style = style_map.get(position.paragraph_index)
        if actual_style == expected_style:
            summary["matched"] += 1
        else:
            summary["mismatched"] += 1
            issues.append(
                VerificationIssue(
                    "WARNING",
                    "TEMPLATE_STYLE_MISMATCH",
                    f"当前位置未符合模板样式规则：角色 {position.detected_role} 期望 {expected_style!r}，实际 {actual_style!r}",
                    position.position_id,
                    None,
                )
            )
    return summary


def _verify_text_rules(
    formatted_docx: Path,
    position_index: DocumentPositionIndex,
    issues: list[VerificationIssue],
) -> dict[str, int]:
    paragraph_texts = _paragraph_text_map(formatted_docx)
    summary = {"checked": 0, "matched": 0, "mismatched": 0, "unmapped": 0}
    for position in position_index.positions:
        pattern = _expected_text_pattern_for_role(position.detected_role)
        if pattern is None:
            continue
        if position.paragraph_index is None:
            summary["unmapped"] += 1
            continue
        text = paragraph_texts.get(position.paragraph_index)
        if text is None:
            summary["unmapped"] += 1
            continue
        summary["checked"] += 1
        if pattern.search(text.strip()):
            summary["matched"] += 1
        else:
            summary["mismatched"] += 1
            issues.append(
                VerificationIssue(
                    "WARNING",
                    "TEXT_RULE_MISMATCH",
                    f"编号/图表题文本规则不一致：角色 {position.detected_role}，文本预览 {text[:60]!r}",
                    position.position_id,
                    None,
                )
            )
    return summary


def _expected_text_pattern_for_role(role: str) -> re.Pattern[str] | None:
    if role in TEXT_RULE_PATTERNS:
        return TEXT_RULE_PATTERNS[role]
    return None


def _expected_style_for_role(role: str, template_profile: TemplateProfile) -> str | None:
    candidates = template_profile.role_candidates
    if role.startswith("heading_"):
        return candidates.get(role)
    if role in {"abstract_heading", "toc_heading", "reference_heading"}:
        return candidates.get("heading_1") or candidates.get("reference")
    if role == "reference_item":
        return candidates.get("reference") or candidates.get("body")
    if role == "figure_caption":
        return candidates.get("figure_caption") or candidates.get("body")
    if role == "table_caption":
        return candidates.get("table_caption") or candidates.get("body")
    return candidates.get("body")


def _page_settings(docx_path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(docx_path) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    sect_pr = root.find(".//w:sectPr", NS)
    if sect_pr is None:
        return {}
    pg_sz = sect_pr.find("w:pgSz", NS)
    pg_mar = sect_pr.find("w:pgMar", NS)
    width = _int_attr(pg_sz, "w")
    height = _int_attr(pg_sz, "h")
    orientation = _attr(pg_sz, "orient")
    return {
        "width_dxa": width,
        "height_dxa": height,
        "orientation": orientation or "portrait" if width and height and height >= width else orientation,
        "margin_top_cm": _dxa_attr_to_cm(pg_mar, "top"),
        "margin_bottom_cm": _dxa_attr_to_cm(pg_mar, "bottom"),
        "margin_left_cm": _dxa_attr_to_cm(pg_mar, "left"),
        "margin_right_cm": _dxa_attr_to_cm(pg_mar, "right"),
        "header_cm": _dxa_attr_to_cm(pg_mar, "header"),
        "footer_cm": _dxa_attr_to_cm(pg_mar, "footer"),
    }


def _style_definitions(docx_path: Path) -> dict[str, dict[str, Any]]:
    with zipfile.ZipFile(docx_path) as zf:
        styles_xml = _read_xml(zf, "word/styles.xml", required=False)
    if styles_xml is None:
        return {}
    root = ET.fromstring(styles_xml)
    styles: dict[str, dict[str, Any]] = {}
    for style in root.findall("w:style", NS):
        style_id = _attr(style, "styleId")
        if not style_id:
            continue
        p_pr = style.find("w:pPr", NS)
        r_pr = style.find("w:rPr", NS)
        styles[style_id] = {
            "outline_level": _outline_level(p_pr),
            "font_ascii": _font_attr(r_pr, "ascii"),
            "font_east_asia": _font_attr(r_pr, "eastAsia"),
            "font_size_pt": _font_size_pt(r_pr),
            "bold": _flag(r_pr, "b"),
            "italic": _flag(r_pr, "i"),
            "alignment": _child_val(p_pr, "jc"),
            "line_spacing": _line_spacing(p_pr),
            "spacing_before_pt": _spacing_pt(p_pr, "before"),
            "spacing_after_pt": _spacing_pt(p_pr, "after"),
            "first_line_indent_dxa": _ind_attr(p_pr, "firstLine"),
            "left_indent_dxa": _ind_attr(p_pr, "left"),
            "right_indent_dxa": _ind_attr(p_pr, "right"),
        }
    return styles


def _paragraph_style_map(docx_path: Path) -> dict[int, str | None]:
    with zipfile.ZipFile(docx_path) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body = root.find("w:body", NS)
    if body is None:
        return {}
    mapping: dict[int, str | None] = {}
    non_empty_index = 0
    for paragraph in body.findall("w:p", NS):
        if _paragraph_text(paragraph).strip():
            mapping[non_empty_index] = _attr(paragraph.find("w:pPr/w:pStyle", NS), "val")
            non_empty_index += 1
    return mapping


def _paragraph_text_map(docx_path: Path) -> dict[int, str]:
    with zipfile.ZipFile(docx_path) as zf:
        root = ET.fromstring(_read_xml(zf, "word/document.xml"))
    body = root.find("w:body", NS)
    if body is None:
        return {}
    mapping: dict[int, str] = {}
    non_empty_index = 0
    for paragraph in body.findall("w:p", NS):
        text = _paragraph_text(paragraph).strip()
        if text:
            mapping[non_empty_index] = text
            non_empty_index += 1
    return mapping


def _qn(local: str) -> str:
    return f"{{{W_NS}}}{local}"


def _int_attr(elem: ET.Element | None, local: str) -> int | None:
    value = _attr(elem, local)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _dxa_attr_to_cm(elem: ET.Element | None, local: str) -> float | None:
    value = _int_attr(elem, local)
    return round(value / (1440 / 2.54), 3) if value is not None else None


def _paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        if node.tag == f"{{{W_NS}}}t" and node.text:
            parts.append(node.text)
        elif node.tag == f"{{{W_NS}}}tab":
            parts.append("\t")
        elif node.tag == f"{{{W_NS}}}br":
            parts.append("\n")
    return "".join(parts).strip()


def _child_val(elem: ET.Element | None, child: str) -> str | None:
    if elem is None:
        return None
    found = elem.find(f"w:{child}", NS)
    return _attr(found, "val") if found is not None else None


def _font_attr(r_pr: ET.Element | None, local: str) -> str | None:
    if r_pr is None:
        return None
    fonts = r_pr.find("w:rFonts", NS)
    return _attr(fonts, local)


def _outline_level(p_pr: ET.Element | None) -> int | None:
    value = _child_val(p_pr, "outlineLvl")
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _font_size_pt(r_pr: ET.Element | None) -> float | None:
    value = _child_val(r_pr, "sz")
    try:
        return int(value) / 2 if value is not None else None
    except ValueError:
        return None


def _flag(r_pr: ET.Element | None, child: str) -> bool | None:
    if r_pr is None:
        return None
    found = r_pr.find(f"w:{child}", NS)
    if found is None:
        return None
    value = _attr(found, "val")
    return value not in {"0", "false", "False", "off"}


def _line_spacing(p_pr: ET.Element | None) -> str | None:
    if p_pr is None:
        return None
    spacing = p_pr.find("w:spacing", NS)
    if spacing is None:
        return None
    line = _attr(spacing, "line")
    rule = _attr(spacing, "lineRule")
    return "/".join(part for part in [line, rule] if part)


def _spacing_pt(p_pr: ET.Element | None, local: str) -> float | None:
    if p_pr is None:
        return None
    spacing = p_pr.find("w:spacing", NS)
    value = _int_attr(spacing, local)
    return round(value / 20, 2) if value is not None else None


def _ind_attr(p_pr: ET.Element | None, local: str) -> int | None:
    if p_pr is None:
        return None
    ind = p_pr.find("w:ind", NS)
    return _int_attr(ind, local)
