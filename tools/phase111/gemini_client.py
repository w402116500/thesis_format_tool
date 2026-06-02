"""Phase111 Gemini JSON client.

This module reuses the existing ZA_GEMINI_* configuration contract from the
Template-First visual QA path, but exposes a small text/JSON helper for
Phase111 intermediate artifacts.  The client never persists API keys and
returns structured status objects so callers can fail explicitly instead of
silently producing fake-success artifacts.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tools.rebuild.visual_qa import (
    Transport,
    ZaGeminiConfig,
    load_za_gemini_config,
)


PHASE111_GEMINI_RESPONSE_SCHEMA_VERSION = "phase111_gemini_response.v1"


@dataclass(frozen=True)
class Phase111GeminiClientOptions:
    env_path: str | Path | None = None
    model_name: str | None = None
    timeout_seconds: float = 120.0
    max_transport_attempts: int | None = None


class Phase111GeminiClient:
    """Non-streaming GenerateContent-compatible JSON client for Phase111."""

    def __init__(
        self,
        config: ZaGeminiConfig | None = None,
        *,
        transport: Transport | None = None,
        options: Phase111GeminiClientOptions | None = None,
    ) -> None:
        options = options or Phase111GeminiClientOptions()
        if config is not None:
            loaded = config
        elif options.env_path is None:
            # Use load_za_gemini_config's default DEFAULT_ENV_PATH.  Passing
            # env_path=None explicitly means "do not read .env" in the shared
            # loader, which would make Phase111 ignore the project-level
            # ZA_GEMINI_* configuration.
            loaded = load_za_gemini_config()
        else:
            loaded = load_za_gemini_config(env_path=options.env_path)
        if options.model_name:
            loaded = ZaGeminiConfig(
                base_url=loaded.base_url,
                api_key=loaded.api_key,
                model_name=options.model_name,
                api_version=loaded.api_version,
                max_transport_attempts=loaded.max_transport_attempts,
                ssl_verify=loaded.ssl_verify,
            )
        if options.max_transport_attempts is not None:
            loaded = ZaGeminiConfig(
                base_url=loaded.base_url,
                api_key=loaded.api_key,
                model_name=loaded.model_name,
                api_version=loaded.api_version,
                max_transport_attempts=max(1, int(options.max_transport_attempts or 1)),
                ssl_verify=loaded.ssl_verify,
            )
        self.config = loaded
        self.transport = transport
        self.timeout_seconds = options.timeout_seconds

    @property
    def is_configured(self) -> bool:
        return self.config.is_configured

    def redacted_config(self) -> dict[str, Any]:
        return self.config.redacted()

    def endpoint_url(self) -> str:
        # Keep endpoint semantics identical to tools.rebuild.visual_qa.
        from tools.rebuild.visual_qa import ZaGeminiVisualQaClient

        return ZaGeminiVisualQaClient(self.config, transport=self.transport).endpoint_url()

    def generate_json(
        self,
        *,
        prompt: str,
        response_schema_version: str,
    ) -> dict[str, Any]:
        if not self.config.is_configured:
            return {
                "schema_version": PHASE111_GEMINI_RESPONSE_SCHEMA_VERSION,
                "status": "CONFIG_MISSING",
                "model_name": self.config.model_name,
                "config": self.config.redacted(),
                "response_schema_version": response_schema_version,
                "parsed": None,
                "error": "ZA_GEMINI_* configuration is incomplete",
            }

        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0,
                "response_mime_type": "application/json",
            },
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.api_key}",
        }
        try:
            response = self._send_request(self.endpoint_url(), headers, payload)
            parsed = _extract_json_object(response, response_schema_version=response_schema_version)
            if str(parsed.get("schema_version") or "") != response_schema_version:
                return {
                    "schema_version": PHASE111_GEMINI_RESPONSE_SCHEMA_VERSION,
                    "status": "INVALID_SCHEMA",
                    "model_name": self.config.model_name,
                    "config": self.config.redacted(),
                    "response_schema_version": response_schema_version,
                    "raw_response": response,
                    "parsed": parsed,
                    "error": f"expected schema_version={response_schema_version}, got {parsed.get('schema_version')}",
                }
            return {
                "schema_version": PHASE111_GEMINI_RESPONSE_SCHEMA_VERSION,
                "status": "PASS",
                "model_name": self.config.model_name,
                "config": self.config.redacted(),
                "response_schema_version": response_schema_version,
                "raw_response": response,
                "parsed": parsed,
            }
        except Exception as exc:  # noqa: BLE001 - caller needs structured diagnostics.
            return {
                "schema_version": PHASE111_GEMINI_RESPONSE_SCHEMA_VERSION,
                "status": "ERROR",
                "model_name": self.config.model_name,
                "config": self.config.redacted(),
                "response_schema_version": response_schema_version,
                "parsed": None,
                "error": _redact(str(exc), self.config),
                "error_type": type(exc).__name__,
            }

    def _send_request(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        if self.transport is None:
            from tools.rebuild.visual_qa import _urllib_transport

            return _urllib_transport(
                url,
                headers,
                payload,
                self.timeout_seconds,
                attempts=self.config.max_transport_attempts,
                ssl_verify=self.config.ssl_verify,
            )
        return self.transport(url, headers, payload, self.timeout_seconds)


def _extract_json_object(response: dict[str, Any], *, response_schema_version: str) -> dict[str, Any]:
    if isinstance(response.get("schema_version"), str):
        return response
    if isinstance(response.get("text"), str):
        return _loads_json_text(response["text"], response_schema_version=response_schema_version)
    candidates = response.get("candidates")
    if isinstance(candidates, list):
        for candidate in candidates:
            content = candidate.get("content") if isinstance(candidate, dict) else None
            parts = content.get("parts") if isinstance(content, dict) else None
            if not isinstance(parts, list):
                continue
            for part in parts:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    return _loads_json_text(part["text"], response_schema_version=response_schema_version)
    raise ValueError("Gemini response did not contain JSON text")


def _loads_json_text(text: str, *, response_schema_version: str) -> dict[str, Any]:
    stripped = _strip_code_fence(text.strip())
    parsed = json.loads(stripped)
    if isinstance(parsed, list) and response_schema_version == "phase111_gemini_visual_qa.v1":
        return {"schema_version": response_schema_version, "issues": parsed}
    if not isinstance(parsed, dict):
        raise ValueError("Gemini JSON text must be an object")
    return parsed


def _strip_code_fence(text: str) -> str:
    match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else text


def _redact(message: str, config: ZaGeminiConfig) -> str:
    redacted = message
    if config.api_key:
        redacted = redacted.replace(config.api_key, "<redacted>")
    return redacted
