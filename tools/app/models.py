"""Application-level data models."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


class TaskStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    WAITING_REVIEW = "waiting_review"
    APPLYING = "applying"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskStage(StrEnum):
    CREATED = "created"
    PROFILING_TEMPLATE = "profiling_template"
    ANALYZING_THESIS = "analyzing_thesis"
    INDEXING_POSITIONS = "indexing_positions"
    PLANNING = "planning"
    HUMAN_REVIEW = "human_review"
    APPLYING = "applying"
    VERIFYING = "verifying"
    REPORTING = "reporting"
    COMPLETED = "completed"
    FAILED = "failed"


class ErrorType(StrEnum):
    USER_ACTION_REQUIRED = "USER_ACTION_REQUIRED"
    RETRYABLE_ERROR = "RETRYABLE_ERROR"
    BLOCKING_ERROR = "BLOCKING_ERROR"
    SYSTEM_ERROR = "SYSTEM_ERROR"
    MODEL_ERROR = "MODEL_ERROR"
    DOCX_CORRUPTION_RISK = "DOCX_CORRUPTION_RISK"


class ReviewDecisionType(StrEnum):
    ACCEPT = "accept"
    CHANGE = "change"
    SKIP = "skip"
    BLOCK = "block"
    APPLY_SIMILAR = "apply_similar"


@dataclass(frozen=True)
class CreateTaskRequest:
    template_path: Path
    thesis_path: Path
    output_dir: Path


@dataclass(frozen=True)
class TaskState:
    task_id: str
    status: TaskStatus
    stage: TaskStage
    progress: int
    message: str
    outputs: dict[str, str | None] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkflowProgressEvent:
    message: str
    progress: int
    stage: str | None = None
    level: str = "info"
    detail: str | None = None
    artifact_path: str | None = None
    timestamp: str | None = None


@dataclass(frozen=True)
class HistoryTaskSummary:
    task_id: str
    status: str
    stage: str
    progress: int
    updated_at: str
    template_name: str | None
    thesis_name: str | None
    output_dir: str | None


@dataclass(frozen=True)
class TemplateSummary:
    template_id: str
    template_name: str
    file_path: str
    file_hash: str | None
    last_used_at: str | None
    created_at: str


@dataclass(frozen=True)
class DiagnosticSummary:
    diagnostic_id: str
    task_id: str | None
    file_path: str
    redacted: bool
    created_at: str
    file_exists: bool
    file_size: int | None


@dataclass(frozen=True)
class ProviderCapabilitySummary:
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
    error_message: str | None = None


@dataclass(frozen=True)
class ProviderCapabilityState:
    checked_at: str
    overall_status: str
    overall_message: str
    capabilities: list[ProviderCapabilitySummary] = field(default_factory=list)


@dataclass(frozen=True)
class DiagnosticCleanupResult:
    records_deleted: int
    files_deleted: int
    files_missing: int
    files_failed: int


@dataclass(frozen=True)
class CacheCleanupResult:
    roots_scanned: int
    files_deleted: int
    dirs_deleted: int
    bytes_deleted: int
    failures: int


@dataclass(frozen=True)
class PositionChangeSummary:
    position_id: str
    location: str
    object_type: str
    detected_role: str | None
    risk_level: str | None
    operation: str | None
    field: str | None
    before: dict[str, object]
    after: dict[str, object]
    review_decision: str | None
    apply_status: str | None
    reason: str | None
    text_preview: str | None = None
    source: str | None = None


@dataclass(frozen=True)
class PositionEditRequestResult:
    edit_request_id: str
    task_id: str
    position_id: str
    status: str
    plan_json_path: str
    requires_review: bool
    summary: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class PositionEditRunResult:
    edit_run_id: str
    edit_plan_id: str
    edit_request_id: str
    task_id: str
    position_id: str
    status: str
    output_docx: str | None
    apply_result_json: str | None
    summary: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class RollbackResult:
    task_id: str
    rolled_back_docx: str
    rollback_mode: str
    reverted_patches: int
    report_json: str | None = None
    report_html: str | None = None
    comparison_md: str | None = None
    message: str = "回滚文件已生成，原文件和格式化结果均未被覆盖"
    summary: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class RegenerateResult:
    source_task_id: str
    new_task_id: str
    formatted_docx: str | None
    report_json: str | None
    report_html: str | None
    message: str
    summary: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class PreviewResult:
    task_id: str
    source_docx: str
    pdf_path: str | None
    ok: bool
    skipped: bool
    message: str
    summary: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ReviewCard:
    review_id: str
    index: int
    total: int
    position: str
    text_preview: str | None
    suggested_action: str
    reason: str
    risk_level: str
    choices: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ReviewQueueState:
    task_id: str
    total: int
    pending: int
    accepted: int
    changed: int
    skipped: int
    blocked: int
    cards: list[ReviewCard] = field(default_factory=list)


@dataclass(frozen=True)
class WorkflowOptions:
    auto_fix: bool = True
    check_only: bool = False
    review_docx: bool = False
    refresh_fields: bool = False
    require_review: bool = False
    use_llm: bool = False
    run_ooxml_validation: bool = False
    template_first_rebuild: bool = False
    phase111_rebuild: bool = False
    phase111_ai_mode: str = "gemini"
    phase111_cover_mapping_mode: str = "gemini"
    phase111_collect_vision_evidence: bool = True
    phase111_render_extraction_pages: bool = True
    phase111_gemini_visual_qa: bool = True
    phase111_max_repair_rounds: int = 2
    phase111_prefer_word_pdf: bool = True
    phase111_export_pdf: bool = True
    phase110_rebuild: bool = False
    phase110_pdf_gate: bool = True
    phase110_prefer_word_pdf: bool = True
    phase110_body_font_size_half_points: int | None = 28
    visual_qa: bool = False
    visual_qa_require_review: bool = True
    cancel_check: Callable[[], bool] | None = field(default=None, repr=False, compare=False)
    progress_callback: Callable[[WorkflowProgressEvent], None] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class WorkflowResult:
    task_id: str
    status: TaskStatus
    stage: TaskStage
    formatted_docx: str | None
    review_docx: str | None
    report_json: str | None
    report_html: str | None
    message: str
    summary: dict[str, object] = field(default_factory=dict)
