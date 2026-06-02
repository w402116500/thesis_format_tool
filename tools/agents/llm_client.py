"""Lazy LLM client configuration and JSON invocation helpers.

The project loads chat-model settings from `.env`, but imports optional LLM
libraries only when an actual model call is requested. This keeps deterministic
unit/smoke checks runnable in a clean Python environment.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from tools.runtime_paths import PROJECT_ROOT

DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_PROVIDER = "deepseek"
DEFAULT_MODEL_NAME = "deepseek-v4-flash"
DEFAULT_BASE_URL = "https://api.deepseek.com"


@dataclass(frozen=True)
class ChatModelConfig:
    provider: str = DEFAULT_PROVIDER
    model_name: str = DEFAULT_MODEL_NAME
    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = DEFAULT_BASE_URL

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_key != "replace-with-your-api-key")

    def redacted(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model_name": self.model_name,
            "base_url": self.base_url,
            "api_key_present": bool(self.api_key),
        }


def load_chat_model_config(
    env_path: str | Path | None = DEFAULT_ENV_PATH,
    environ: Mapping[str, str] | None = None,
) -> ChatModelConfig:
    """Load chat model config from `.env` and environment variables.

    Values in the actual process environment override `.env` file values. The
    API key is returned in memory only and must not be logged or persisted.
    """

    file_values = _read_env_file(Path(env_path)) if env_path else {}
    env_values = dict(environ if environ is not None else os.environ)

    def value(name: str, default: str | None = None) -> str | None:
        raw = env_values.get(name, file_values.get(name, default))
        return raw.strip() if isinstance(raw, str) else raw

    return ChatModelConfig(
        provider=value("CHAT_MODEL_PROVIDER", DEFAULT_PROVIDER) or DEFAULT_PROVIDER,
        model_name=value("CHAT_MODEL_NAME", DEFAULT_MODEL_NAME) or DEFAULT_MODEL_NAME,
        api_key=value("CHAT_MODEL_API_KEY"),
        base_url=value("CHAT_MODEL_BASE_URL", DEFAULT_BASE_URL),
    )


class ChatModelClient:
    """Minimal OpenAI-compatible JSON chat client.

    DeepSeek exposes an OpenAI-compatible chat-completions API, so this client
    uses the `openai` package lazily. LangChain/LangGraph orchestration can wrap
    this class later without changing the rest of the application service.
    """

    def __init__(self, config: ChatModelConfig | None = None) -> None:
        self.config = config or load_chat_model_config()

    @property
    def is_configured(self) -> bool:
        return self.config.is_configured

    def invoke_json(
        self,
        *,
        system_prompt: str,
        user_payload: Mapping[str, Any],
        temperature: float = 0.0,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        """Invoke the configured model and parse a JSON object response."""

        if not self.config.is_configured:
            raise RuntimeError("Chat model API key is not configured")
        try:
            from openai import OpenAI  # type: ignore
        except Exception as exc:  # pragma: no cover - depends on optional package
            raise RuntimeError("openai package is required for live model calls") from exc

        client_kwargs: dict[str, Any] = {"api_key": self.config.api_key, "timeout": timeout}
        if self.config.base_url:
            client_kwargs["base_url"] = self.config.base_url
        client = OpenAI(**client_kwargs)
        response = client.chat.completions.create(
            model=self.config.model_name,
            temperature=temperature,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
        )
        content = response.choices[0].message.content or "{}"
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError("Chat model returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Chat model JSON response must be an object")
        return parsed


def redact_error_message(message: str, config: ChatModelConfig | None = None) -> str:
    """Remove known secret values from an error string before persistence."""

    redacted = message
    if config and config.api_key:
        redacted = redacted.replace(config.api_key, "***REDACTED***")
    return redacted


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_value = stripped.split("=", 1)
        key = key.strip()
        value = raw_value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values
