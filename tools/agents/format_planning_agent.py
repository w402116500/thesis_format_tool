"""Format Planning Agent facade.

This module is the Agent-facing boundary. It can call an LLM for a structured
JSON plan when explicitly enabled, and otherwise uses the deterministic fallback
planner. In both paths the output is validated before it is returned or written.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from tools.agents.llm_client import ChatModelClient, redact_error_message
from tools.agents.orchestrator import record_fallback_checkpoint, thread_id_for_task
from tools.core.format_planner import FormatPlan, FormatPlanValidationError, FormatPlanner, PROMPT_VERSION
from tools.core.position_indexer import DocumentPositionIndex
from tools.core.template_profile import TemplateProfile
from tools.core.thesis_analyzer import ThesisStructure

SYSTEM_PROMPT = f"""
你是论文 DOCX 格式计划生成组件。输出必须是 JSON object，schema_version=1，prompt_version={PROMPT_VERSION}。
只能生成结构化格式计划，不得生成 OOXML 片段，不得修改 DOCX，不得输出 API Key、原始 Prompt 或全文。
每个 action 必须绑定 position_id，且 review_status 只能是 approved、manual_review、blocking。
""".strip()


class FormatPlanningAgent:
    def __init__(
        self,
        *,
        llm_client: ChatModelClient | None = None,
        fallback_planner: FormatPlanner | None = None,
        max_llm_attempts: int = 2,
    ) -> None:
        self.llm_client = llm_client
        self.fallback_planner = fallback_planner or FormatPlanner()
        self.max_llm_attempts = max(1, max_llm_attempts)

    def run(
        self,
        *,
        task_id: str,
        profile: TemplateProfile,
        structure: ThesisStructure,
        position_index: DocumentPositionIndex,
        output_path: str | Path | None = None,
        use_llm: bool = False,
    ) -> FormatPlan:
        thread_id = thread_id_for_task(task_id)
        record_fallback_checkpoint(
            thread_id=thread_id,
            checkpoint_key="format_planning:start",
            stage="planning",
            payload_summary={
                "position_count": len(position_index.positions),
                "use_llm": use_llm,
                "profile_schema_version": profile.schema_version,
            },
        )
        if use_llm and self.llm_client and self.llm_client.is_configured:
            payload = build_sanitized_payload(profile, structure, position_index, task_id=task_id, thread_id=thread_id)
            plan = self._run_llm_with_fallback(
                task_id=task_id,
                thread_id=thread_id,
                profile=profile,
                structure=structure,
                position_index=position_index,
                payload=payload,
            )
        else:
            plan = self.fallback_planner.create_plan(
                task_id=task_id,
                thread_id=thread_id,
                profile=profile,
                structure=structure,
                position_index=position_index,
                source="rule_fallback",
            )
        record_fallback_checkpoint(
            thread_id=thread_id,
            checkpoint_key="format_planning:completed",
            stage="planning",
            payload_summary={
                "source": plan.source,
                "action_count": plan.summary.get("action_count", len(plan.actions)),
                "manual_review_count": plan.summary.get("manual_review_count", 0),
            },
        )
        if output_path:
            plan.write_json(output_path)
        return plan

    def _run_llm_with_fallback(
        self,
        *,
        task_id: str,
        thread_id: str,
        profile: TemplateProfile,
        structure: ThesisStructure,
        position_index: DocumentPositionIndex,
        payload: dict[str, Any],
    ) -> FormatPlan:
        errors: list[str] = []
        for attempt in range(1, self.max_llm_attempts + 1):
            try:
                raw_plan = self.llm_client.invoke_json(system_prompt=SYSTEM_PROMPT, user_payload=payload)  # type: ignore[union-attr]
                plan = FormatPlan.from_dict(raw_plan)
                if attempt > 1:
                    plan = _with_agent_retry_metadata(plan, attempts=attempt, errors=errors)
                return plan
            except (FormatPlanValidationError, ValueError, TimeoutError, RuntimeError) as exc:
                errors.append(_safe_error_summary(exc, self.llm_client))
                record_fallback_checkpoint(
                    thread_id=thread_id,
                    checkpoint_key=f"format_planning:llm_attempt:{attempt}",
                    stage="planning",
                    payload_summary={
                        "attempt": attempt,
                        "status": "failed",
                        "error_type": exc.__class__.__name__,
                        "message": errors[-1],
                    },
                )

        fallback = self.fallback_planner.create_plan(
            task_id=task_id,
            thread_id=thread_id,
            profile=profile,
            structure=structure,
            position_index=position_index,
            source="rule_fallback_after_llm_error",
        )
        return _with_agent_retry_metadata(fallback, attempts=self.max_llm_attempts, errors=errors)


def build_sanitized_payload(
    profile: TemplateProfile,
    structure: ThesisStructure,
    position_index: DocumentPositionIndex,
    *,
    task_id: str,
    thread_id: str,
) -> dict[str, Any]:
    """Build the LLM payload without secrets, full thesis text, or OOXML."""

    style_candidates = {
        style_id: asdict(profile.styles[style_id])
        for style_id in sorted({value for value in profile.role_candidates.values() if value})
        if style_id in profile.styles
    }
    positions = []
    for position in position_index.positions:
        positions.append(
            {
                "position_id": position.position_id,
                "object_type": position.object_type,
                "detected_role": position.detected_role,
                "style_id": position.style_id,
                "risk_level": position.risk_level,
                "modifiable_fields": position.modifiable_fields,
                "user_location_label": position.user_location_label,
                "text_preview": position.text_preview,
                "full_text_hash": position.full_text_hash,
            }
        )
    return {
        "schema_version": 1,
        "prompt_version": PROMPT_VERSION,
        "task_id": task_id,
        "thread_id": thread_id,
        "template": {
            "role_candidates": profile.role_candidates,
            "candidate_styles": style_candidates,
            "page": asdict(profile.page),
        },
        "thesis": {
            "summary": structure.summary,
        },
        "position_index": {
            "summary": position_index.summary,
            "positions": positions,
        },
        "output_contract": {
            "no_ooxml": True,
            "no_raw_prompt": True,
            "actions_require_position_id": True,
        },
    }


def _with_agent_retry_metadata(plan: FormatPlan, *, attempts: int, errors: list[str]) -> FormatPlan:
    return FormatPlan(
        schema_version=plan.schema_version,
        prompt_version=plan.prompt_version,
        task_id=plan.task_id,
        thread_id=plan.thread_id,
        source=plan.source,
        actions=plan.actions,
        summary={
            **plan.summary,
            "llm_attempts": attempts,
            "llm_fallback_used": plan.source == "rule_fallback_after_llm_error",
        },
        warnings=[
            *plan.warnings,
            *([f"LLM 规划失败 {attempts} 次，已切换规则模式"] if plan.source == "rule_fallback_after_llm_error" else []),
        ],
        metadata={
            **plan.metadata,
            "llm_attempts": attempts,
            "llm_error_summaries": list(errors),
        },
    )


def _safe_error_summary(exc: Exception, llm_client: Any = None) -> str:
    text = str(exc).replace("\r", " ").replace("\n", " ").strip()
    text = redact_error_message(text, getattr(llm_client, "config", None))
    return text[:160] + ("…" if len(text) > 160 else "")
