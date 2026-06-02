
"""ZetaTechs Gemini PDF visual QA provider.

The provider is intentionally independent from the LangChain text-agent path.
It uses a non-streaming GenerateContent-compatible HTTP request by default and
returns a schema-versioned ``pdf_visual_review.v1`` result. All failure paths
produce ``UNAVAILABLE`` so DOCX generation remains independent from visual QA.
"""

from __future__ import annotations

import base64
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from tools.agents.llm_client import DEFAULT_ENV_PATH, _read_env_file
from tools.rebuild.schemas import (
    PDF_VISUAL_REVIEW_SCHEMA_VERSION,
    PdfVisualReviewItem,
    PdfVisualReviewResult,
)

ZA_GEMINI_PROVIDER_NAME = "zatechs_gemini"
_DEFAULT_TIMEOUT_SECONDS = 120.0
_DEFAULT_API_VERSION = "v1beta"
_DEFAULT_MAX_TRANSPORT_ATTEMPTS = 3
_ALLOWED_ITEM_SEVERITIES = {"INFO", "WARNING", "BLOCKING"}
_ALLOWED_SUMMARY_STATUSES = {"PASS", "WARNING", "BLOCKING", "UNAVAILABLE"}
Transport = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]


@dataclass(frozen=True)
class ZaGeminiConfig:
    base_url: str | None = None
    api_key: str | None = field(default=None, repr=False)
    model_name: str | None = None
    api_version: str | None = _DEFAULT_API_VERSION
    max_transport_attempts: int = _DEFAULT_MAX_TRANSPORT_ATTEMPTS
    ssl_verify: bool = True

    @property
    def is_configured(self) -> bool:
        return bool(
            self.base_url
            and self.model_name
            and self.api_key
            and self.api_key not in {"replace-with-your-api-key", "", "..."}
        )

    def redacted(self) -> dict[str, Any]:
        return {
            "provider": ZA_GEMINI_PROVIDER_NAME,
            "base_url": self.base_url,
            "model_name": self.model_name,
            "api_version": self.api_version,
            "max_transport_attempts": self.max_transport_attempts,
            "ssl_verify": self.ssl_verify,
            "api_key_present": bool(self.api_key),
            "configured": self.is_configured,
        }

    def capability_probe(self) -> dict[str, Any]:
        return {
            "provider": ZA_GEMINI_PROVIDER_NAME,
            "configured": self.is_configured,
            "non_streaming_http": True,
            "streaming": "not_assumed",
            "pdf_input": "expected",
            "image_input": "expected",
            "json_output": True,
            "langchain_native_streaming": "not_assumed",
            "schema_version": PDF_VISUAL_REVIEW_SCHEMA_VERSION,
            "model_name": self.model_name,
            "base_url_present": bool(self.base_url),
            "api_key_present": bool(self.api_key),
            "api_version": self.api_version,
            "max_transport_attempts": self.max_transport_attempts,
            "ssl_verify": self.ssl_verify,
        }


def load_za_gemini_config(
    env_path: str | Path | None = DEFAULT_ENV_PATH,
    environ: Mapping[str, str] | None = None,
) -> ZaGeminiConfig:
    """Load ``ZA_GEMINI_*`` from ``.env`` and process environment.

    Process environment values override ``.env`` values. The API key is kept in
    memory only and must not be logged, persisted, or included in reports.
    """

    file_values = _read_env_file(Path(env_path)) if env_path else {}
    env_values = dict(environ if environ is not None else os.environ)

    def value(name: str) -> str | None:
        raw = env_values.get(name, file_values.get(name))
        return raw.strip() if isinstance(raw, str) else raw

    def int_value(name: str, default: int) -> int:
        raw = value(name)
        if not raw:
            return default
        try:
            return max(1, min(int(raw), 5))
        except ValueError:
            return default

    def bool_value(name: str, default: bool) -> bool:
        raw = value(name)
        if raw is None or raw == "":
            return default
        return raw.lower() not in {"0", "false", "no", "off"}

    return ZaGeminiConfig(
        base_url=value("ZA_GEMINI_BASE_URL"),
        api_key=value("ZA_GEMINI_API_KEY"),
        model_name=value("ZA_GEMINI_MODEL_NAME"),
        api_version=value("ZA_GEMINI_API_VERSION") or _DEFAULT_API_VERSION,
        max_transport_attempts=int_value(
            "ZA_GEMINI_MAX_TRANSPORT_ATTEMPTS",
            int_value("ZA_GEMINI_MAX_RETRIES", _DEFAULT_MAX_TRANSPORT_ATTEMPTS),
        ),
        ssl_verify=bool_value("ZA_GEMINI_SSL_VERIFY", True),
    )


