import json
from pathlib import Path
import zipfile

from tests.fixtures.docx_factory import create_minimal_docx
from tools.app.models import CreateTaskRequest, TaskStatus, WorkflowOptions
from tools.app.task_service import TaskService
from tools.core.human_review import DECISION_APPLY_SIMILAR, ReviewDecision
from tools.db.database import initialize_database
from tools.db.repositories import sha256_file
from tools.windows.word_fields import WordRefreshResult


def _sample_files(tmp_path: Path):
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Normal"),
            ("1.1 研究背景", "Heading2"),
            ("这是正文段落。", "Normal"),
            ("图 1-1 系统结构", None),
            ("参考文献", None),
            ("[1] 张三. 示例文献.", None),
        ],
    )
    return template, thesis, tmp_path / "out"


def test_run_workflow_completes_and_returns_user_outputs(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.formatted_docx is not None and Path(result.formatted_docx).exists()
    assert result.report_json is not None and Path(result.report_json).exists()
    assert result.report_html is not None and Path(result.report_html).exists()
    assert (out / result.task_id / "comparison.md").exists()
    assert "格式处理完成" in result.message
    snapshot = service.get_workflow_snapshot(result.task_id)
    assert snapshot is not None
    assert snapshot["task"]["task_id"] == result.task_id
    assert snapshot["position_summary"]["total"] >= 1
    assert snapshot["patch_summary"]["total"] >= 1
    assert snapshot["position_changes"]
    assert snapshot["reports"][0]["summary_json"]["status"] in {"PASS", "WARNING"}
    changes = service.list_position_changes(result.task_id)
    assert changes
    assert any(change.operation == "apply_style" for change in changes)
    assert all(change.location for change in changes)
    assert all("<w:" not in (change.text_preview or "") for change in changes)
    position_summary = Path(service.write_position_summary_markdown(result.task_id))
    position_summary_text = position_summary.read_text(encoding="utf-8")
    assert "结构化位置修改摘要" in position_summary_text
    assert "API Key" in position_summary_text
    assert "<w:" not in position_summary_text
    assert "完整 Prompt" in position_summary_text
    with db.connection() as conn:
        report_count = conn.execute("SELECT COUNT(*) FROM reports WHERE task_id = ?", (result.task_id,)).fetchone()[0]
        task = conn.execute("SELECT status, stage, progress FROM tasks WHERE task_id = ?", (result.task_id,)).fetchone()
    assert report_count == 1
    assert task["status"] == "completed"
    assert task["stage"] == "completed"
    assert task["progress"] == 100


def test_run_workflow_can_generate_review_docx(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, review_docx=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.review_docx is not None and Path(result.review_docx).exists()
    assert result.summary["review_comment_count"] == result.summary["applied_count"]
    with zipfile.ZipFile(result.review_docx) as zf:
        assert "word/comments.xml" in zf.namelist()
    with db.connection() as conn:
        review_docs = conn.execute(
            "SELECT COUNT(*) FROM documents WHERE task_id = ? AND kind = 'review'",
            (result.task_id,),
        ).fetchone()[0]
    assert review_docs == 1


def test_run_workflow_can_pause_for_manual_review(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.WAITING_REVIEW
    assert result.formatted_docx is None
    assert result.summary["review_required"] >= 1
    with db.connection() as conn:
        review_count = conn.execute("SELECT COUNT(*) FROM review_items WHERE task_id = ?", (result.task_id,)).fetchone()[0]
        task = conn.execute("SELECT status, stage FROM tasks WHERE task_id = ?", (result.task_id,)).fetchone()
    assert review_count == result.summary["review_required"]
    assert task["status"] == "waiting_review"
    assert task["stage"] == "human_review"


def test_service_finds_latest_waiting_review_task(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    completed = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    paused = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=True, run_ooxml_validation=False),
    )

    latest = service.find_latest_waiting_review_task()

    assert completed.status == TaskStatus.COMPLETED
    assert paused.status == TaskStatus.WAITING_REVIEW
    assert latest is not None
    assert latest.task_id == paused.task_id


def test_resume_after_manual_review_completes_workflow(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)
    paused = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=True, run_ooxml_validation=False),
    )
    review_state = service.get_review_queue_state_for_task(paused.task_id)
    decisions = [ReviewDecision(review_id=card.review_id, decision="accept") for card in review_state.cards]

    result = service.resume_after_review(
        paused.task_id,
        decisions,
        WorkflowOptions(require_review=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.formatted_docx is not None and Path(result.formatted_docx).exists()
    assert result.report_html is not None and Path(result.report_html).exists()
    with db.connection() as conn:
        summary = conn.execute(
            "SELECT COUNT(*) FROM review_items WHERE task_id = ? AND user_decision = 'accept'",
            (paused.task_id,),
        ).fetchone()[0]
    assert summary == review_state.total


def test_resume_after_manual_review_persists_apply_to_similar(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template = create_minimal_docx(tmp_path / "template-similar.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis-similar.docx",
        include_heading_styles=True,
        paragraphs=[("1.1 研究背景", None), ("1.2 研究意义", None)],
    )
    out = tmp_path / "out-similar"
    paused = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=True, run_ooxml_validation=False),
    )
    review_state = service.get_review_queue_state_for_task(paused.task_id)
    assert review_state.total == 2

    result = service.resume_after_review(
        paused.task_id,
        [ReviewDecision(review_id=review_state.cards[0].review_id, decision=DECISION_APPLY_SIMILAR)],
        WorkflowOptions(require_review=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    snapshot = service.get_workflow_snapshot(paused.task_id)
    assert snapshot is not None
    assert snapshot["review_summary"]["accept"] == 2
    assert snapshot["review_summary"]["apply_similar"] == 2
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT user_decision FROM review_items WHERE task_id = ? ORDER BY review_id",
            (paused.task_id,),
        ).fetchall()
    assert [row["user_decision"] for row in rows] == ["apply_similar", "apply_similar"]
    report = json.loads(Path(result.report_json).read_text(encoding="utf-8"))
    assert all(item["review_decision"] == "应用到类似项" for item in report["summary"]["review_records"])


def test_check_only_workflow_does_not_write_formatted_docx(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, check_only=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.formatted_docx is None
    assert result.report_html is not None and Path(result.report_html).exists()
    assert (out / result.task_id / "comparison.md").exists()
    assert not (out / result.task_id / "formatted.docx").exists()
    assert "格式检查完成" in result.message


def test_rollback_task_generates_full_rollback_docx_without_overwriting_outputs(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)
    original_hash = sha256_file(thesis)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    formatted = Path(result.formatted_docx)
    formatted_hash = sha256_file(formatted)

    rollback = service.rollback_task(result.task_id)

    rollback_path = Path(rollback.rolled_back_docx)
    assert rollback.rollback_mode == "full_task"
    assert rollback.reverted_patches >= 1
    assert rollback_path.exists()
    assert rollback_path.name == "rollback-all.docx"
    assert Path(result.formatted_docx).exists()
    assert sha256_file(thesis) == original_hash
    assert sha256_file(formatted) == formatted_hash
    assert rollback.summary["original_file_preserved"] is True
    assert rollback.summary["formatted_file_preserved"] is True
    assert rollback.report_json is not None and Path(rollback.report_json).exists()
    assert rollback.comparison_md is not None and Path(rollback.comparison_md).exists()
    with db.connection() as conn:
        rollback_docs = conn.execute(
            "SELECT COUNT(*) FROM documents WHERE task_id = ? AND kind = 'rollback'",
            (result.task_id,),
        ).fetchone()[0]
    assert rollback_docs == 1


def test_rollback_task_can_revert_single_patch(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    patch_set = json.loads((out / result.task_id / "patch_set.json").read_text(encoding="utf-8"))
    first_patch = next(patch for patch in patch_set["patches"] if patch["operation"] == "apply_style")

    rollback = service.rollback_task(result.task_id, action_id=first_patch["action_id"], report=False)

    assert rollback.rollback_mode == "single_patch"
    assert rollback.reverted_patches == 1
    assert Path(rollback.rolled_back_docx).exists()
    assert first_patch["action_id"] in Path(rollback.rolled_back_docx).name
    apply_result = json.loads(Path(rollback.rolled_back_docx).with_suffix(".apply_result.json").read_text(encoding="utf-8"))
    assert apply_result["summary"]["applied"] == 1


def test_regenerate_from_history_creates_new_task_and_outputs(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )
    regenerated = service.regenerate_from_history(
        result.task_id,
        output_dir=tmp_path / "regenerated",
        options=WorkflowOptions(require_review=False, run_ooxml_validation=False),
    )

    assert regenerated.source_task_id == result.task_id
    assert regenerated.new_task_id != result.task_id
    assert regenerated.formatted_docx is not None and Path(regenerated.formatted_docx).exists()
    assert regenerated.report_json is not None and Path(regenerated.report_json).exists()
    assert regenerated.summary["regenerated_from_task_id"] == result.task_id
    assert service.get_task_state(result.task_id).status == TaskStatus.COMPLETED
    assert service.get_task_state(regenerated.new_task_id).status == TaskStatus.COMPLETED


def test_run_workflow_records_optional_word_refresh_summary(tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)
    original_hash = sha256_file(thesis)
    calls: list[Path] = []

    def fake_refresh(path, *, enabled=True):
        calls.append(Path(path))
        return WordRefreshResult(
            ok=True,
            skipped=False,
            target_path=str(path),
            message="测试刷新完成",
            returncode=0,
            updated_fields=2,
        )

    monkeypatch.setattr("tools.app.task_service.refresh_docx_fields", fake_refresh)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, refresh_fields=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.formatted_docx is not None
    assert calls == [Path(result.formatted_docx)]
    assert sha256_file(thesis) == original_hash
    assert result.summary["word_field_refresh"]["ok"] is True
    assert result.summary["word_field_refresh"]["updated_fields"] == 2
    apply_result = json.loads((out / result.task_id / "apply_result.json").read_text(encoding="utf-8"))
    report = json.loads(Path(result.report_json).read_text(encoding="utf-8"))
    assert apply_result["summary"]["word_field_refresh"]["message"] == "测试刷新完成"
    assert report["summary"]["word_field_refresh"]["ok"] is True


def test_check_only_word_refresh_option_is_reported_as_skipped(tmp_path: Path):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, check_only=True, refresh_fields=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.formatted_docx is None
    assert result.summary["word_field_refresh"]["skipped"] is True
    assert result.summary["word_field_refresh"]["error_type"] == "CHECK_ONLY"


def test_word_refresh_exception_does_not_fail_workflow(tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)

    def broken_refresh(path, *, enabled=True):
        raise RuntimeError("simulated refresh failure")

    monkeypatch.setattr("tools.app.task_service.refresh_docx_fields", broken_refresh)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, refresh_fields=True, run_ooxml_validation=False),
    )

    assert result.status == TaskStatus.COMPLETED
    assert result.summary["word_field_refresh"]["skipped"] is True
    assert result.summary["word_field_refresh"]["error_type"] == "RuntimeError"


def test_blocking_verification_marks_output_not_deliverable(tmp_path: Path, monkeypatch):
    db = initialize_database(tmp_path / "app.sqlite")
    service = TaskService(db=db)
    template, thesis, out = _sample_files(tmp_path)
    original_hash = sha256_file(thesis)

    def always_invalid(self, target, *, original_docx=None, auto_repair=False, verbose=False):
        return type(
            "ValidationResult",
            (),
            {
                "ok": False,
                "returncode": 2,
                "message": "simulated invalid output",
                "target": str(target),
            },
        )()

    monkeypatch.setattr("tools.core.format_verifier.OoxmlPackage.validate", always_invalid)

    result = service.run_workflow(
        CreateTaskRequest(template_path=template, thesis_path=thesis, output_dir=out),
        WorkflowOptions(require_review=False, run_ooxml_validation=True),
    )

    assert result.status == TaskStatus.FAILED
    assert result.formatted_docx is not None and Path(result.formatted_docx).exists()
    assert sha256_file(thesis) == original_hash
    assert result.summary["deliverable"] is False
    assert result.summary["delivery_status"] == "not_deliverable"
    assert "不可交付" in result.summary["delivery_message"]
    report = json.loads(Path(result.report_json).read_text(encoding="utf-8"))
    comparison = (out / result.task_id / "comparison.md").read_text(encoding="utf-8")
    assert report["summary"]["deliverable"] is False
    assert "不可交付" in comparison
