"""Agent history helpers.

This module intentionally stores summaries only. Full prompts, API keys, and
paper text should not be persisted by default.
"""

from __future__ import annotations

from dataclasses import dataclass

from .repositories import AgentRunRepository


@dataclass(frozen=True)
class AgentHistoryEvent:
    task_id: str
    thread_id: str
    node_name: str
    status: str
    input_summary: str | None = None
    output_summary: str | None = None
    error_message: str | None = None


class AgentHistoryStore:
    def __init__(self, runs: AgentRunRepository) -> None:
        self.runs = runs

    def record(self, event: AgentHistoryEvent) -> str:
        return self.runs.add(
            task_id=event.task_id,
            thread_id=event.thread_id,
            node_name=event.node_name,
            status=event.status,
            input_summary=event.input_summary,
            output_summary=event.output_summary,
            error_message=event.error_message,
        )
