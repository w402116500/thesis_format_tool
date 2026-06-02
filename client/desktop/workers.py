"""QThread workers for long-running desktop workflow actions."""

from __future__ import annotations

from dataclasses import dataclass, replace
from threading import Event

from PySide6.QtCore import QObject, Signal, Slot

from tools.app.models import CreateTaskRequest, WorkflowOptions, WorkflowProgressEvent, WorkflowResult
from tools.app.task_service import TaskService
from tools.core.human_review import ReviewDecision


@dataclass(frozen=True)
class WorkerError:
    title: str
    message: str
    error_type: str | None = None
    task_id: str | None = None


class WorkflowWorker(QObject):
    completed = Signal(object)
    failed = Signal(object)
    progress = Signal(str, int)
    progress_event = Signal(object)

    def __init__(self, service: TaskService, request: CreateTaskRequest, options: WorkflowOptions) -> None:
        super().__init__()
        self.service = service
        self.request = request
        self.options = options
        self._cancel_requested = Event()

    def cancel(self) -> None:
        self._cancel_requested.set()
        event = WorkflowProgressEvent(message="正在安全取消；当前安全点结束后会停止", progress=15, stage="failed", level="warning")
        self.progress_event.emit(event)
        self.progress.emit(event.message, event.progress)

    def _workflow_options(self) -> WorkflowOptions:
        existing_cancel_check = self.options.cancel_check
        existing_progress_callback = self.options.progress_callback

        def cancel_check() -> bool:
            return self._cancel_requested.is_set() or bool(existing_cancel_check and existing_cancel_check())

        def progress_callback(event: WorkflowProgressEvent) -> None:
            if existing_progress_callback is not None:
                existing_progress_callback(event)
            self.progress_event.emit(event)
            self.progress.emit(event.message, event.progress)

        return replace(self.options, cancel_check=cancel_check, progress_callback=progress_callback)

    @Slot()
    def run(self) -> None:
        event = WorkflowProgressEvent(message="正在执行完整格式处理流程", progress=15, stage="created")
        self.progress_event.emit(event)
        self.progress.emit(event.message, event.progress)
        try:
            result = self.service.run_workflow(self.request, self._workflow_options())
        except Exception as exc:  # pragma: no cover - exercised through GUI runtime
            self.failed.emit(WorkerError("处理失败", str(exc)))
            return
        if result.status.value == "failed":
            self.failed.emit(
                WorkerError(
                    "处理失败",
                    result.message,
                    error_type=str(result.summary.get("error_type") or ""),
                    task_id=result.task_id,
                )
            )
            return
        self.completed.emit(result)


class ReviewResumeWorker(QObject):
    completed = Signal(object)
    failed = Signal(object)
    progress = Signal(str, int)
    progress_event = Signal(object)

    def __init__(
        self,
        service: TaskService,
        task_id: str,
        decisions: list[ReviewDecision],
        options: WorkflowOptions,
    ) -> None:
        super().__init__()
        self.service = service
        self.task_id = task_id
        self.decisions = decisions
        self.options = options
        self._cancel_requested = Event()

    def cancel(self) -> None:
        self._cancel_requested.set()
        event = WorkflowProgressEvent(message="正在安全取消；当前安全点结束后会停止", progress=75, stage="failed", level="warning")
        self.progress_event.emit(event)
        self.progress.emit(event.message, event.progress)

    def _workflow_options(self) -> WorkflowOptions:
        existing_cancel_check = self.options.cancel_check
        existing_progress_callback = self.options.progress_callback

        def cancel_check() -> bool:
            return self._cancel_requested.is_set() or bool(existing_cancel_check and existing_cancel_check())

        def progress_callback(event: WorkflowProgressEvent) -> None:
            if existing_progress_callback is not None:
                existing_progress_callback(event)
            self.progress_event.emit(event)
            self.progress.emit(event.message, event.progress)

        return replace(self.options, cancel_check=cancel_check, progress_callback=progress_callback)

    @Slot()
    def run(self) -> None:
        event = WorkflowProgressEvent(message="正在根据人工评审继续处理", progress=75, stage="human_review")
        self.progress_event.emit(event)
        self.progress.emit(event.message, event.progress)
        try:
            result = self.service.resume_after_review(self.task_id, self.decisions, self._workflow_options())
        except Exception as exc:  # pragma: no cover - exercised through GUI runtime
            self.failed.emit(WorkerError("继续处理失败", str(exc)))
            return
        if result.status.value == "failed":
            self.failed.emit(
                WorkerError(
                    "继续处理失败",
                    result.message,
                    error_type=str(result.summary.get("error_type") or ""),
                    task_id=result.task_id,
                )
            )
            return
        self.completed.emit(result)
