"""User-facing provider and local tool capability snapshots.

This module converts low-level preflight checks and model configuration into a
small, redacted capability contract for the desktop settings page.  It never
persists API keys, raw provider requests, prompts, PDF/image payloads, or base64
content.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

from tools.agents.llm_client import ChatModelConfig, load_chat_model_config
from tools.db.database import utc_now_iso
from tools.environment.preflight import CheckResult, PreflightChecker, PreflightReport
from tools.runtime_paths import PROJECT_ROOT
from tools.rebuild.visual_qa import ZaGeminiConfig, load_za_gemini_config


READY = "READY"
DEGRADED = "DEGRADED"
UNAVAILABLE = "UNAVAILABLE"
BLOCKING = "BLOCKING"


@dataclass(frozen=True)
class ProviderCapability:
    provider_name: str
    display_name: str
    category: str
    status: str
    configured: bool
    available: bool
    user_message: str
    model_name: str | None = None
    checked_at: str | None = None
    details: list[str] = field(default_factory=list)
    capability: dict[str, Any] = field(default_factory=dict)
    error_message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any], *, checked_at: str | None = None) -> "ProviderCapability":
        """Load a capability from the redacted JSON stored in SQLite."""

        capability = payload.get("capability")
        details = payload.get("details")
        provider_name = payload.get("provider_name")
        if provider_name is None and isinstance(capability, Mapping):
            provider_name = capability.get("provider")
        return cls(
            provider_name=str(provider_name or payload.get("provider") or "unknown_provider"),
            display_name=str(payload.get("display_name") or payload.get("provider_name") or "未知能力"),
            category=str(payload.get("category") or "provider"),
            status=str(payload.get("status") or UNAVAILABLE),
            configured=bool(payload.get("configured", False)),
            available=bool(payload.get("available", False)),
            user_message=str(payload.get("user_message") or payload.get("message") or "能力状态未知"),
            model_name=payload.get("model_name") if payload.get("model_name") is not None else None,
            checked_at=str(payload.get("checked_at") or checked_at or utc_now_iso()),
            details=[str(item) for item in details] if isinstance(details, list) else [],
            capability=dict(capability) if isinstance(capability, Mapping) else {},
            error_message=payload.get("error_message") if payload.get("error_message") is not None else None,
        )


@dataclass(frozen=True)
class ProviderCapabilitySnapshot:
    checked_at: str
    overall_status: str
    overall_message: str
    capabilities: list[ProviderCapability]
    preflight: PreflightReport | None = field(default=None, repr=False, compare=False)

    def to_dict(self, *, include_preflight: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "checked_at": self.checked_at,
            "overall_status": self.overall_status,
            "overall_message": self.overall_message,
            "capabilities": [capability.to_dict() for capability in self.capabilities],
        }
        if include_preflight and self.preflight is not None:
            data["preflight"] = self.preflight.to_dict()
        return data


def probe_provider_capabilities(
    *,
    project_root: str | Path = PROJECT_ROOT,
    output_dir: str | Path | None = None,
    preflight: PreflightReport | None = None,
) -> ProviderCapabilitySnapshot:
    """Build a redacted provider/tool capability snapshot for the settings page."""

    root = Path(project_root)
    checked_at = utc_now_iso()
    report = preflight or PreflightChecker(root).run(output_dir=output_dir)
    checks = {check.name: check for check in report.checks}
    chat_config = load_chat_model_config(env_path=root / ".env")
    gemini_config = load_za_gemini_config(env_path=root / ".env")
    word = checks.get("word")
    libreoffice = checks.get("libreoffice")

    capabilities = [
        _deepseek_capability(chat_config, checks.get("model_config"), checked_at),
        _gemini_capability(gemini_config, checks.get("za_gemini_config"), checked_at),
        _word_capability(word, checked_at),
        _libreoffice_capability(libreoffice, checked_at),
        _pdf_gate_capability(word, libreoffice, checked_at),
    ]
    overall_status = _overall_status(report, capabilities)
    return ProviderCapabilitySnapshot(
        checked_at=checked_at,
        overall_status=overall_status,
        overall_message=_overall_message(overall_status),
        capabilities=capabilities,
        preflight=report,
    )


def snapshot_from_provider_rows(rows: list[Mapping[str, Any]]) -> ProviderCapabilitySnapshot | None:
    """Reconstruct the latest redacted capability snapshot from DB rows."""

    if not rows:
        return None
    capabilities: list[ProviderCapability] = []
    checked_at = ""
    for row in rows:
        row_checked_at = str(row.get("checked_at") or "")
        checked_at = max(checked_at, row_checked_at)
        payload = row.get("capability_json")
        if isinstance(payload, str):
            try:
                import json

                parsed: Any = json.loads(payload)
            except Exception:
                parsed = {}
        elif isinstance(payload, Mapping):
            parsed = dict(payload)
        else:
            parsed = {}
        if not isinstance(parsed, Mapping):
            parsed = {}
        parsed = dict(parsed)
        parsed.setdefault("provider_name", row.get("provider_name"))
        parsed.setdefault("model_name", row.get("model_name"))
        parsed.setdefault("status", row.get("status"))
        parsed.setdefault("error_message", row.get("error_message"))
        parsed.setdefault("checked_at", row_checked_at)
        capabilities.append(ProviderCapability.from_dict(parsed, checked_at=row_checked_at))
    overall_status = _overall_status_from_capabilities(capabilities)
    return ProviderCapabilitySnapshot(
        checked_at=checked_at or utc_now_iso(),
        overall_status=overall_status,
        overall_message=_overall_message(overall_status),
        capabilities=capabilities,
    )


def _deepseek_capability(
    config: ChatModelConfig,
    check: CheckResult | None,
    checked_at: str,
) -> ProviderCapability:
    configured = config.is_configured
    provider_label = "DeepSeek" if config.provider.lower() == "deepseek" else config.provider
    status = READY if configured else DEGRADED
    message = (
        f"{provider_label} 文本 Agent 已配置，可用于结构化建议、报告解释和局部修改计划。"
        if configured
        else f"{provider_label} 文本 Agent 未完整配置；将使用规则模式，仍可生成 DOCX 并进入人工评审。"
    )
    return ProviderCapability(
        provider_name="deepseek_text_agent",
        display_name=f"{provider_label} 文本 Agent",
        category="model",
        status=status,
        configured=configured,
        available=configured,
        model_name=config.model_name,
        user_message=message,
        checked_at=checked_at,
        details=[
            f"模型：{config.model_name}",
            f"API Key：{'已配置' if bool(config.api_key) else '未配置'}",
            f"Base URL：{'已配置' if bool(config.base_url) else '未配置'}",
            "用途：结构化建议、报告解释、局部修改计划。",
        ],
        capability={
            "provider": config.provider,
            "model_name": config.model_name,
            "api_key_present": bool(config.api_key),
            "base_url_present": bool(config.base_url),
            "structured_json": True,
            "task_role": "text_agent",
            "writes_documents": False,
        },
        error_message=None if configured else (check.message if check else "CHAT_MODEL_* 未完整配置"),
    )


def _gemini_capability(
    config: ZaGeminiConfig,
    check: CheckResult | None,
    checked_at: str,
) -> ProviderCapability:
    configured = config.is_configured
    status = READY if configured else UNAVAILABLE
    message = (
        "Gemini 视觉审核已配置，可用于 PDF/截图多模态审核。"
        if configured
        else "Gemini 视觉审核未完整配置；PDF/截图视觉审核会转入人工评审，不会阻止 DOCX 生成。"
    )
    return ProviderCapability(
        provider_name="zatechs_gemini_visual",
        display_name="Gemini 视觉审核",
        category="model",
        status=status,
        configured=configured,
        available=configured,
        model_name=config.model_name,
        user_message=message,
        checked_at=checked_at,
        details=[
            f"模型：{config.model_name or '未配置'}",
            f"API Key：{'已配置' if bool(config.api_key) else '未配置'}",
            f"Base URL：{'已配置' if bool(config.base_url) else '未配置'}",
            "用途：PDF/页面截图视觉审核；第三方接口按非流式调用处理。",
        ],
        capability=config.capability_probe(),
        error_message=None if configured else (check.message if check else "ZA_GEMINI_* 未完整配置"),
    )


def _word_capability(check: CheckResult | None, checked_at: str) -> ProviderCapability:
    ok = bool(check and check.ok)
    message = (
        "检测到 Word；PDF Gate 将优先通过 Word COM ExportAsFixedFormat 直接导出 formatted.docx。"
        if ok
        else "未检测到 Word；仍可生成 DOCX，PDF 导出会尝试 LibreOffice 或进入人工确认。"
    )
    return ProviderCapability(
        provider_name="word_com_pdf",
        display_name="Word COM PDF 导出",
        category="pdf_tool",
        status=READY if ok else UNAVAILABLE,
        configured=ok,
        available=ok,
        user_message=message,
        checked_at=checked_at,
        details=["用途：从最终 formatted.docx 直接导出 PDF，并可配合 Word 刷新域/目录；docx2pdf 仅作为 Word 兜底。"],
        capability={"pdf_export": "word_com_export_as_fixed_format", "docx2pdf_fallback": True, "available": ok},
        error_message=None if ok else (check.message if check else "未检测到 Word"),
    )


def _libreoffice_capability(check: CheckResult | None, checked_at: str) -> ProviderCapability:
    ok = bool(check and check.ok)
    message = (
        "检测到 LibreOffice；可作为 PDF 导出与预览的备用方案。"
        if ok
        else "未检测到 LibreOffice；Word 不可用时 PDF 预览/视觉审核会进入人工确认。"
    )
    return ProviderCapability(
        provider_name="libreoffice_pdf",
        display_name="LibreOffice PDF 导出",
        category="pdf_tool",
        status=READY if ok else UNAVAILABLE,
        configured=ok,
        available=ok,
        user_message=message,
        checked_at=checked_at,
        details=["用途：Word COM 不可用时的 PDF 导出备用方案。"],
        capability={"pdf_export": "libreoffice", "available": ok},
        error_message=None if ok else (check.message if check else "未检测到 LibreOffice"),
    )


def _pdf_gate_capability(
    word: CheckResult | None,
    libreoffice: CheckResult | None,
    checked_at: str,
) -> ProviderCapability:
    word_ok = bool(word and word.ok)
    libreoffice_ok = bool(libreoffice and libreoffice.ok)
    available = word_ok or libreoffice_ok
    if word_ok:
        message = "PDF Gate 可用：将优先使用 Word COM ExportAsFixedFormat 直接导出 formatted.docx，失败后再尝试 docx2pdf/LibreOffice。"
    elif libreoffice_ok:
        message = "PDF Gate 可用：当前将使用 LibreOffice 导出 PDF。"
    else:
        message = "PDF 导出工具均不可用；DOCX 仍可生成，但 PDF 预览/视觉审核需要人工完成。"
    return ProviderCapability(
        provider_name="pdf_gate",
        display_name="PDF Gate",
        category="pdf_gate",
        status=READY if available else DEGRADED,
        configured=available,
        available=available,
        user_message=message,
        checked_at=checked_at,
        details=[
            f"Word COM ExportAsFixedFormat：{'优先使用' if word_ok else '不可用'}",
            f"docx2pdf：{'Word COM 失败后的备用' if word_ok else '需本机 Word'}",
            f"LibreOffice：{'可用' if libreoffice_ok else '不可用'}",
            "不可用时不会判定 DOCX 损坏，会提示人工 PDF 评审。",
        ],
        capability={
            "can_export_pdf": available,
            "word_com_available": word_ok,
            "word_com_export_as_fixed_format_preferred": word_ok,
            "docx2pdf_word_fallback": word_ok,
            "libreoffice_available": libreoffice_ok,
            "degrades_to_manual_review": not available,
        },
        error_message=None if available else "Word COM 与 LibreOffice 均不可用",
    )


def _overall_status(report: PreflightReport, capabilities: list[ProviderCapability]) -> str:
    if any((not check.ok) and check.severity == "blocking" for check in report.checks):
        return BLOCKING
    return _overall_status_from_capabilities(capabilities)


def _overall_status_from_capabilities(capabilities: list[ProviderCapability]) -> str:
    if any(capability.status == BLOCKING for capability in capabilities):
        return BLOCKING
    if any(capability.status in {DEGRADED, UNAVAILABLE} for capability in capabilities):
        return DEGRADED
    return READY


def _overall_message(status: str) -> str:
    if status == READY:
        return "模型与 PDF 工具能力均已就绪。"
    if status == BLOCKING:
        return "存在必须先修复的环境问题；请按环境预检提示处理后再开始任务。"
    return "部分能力不可用，系统会自动降级到规则处理或人工评审，并继续保护原始论文。"
