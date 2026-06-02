from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tools.qa.gui_manual_qa_seed_smoke import GuiManualQaSeedSmokeOptions, run_gui_manual_qa_seed_smoke


def test_gui_manual_qa_seed_smoke_runs_expected_workflow_paths(tmp_path: Path) -> None:
    report_path = tmp_path / "smoke-report.json"

    report = run_gui_manual_qa_seed_smoke(
        GuiManualQaSeedSmokeOptions(
            seed_dir=tmp_path / "seed",
            output_dir=tmp_path / "workflow-out",
            report_path=report_path,
        )
    )

    assert report_path.exists()
    assert json.loads(report_path.read_text(encoding="utf-8")) == report
    assert report["status"] == "PASS"
    assert report["summary"] == {"case_count": 5, "passed": 5, "failed": 0, "failed_cases": []}
    cases = {case["name"]: case for case in report["cases"]}
    assert set(cases) == {"check_only", "auto_fix", "review_resume", "cancelled_workflow", "corrupted_docx"}

    check_only = cases["check_only"]
    assert check_only["checks"]["completed"] is True
    assert check_only["checks"]["mode_check_only"] is True
    assert check_only["checks"]["no_formatted_docx"] is True
    assert check_only["checks"]["report_html_exists"] is True

    auto_fix = cases["auto_fix"]
    assert auto_fix["checks"]["formatted_docx_exists"] is True
    assert auto_fix["checks"]["review_docx_exists"] is True
    assert auto_fix["checks"]["comparison_privacy_notice"] is True
    assert auto_fix["checks"]["applied_changes_recorded"] is True
    assert auto_fix["checks"]["position_changes_recorded"] is True
    assert auto_fix["checks"]["position_summary_exists"] is True
    assert auto_fix["checks"]["position_summary_privacy_notice"] is True
    assert auto_fix["checks"]["position_summary_has_rows"] is True
    assert auto_fix["checks"]["position_summary_no_ooxml"] is True
    assert auto_fix["outputs"]["position_summary_md"].endswith("position-summary.md")
    assert auto_fix["counts"]["position_change_count"] > 0

    review_resume = cases["review_resume"]
    assert review_resume["checks"]["paused_for_review"] is True
    assert review_resume["checks"]["latest_waiting_review_found"] is True
    assert review_resume["checks"]["resumed_completed"] is True
    assert review_resume["checks"]["apply_similar_recorded"] is True
    assert review_resume["counts"]["queue_total"] > 0

    cancelled = cases["cancelled_workflow"]
    assert cancelled["checks"]["cancelled"] is True
    assert cancelled["checks"]["original_preserved"] is True
    assert cancelled["checks"]["no_deliverable_outputs"] is True
    assert cancelled["checks"]["message_mentions_cancelled"] is True
    assert cancelled["checks"]["cancel_check_called"] is True

    corrupted = cases["corrupted_docx"]
    assert corrupted["checks"]["failed_as_expected"] is True
    assert corrupted["checks"]["docx_corruption_error"] is True
    assert corrupted["checks"]["original_preserved"] is True
    assert corrupted["checks"]["no_outputs"] is True

    report_text = json.dumps(report, ensure_ascii=False).lower()
    assert "chat_model_api_key" not in report_text
    assert "secret-value" not in report_text
    assert "<w:" not in report_text
    assert "</w:" not in report_text


def test_gui_manual_qa_seed_smoke_can_use_existing_seed(tmp_path: Path) -> None:
    first = run_gui_manual_qa_seed_smoke(
        GuiManualQaSeedSmokeOptions(
            seed_dir=tmp_path / "seed",
            output_dir=tmp_path / "first-out",
            report_path=tmp_path / "first.json",
            create_seed=True,
        )
    )
    second = run_gui_manual_qa_seed_smoke(
        GuiManualQaSeedSmokeOptions(
            seed_dir=tmp_path / "seed",
            output_dir=tmp_path / "second-out",
            report_path=tmp_path / "second.json",
            create_seed=False,
        )
    )

    assert first["status"] == "PASS"
    assert second["status"] == "PASS"
    assert second["summary"]["case_count"] == 5


def test_gui_manual_qa_seed_smoke_script_path_execution(tmp_path: Path) -> None:
    report = tmp_path / "script-report.json"

    completed = subprocess.run(
        [
            sys.executable,
            "tools/qa/gui_manual_qa_seed_smoke.py",
            "--seed-dir",
            str(tmp_path / "seed"),
            "--output-dir",
            str(tmp_path / "out"),
            "--report",
            str(report),
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert completed.returncode == 0, completed.stderr
    assert "GUI_MANUAL_QA_SEED_SMOKE_RESULT" in completed.stdout
    loaded = json.loads(report.read_text(encoding="utf-8"))
    assert loaded["status"] == "PASS"
    assert loaded["summary"]["case_count"] == 5


def test_release_docs_include_gui_seed_smoke_command() -> None:
    docs = Path("docs/packaging_windows.md").read_text(encoding="utf-8")
    assert "tools/qa/gui_manual_qa_seed_smoke.py" in docs
    assert "gui-manual-qa-smoke-report.json" in docs
    assert "通过后仍需人工在可见 GUI 中按清单确认" in docs
    assert "协作式取消" in docs
    assert "位置摘要导出" in docs
