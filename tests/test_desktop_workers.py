from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtCore = pytest.importorskip("PySide6.QtCore")

from client.desktop.workers import WorkflowWorker
from tools.app.models import CreateTaskRequest, ErrorType, TaskStage, TaskStatus, WorkflowOptions, WorkflowProgressEvent, WorkflowResult


class _FailingService:
    def run_workflow(self, request: CreateTaskRequest, options: WorkflowOptions) -> WorkflowResult:
        return WorkflowResult(
            task_id="task-failed",
            status=TaskStatus.FAILED,
            stage=TaskStage.FAILED,
            formatted_docx=None,
            review_docx=None,
            report_json=None,
            report_html=None,
            message="处理失败，原文件未被覆盖",
            summary={"error_type": ErrorType.SYSTEM_ERROR.value},
        )


class _CancelAwareService:
    def __init__(self) -> None:
        self.cancel_seen = False

    def run_workflow(self, request: CreateTaskRequest, options: WorkflowOptions) -> WorkflowResult:
        self.cancel_seen = bool(options.cancel_check and options.cancel_check())
        return WorkflowResult(
            task_id="task-cancelled",
            status=TaskStatus.CANCELLED if self.cancel_seen else TaskStatus.COMPLETED,
            stage=TaskStage.FAILED if self.cancel_seen else TaskStage.COMPLETED,
            formatted_docx=None,
            review_docx=None,
            report_json=None,
            report_html=None,
            message="任务已取消，原文件未被覆盖" if self.cancel_seen else "完成",
            summary={"cancelled": self.cancel_seen},
        )


class _ProgressAwareService:
    def run_workflow(self, request: CreateTaskRequest, options: WorkflowOptions) -> WorkflowResult:
        assert options.progress_callback is not None
        options.progress_callback(
            WorkflowProgressEvent(
                message="正在登记 Phase111 产物",
                progress=92,
                stage=TaskStage.REPORTING.value,
            )
        )
        return WorkflowResult(
            task_id="task-progress",
            status=TaskStatus.COMPLETED,
            stage=TaskStage.COMPLETED,
            formatted_docx=None,
            review_docx=None,
            report_json=None,
            report_html=None,
            message="完成",
            summary={},
        )


def test_workflow_worker_routes_failed_workflow_result_to_failed_signal(tmp_path):
    worker = WorkflowWorker(
        _FailingService(),
        CreateTaskRequest(template_path=tmp_path / "template.docx", thesis_path=tmp_path / "thesis.docx", output_dir=tmp_path),
        WorkflowOptions(),
    )
    captured: list[object] = []
    completed: list[object] = []
    worker.failed.connect(captured.append, QtCore.Qt.ConnectionType.DirectConnection)
    worker.completed.connect(completed.append, QtCore.Qt.ConnectionType.DirectConnection)

    worker.run()

    assert completed == []
    assert len(captured) == 1
    error = captured[0]
    assert error.error_type == ErrorType.SYSTEM_ERROR.value
    assert error.task_id == "task-failed"


def test_workflow_worker_forwards_cooperative_cancel_token(tmp_path):
    service = _CancelAwareService()
    worker = WorkflowWorker(
        service,
        CreateTaskRequest(template_path=tmp_path / "template.docx", thesis_path=tmp_path / "thesis.docx", output_dir=tmp_path),
        WorkflowOptions(),
    )
    completed: list[object] = []
    failed: list[object] = []
    progress: list[tuple[str, int]] = []
    worker.completed.connect(completed.append, QtCore.Qt.ConnectionType.DirectConnection)
    worker.failed.connect(failed.append, QtCore.Qt.ConnectionType.DirectConnection)
    worker.progress.connect(lambda message, value: progress.append((message, value)), QtCore.Qt.ConnectionType.DirectConnection)

    worker.cancel()
    worker.run()

    assert failed == []
    assert service.cancel_seen is True
    assert completed and completed[0].status == TaskStatus.CANCELLED
    assert any("安全取消" in message for message, _value in progress)


def test_workflow_worker_forwards_progress_callback_events(tmp_path):
    worker = WorkflowWorker(
        _ProgressAwareService(),
        CreateTaskRequest(template_path=tmp_path / "template.docx", thesis_path=tmp_path / "thesis.docx", output_dir=tmp_path),
        WorkflowOptions(),
    )
    progress: list[tuple[str, int]] = []
    events: list[object] = []
    completed: list[object] = []
    worker.progress.connect(lambda message, value: progress.append((message, value)), QtCore.Qt.ConnectionType.DirectConnection)
    worker.progress_event.connect(events.append, QtCore.Qt.ConnectionType.DirectConnection)
    worker.completed.connect(completed.append, QtCore.Qt.ConnectionType.DirectConnection)

    worker.run()

    assert completed and completed[0].task_id == "task-progress"
    assert any(message == "正在登记 Phase111 产物" and value == 92 for message, value in progress)
    assert events and getattr(events[-1], "stage") == TaskStage.REPORTING.value