class ZaGeminiVisualQaClient:
    """Non-streaming visual QA client for ZetaTechs Gemini-compatible APIs."""

    def __init__(
        self,
        config: ZaGeminiConfig | None = None,
        *,
        transport: Transport | None = None,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.config = config or load_za_gemini_config()
        self.transport = transport or _urllib_transport
        self._default_transport = transport is None
        self.timeout_seconds = timeout_seconds

    @property
    def is_configured(self) -> bool:
        return self.config.is_configured

    def capability_probe(self) -> dict[str, Any]:
        return self.config.capability_probe()

    def review_pdf(
        self,
        pdf_path: str | Path,
        *,
        task_id: str,
        out_json: str | Path | None = None,
        position_summary: Mapping[str, Any] | None = None,
    ) -> PdfVisualReviewResult:
        pdf = Path(pdf_path)
        if not pdf.is_file():
            raise FileNotFoundError(f"PDF not found: {pdf}")
        if pdf.suffix.lower() != ".pdf":
            raise ValueError("visual QA input must be a PDF file")

        if not self.config.is_configured:
            result = PdfVisualReviewResult.unavailable(
                task_id=task_id,
                pdf_path=pdf,
                provider=ZA_GEMINI_PROVIDER_NAME,
                model_name=self.config.model_name,
                reason="ZA_GEMINI_* 配置不完整；视觉审核已降级为人工 PDF 评审。",
                error_type="CONFIG_MISSING",
            )
            return _write_if_requested(result, out_json)

        try:
            payload = self._build_payload(pdf, position_summary=position_summary)
            headers = self._headers()
            response = self._send_request(self.endpoint_url(), headers, payload)
            parsed = _extract_review_json(response)
            result = PdfVisualReviewResult.from_dict(
                _normalize_review_payload(parsed, task_id=task_id, pdf_path=pdf, config=self.config)
            )
        except Exception as exc:
            result = PdfVisualReviewResult.unavailable(
                task_id=task_id,
                pdf_path=pdf,
                provider=ZA_GEMINI_PROVIDER_NAME,
                model_name=self.config.model_name,
                reason=_redact(str(exc), self.config),
                error_type=type(exc).__name__,
            )
        return _write_if_requested(result, out_json)

    def review_image(
        self,
        image_path: str | Path,
        *,
        task_id: str,
        out_json: str | Path | None = None,
        position_summary: Mapping[str, Any] | None = None,
    ) -> PdfVisualReviewResult:
        """Review one rendered page image with the same output schema.

        Phase 91 primarily targets PDF input, but page-image input is kept here
        because the visual QA provider must support PDF-or-screenshot review.
        """

        image = Path(image_path)
        if not image.is_file():
            raise FileNotFoundError(f"image not found: {image}")
        mime_type = _mime_type_for_image(image)
        if not mime_type:
            raise ValueError("visual QA image input must be PNG, JPEG, or WEBP")
        if not self.config.is_configured:
            result = PdfVisualReviewResult.unavailable(
                task_id=task_id,
                pdf_path=None,
                provider=ZA_GEMINI_PROVIDER_NAME,
                model_name=self.config.model_name,
                reason="ZA_GEMINI_* 配置不完整；截图视觉审核已降级为人工评审。",
                error_type="CONFIG_MISSING",
            )
            return _write_if_requested(result, out_json)
        try:
            payload = self._build_inline_payload(
                data_path=image,
                mime_type=mime_type,
                position_summary=position_summary,
                prompt_suffix="输入是一页论文 PDF 渲染截图，请仍按 pdf_visual_review.v1 输出。",
            )
            headers = self._headers()
            response = self._send_request(self.endpoint_url(), headers, payload)
            parsed = _extract_review_json(response)
            result = PdfVisualReviewResult.from_dict(
                _normalize_review_payload(parsed, task_id=task_id, pdf_path=None, config=self.config)
            )
        except Exception as exc:
            result = PdfVisualReviewResult.unavailable(
                task_id=task_id,
                pdf_path=None,
                provider=ZA_GEMINI_PROVIDER_NAME,
                model_name=self.config.model_name,
                reason=_redact(str(exc), self.config),
                error_type=type(exc).__name__,
            )
        return _write_if_requested(result, out_json)

    def endpoint_url(self) -> str:
        if not self.config.base_url or not self.config.model_name:
            return ""
        base = self.config.base_url.rstrip("/")
        model = self.config.model_name.strip()
        if "{model}" in base:
            return base.format(model=model)
        if base.endswith(":generateContent") or base.endswith("/generateContent"):
            return base
        if f"/{model}" in base or f"/{model}:" in base:
            return base if base.endswith(":generateContent") else base + ":generateContent"
        if _is_url_root(base):
            version = (self.config.api_version or _DEFAULT_API_VERSION).strip("/")
            return f"{base}/{version}/models/{model}:generateContent"
        return f"{base}/models/{model}:generateContent"

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.api_key}",
        }

    def _send_request(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if self._default_transport:
            return _urllib_transport(
                url,
                headers,
                payload,
                self.timeout_seconds,
                attempts=self.config.max_transport_attempts,
                ssl_verify=self.config.ssl_verify,
            )
        return self.transport(url, headers, payload, self.timeout_seconds)

    def _build_payload(self, pdf: Path, *, position_summary: Mapping[str, Any] | None) -> dict[str, Any]:
        return self._build_inline_payload(
            data_path=pdf,
            mime_type="application/pdf",
            position_summary=position_summary,
            prompt_suffix="输入是 formatted.pdf，请从 PDF 视觉版式角度审核。",
        )

    def _build_inline_payload(
        self,
        *,
        data_path: Path,
        mime_type: str,
        position_summary: Mapping[str, Any] | None,
        prompt_suffix: str,
    ) -> dict[str, Any]:
        encoded = base64.b64encode(data_path.read_bytes()).decode("ascii")
        parts: list[dict[str, Any]] = [
            {"text": _visual_review_prompt(position_summary=position_summary, suffix=prompt_suffix)},
            {"inline_data": {"mime_type": mime_type, "data": encoded}},
        ]
        return {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0,
                "response_mime_type": "application/json",
            },
        }


