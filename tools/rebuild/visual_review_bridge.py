"""Bridge PDF visual QA results into human review and reports."""

from __future__ import annotations

from typing import Any

from tools.core.format_verifier import VerificationIssue, VerificationReport
from tools.core.human_review import ReviewItem
from tools.db.database import utc_now_iso
from tools.rebuild.schemas import PdfVisualReviewItem, PdfVisualReviewResult


def visual_review_items_for_human_review(result: PdfVisualReviewResult) -> list[ReviewItem]:
    """Convert visual QA issues into GUI-safe human review items."""

    items: list[ReviewItem] = []
    for index, issue in enumerate(result.items, start=1):
        risk_level = _risk_level(issue)
        safe_issue_id = _safe_id(issue.visual_issue_id) or f"{index:04d}"
        items.append(
            ReviewItem(
                review_id=f"visual-{safe_issue_id}",
                task_id=result.task_id,
                action_id=f"visual-{safe_issue_id}",
                position_id=issue.position_id or f"visual:page:{issue.page or index:06d}",
                issue=_issue_title(issue),
                suggested_action={
                    "source": "visual_qa",
                    "provider": result.provider,
                    "model_name": result.model_name,
                    "visual_issue_id": issue.visual_issue_id,
                    "operation": "visual_review",
                    "issue_type": issue.issue_type,
                    "page": issue.page,
                    "region": issue.region,
                    "severity": issue.severity,
                    "description": issue.description,
                    "suggestion": issue.suggestion,
                    "location_label": _user_location(issue),
                },
                text_preview=_text_preview(issue),
                user_location_label=_user_location(issue),
                risk_level=risk_level,
                reason=issue.description,
            )
        )
    return items


def merge_visual_review_into_report(
    report: VerificationReport,
    visual_review: PdfVisualReviewResult,
) -> VerificationReport:
    """Return a report carrying visual QA summary/items and delivery impact."""

    visual_issues = [_verification_issue(item) for item in visual_review.items]
    issues = list(report.issues) + visual_issues
    status = _combined_status(report.status, visual_review.status, issues)
    base_deliverable = bool(report.summary.get("deliverable", report.status in {"PASS", "WARNING"}))
    deliverable = base_deliverable and status in {"PASS", "WARNING"} and visual_review.status != "BLOCKING"
    summary = dict(report.summary)
    summary["status"] = status
    summary["visual_review"] = _visual_summary(visual_review)
    summary["visual_review_items"] = [_visual_issue_summary(item) for item in visual_review.items]
    summary["visual_review_status"] = visual_review.status
    summary["visual_review_item_count"] = len(visual_review.items)
    summary["visual_blocking_count"] = sum(1 for item in visual_review.items if item.severity == "BLOCKING")
    summary["visual_warning_count"] = sum(1 for item in visual_review.items if item.severity == "WARNING")
    summary["blocking_count"] = sum(1 for issue in issues if issue.severity == "BLOCKING")
    summary["warning_count"] = sum(1 for issue in issues if issue.severity == "WARNING")
    summary["deliverable"] = deliverable
    summary["delivery_status"] = "deliverable" if deliverable else "not_deliverable"
    summary["delivery_message"] = _delivery_message(status, visual_review.status, deliverable)
    return VerificationReport(
        schema_version=report.schema_version,
        status=status,
        generated_at=utc_now_iso(),
        input_docx=report.input_docx,
        formatted_docx=report.formatted_docx,
        issues=issues,
        summary=summary,
    )


def _verification_issue(item: PdfVisualReviewItem) -> VerificationIssue:
    return VerificationIssue(
        severity=_issue_severity(item),
        code=f"VISUAL_{item.issue_type.upper()}",
        message=f"{_user_location(item)}：{item.description}" + (f"；建议：{item.suggestion}" if item.suggestion else ""),
        position_id=item.position_id,
        action_id=item.visual_issue_id,
    )


def _visual_summary(result: PdfVisualReviewResult) -> dict[str, Any]:
    return {
        "schema_version": result.schema_version,
        "status": result.status,
        "provider": result.provider,
        "model_name": result.model_name,
        "pdf_path": result.pdf_path,
        "item_count": len(result.items),
        "summary": dict(result.summary),
    }


def _visual_issue_summary(item: PdfVisualReviewItem) -> dict[str, Any]:
    return {
        "visual_issue_id": item.visual_issue_id,
        "page": item.page,
        "severity": item.severity,
        "issue_type": item.issue_type,
        "region": item.region,
        "description": item.description,
        "suggestion": item.suggestion,
        "position_id": item.position_id,
    }


def _issue_severity(item: PdfVisualReviewItem) -> str:
    if item.severity == "BLOCKING":
        return "BLOCKING"
    if item.severity == "WARNING":
        return "WARNING"
    return "INFO"


def _safe_id(value: str | None) -> str:
    return "".join(ch if ch.isalnum() or ch in {"-", "_"} else "-" for ch in str(value or "")).strip("-")


def _combined_status(status: str, visual_status: str, issues: list[VerificationIssue]) -> str:
    if visual_status == "BLOCKING" or any(issue.severity == "BLOCKING" for issue in issues):
        return "BLOCKING"
    if visual_status in {"WARNING", "UNAVAILABLE"} or any(issue.severity == "WARNING" for issue in issues):
        return "WARNING"
    return status


def _delivery_message(status: str, visual_status: str, deliverable: bool) -> str:
    if visual_status == "BLOCKING":
        return "不可交付：视觉审核发现阻断版式问题，请处理后重新生成"
    if status == "BLOCKING" or not deliverable:
        return "不可交付：存在阻断问题，请查看报告并重新修复"
    if visual_status == "UNAVAILABLE":
        return "需人工确认：视觉审核不可用，请人工检查 PDF 后再交付"
    if visual_status == "WARNING":
        return "需人工确认：视觉审核发现警告项"
    return "可交付：未发现阻断问题"


def _risk_level(item: PdfVisualReviewItem) -> str:
    if item.severity == "BLOCKING":
        return "blocking"
    if item.severity == "WARNING":
        return "high"
    return "medium"


def _issue_title(item: PdfVisualReviewItem) -> str:
    return f"视觉审核：{item.issue_type}"


def _text_preview(item: PdfVisualReviewItem) -> str:
    page = f"第 {item.page} 页" if item.page else "PDF"
    region = f" / {item.region}" if item.region else ""
    return f"{page}{region}：{item.description}"


def _user_location(item: PdfVisualReviewItem) -> str:
    parts = []
    if item.page:
        parts.append(f"第 {item.page} 页")
    if item.region:
        parts.append(str(item.region))
    if item.position_id:
        parts.append(str(item.position_id))
    return " / ".join(parts) if parts else "PDF 视觉审核"