def _visual_review_prompt(*, position_summary: Mapping[str, Any] | None, suffix: str) -> str:
    position_text = ""
    if position_summary:
        safe_summary = json.dumps(position_summary, ensure_ascii=False, sort_keys=True)
        position_text = f"\n可选位置摘要（仅用于关联 position_id）：{safe_summary[:4000]}"
    return (
        "你是论文格式 PDF 视觉审核器。请检查页边距、标题层级、页眉页脚、页码、空白页、"
        "表格/图片溢出、重叠、截断、乱码、参考文献区域异常等版式问题。"
        "只输出 JSON 对象，不要输出 Markdown。JSON 必须符合 schema_version=pdf_visual_review.v1，"
        "summary.status 只能是 PASS、WARNING、BLOCKING 或 UNAVAILABLE；items 中每项包含 "
        "visual_issue_id、page、severity、issue_type、region、description、suggestion、position_id。"
        f"\n{suffix}{position_text}"
    )


def _urllib_transport(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
    *,
    attempts: int = _DEFAULT_MAX_TRANSPORT_ATTEMPTS,
    ssl_verify: bool = True,
) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    safe_attempts = max(1, min(int(attempts or 1), 5))
    context = None if ssl_verify else ssl._create_unverified_context()  # nosec B323 - opt-in local diagnostics only
    last_exc: BaseException | None = None
    body: str | None = None
    for attempt_index in range(1, safe_attempts + 1):
        try:
            urlopen_kwargs: dict[str, Any] = {"timeout": timeout}
            if context is not None:
                urlopen_kwargs["context"] = context
            with urllib.request.urlopen(request, **urlopen_kwargs) as response:  # nosec B310 - configured provider endpoint
                body = response.read().decode("utf-8", errors="replace")
            break
        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="replace")
            if exc.code >= 500 and attempt_index < safe_attempts:
                last_exc = exc
                _sleep_before_retry(attempt_index)
                continue
            raise RuntimeError(f"Gemini visual QA HTTP {exc.code}: {error_body[:500]}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, ssl.SSLError, OSError) as exc:
            last_exc = exc
            if attempt_index >= safe_attempts:
                break
            _sleep_before_retry(attempt_index)
    if body is None:
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Gemini visual QA request did not receive a response")
    if not body.strip():
        raise ValueError("Gemini visual QA returned an empty response")
    parsed = json.loads(body)
    if not isinstance(parsed, dict):
        raise ValueError("Gemini visual QA response must be a JSON object")
    return parsed


def _is_url_root(base_url: str) -> bool:
    parsed = urlparse(base_url)
    return bool(parsed.scheme and parsed.netloc and not parsed.path.strip("/"))


def _sleep_before_retry(attempt_index: int) -> None:
    time.sleep(min(2.0, 0.4 * attempt_index))


def _extract_review_json(response: dict[str, Any]) -> dict[str, Any]:
    if response.get("schema_version") == PDF_VISUAL_REVIEW_SCHEMA_VERSION:
        return response
    if isinstance(response.get("text"), str):
        return _loads_json_text(response["text"])
    candidates = response.get("candidates")
    if isinstance(candidates, list):
        for candidate in candidates:
            content = candidate.get("content") if isinstance(candidate, dict) else None
            parts = content.get("parts") if isinstance(content, dict) else None
            if not isinstance(parts, list):
                continue
            for part in parts:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    return _loads_json_text(part["text"])
    raise ValueError("Gemini visual QA response did not contain pdf_visual_review JSON")


def _loads_json_text(text: str) -> dict[str, Any]:
    stripped = _strip_code_fence(text.strip())
    parsed = json.loads(stripped)
    if not isinstance(parsed, dict):
        raise ValueError("Gemini visual QA JSON text must be an object")
    return parsed


def _strip_code_fence(text: str) -> str:
    match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else text


def _normalize_review_payload(
    data: dict[str, Any],
    *,
    task_id: str,
    pdf_path: Path | None,
    config: ZaGeminiConfig,
) -> dict[str, Any]:
    normalized = dict(data)
    normalized["schema_version"] = normalized.get("schema_version") or PDF_VISUAL_REVIEW_SCHEMA_VERSION
    normalized["task_id"] = task_id
    normalized["pdf_path"] = str(pdf_path) if pdf_path is not None else normalized.get("pdf_path")
    normalized["provider"] = ZA_GEMINI_PROVIDER_NAME
    normalized["model_name"] = config.model_name
    summary = dict(normalized.get("summary") or {})
    if "status" not in summary:
        summary["status"] = _infer_status_from_items(normalized.get("items") or [])
    summary["status"] = _normalize_status(summary.get("status"))
    normalized["summary"] = summary
    normalized["items"] = [
        _normalize_item(item, index)
        for index, item in enumerate(normalized.get("items") or [], start=1)
    ]
    if summary["status"] != "UNAVAILABLE" and any(item.get("severity") == "BLOCKING" for item in normalized["items"]):
        summary["status"] = "BLOCKING"
    summary.setdefault("item_count", len(normalized["items"]))
    summary["severity_counts"] = _severity_counts(normalized["items"])
    summary["issue_type_counts"] = _issue_type_counts(normalized["items"])
    summary.setdefault("requires_human_review", summary["status"] in {"WARNING", "BLOCKING", "UNAVAILABLE"})
    return normalized


def _normalize_item(item: Any, index: int) -> dict[str, Any]:
    if not isinstance(item, dict):
        item = {"description": str(item)}
    normalized = dict(item)
    normalized["visual_issue_id"] = normalized.get("visual_issue_id") or f"V-{index:06d}"
    normalized["severity"] = _normalize_severity(normalized.get("severity"))
    normalized["issue_type"] = normalized.get("issue_type") or "visual_issue"
    normalized["description"] = normalized.get("description") or "视觉审核发现未命名问题"
    normalized.setdefault("page", None)
    normalized.setdefault("region", None)
    normalized.setdefault("suggestion", None)
    normalized.setdefault("position_id", None)
    return normalized


def _infer_status_from_items(items: Any) -> str:
    if not items:
        return "PASS"
    severities = [_normalize_severity(item.get("severity", "WARNING")) for item in items if isinstance(item, dict)]
    return "BLOCKING" if "BLOCKING" in severities else "WARNING"


def _severity_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        severity = _normalize_severity(item.get("severity"))
        counts[severity] = counts.get(severity, 0) + 1
    return counts


def _issue_type_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        issue_type = str(item.get("issue_type") or "visual_issue")
        counts[issue_type] = counts.get(issue_type, 0) + 1
    return counts


def _normalize_status(value: Any) -> str:
    status = _canonical_token(value)
    if status in _ALLOWED_SUMMARY_STATUSES:
        return status
    if status in {"OK", "GOOD", "SUCCESS", "正常", "通过", "合格"}:
        return "PASS"
    if status in {"WARN", "MEDIUM", "MINOR", "注意", "警告"}:
        return "WARNING"
    if status in {"ERROR", "FAIL", "FAILED", "FAILURE", "CRITICAL", "HIGH", "严重", "阻断", "不通过"}:
        return "BLOCKING"
    return "WARNING"


def _normalize_severity(value: Any) -> str:
    severity = _canonical_token(value)
    if severity in _ALLOWED_ITEM_SEVERITIES:
        return severity
    if severity in {"OK", "PASS", "GOOD", "LOW", "MINOR", "NOTICE", "提示", "信息", "轻微"}:
        return "INFO"
    if severity in {"WARN", "MEDIUM", "MODERATE", "注意", "警告", "中等"}:
        return "WARNING"
    if severity in {"ERROR", "FAIL", "FAILED", "FAILURE", "CRITICAL", "HIGH", "FATAL", "严重", "阻断", "不通过"}:
        return "BLOCKING"
    return "WARNING"


def _canonical_token(value: Any) -> str:
    token = str(value or "").strip().upper()
    token = token.replace("-", "_").replace(" ", "_")
    return token


def _mime_type_for_image(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix == ".png":
        return "image/png"
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if suffix == ".webp":
        return "image/webp"
    return None


def _write_if_requested(result: PdfVisualReviewResult, out_json: str | Path | None) -> PdfVisualReviewResult:
    if out_json:
        result.write_json(out_json)
    return result


def _redact(message: str, config: ZaGeminiConfig) -> str:
    redacted = message
    for secret in [config.api_key]:
        if secret:
            redacted = redacted.replace(secret, "***REDACTED***")
    return redacted
