from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from dataclasses import dataclass

from tests.fixtures.docx_factory import create_minimal_docx


def _run_cli(*args: str | Path, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "tools/cli.py", *[str(arg) for arg in args]],
        cwd=cwd or Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _json_from_marker(stdout: str, marker: str) -> dict:
    line = next(line for line in stdout.splitlines() if line.startswith(marker + " "))
    return json.loads(line[len(marker) + 1 :])


def test_cli_extract_analyze_index_plan_patch_verify_pipeline(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[
            ("第1章 绪论", "Normal"),
            ("1.1 研究背景", "Heading2"),
            ("这是正文段落。", "Normal"),
            ("图 1-1 系统结构", None),
        ],
    )
    profile = tmp_path / "profile.json"
    structure = tmp_path / "structure.json"
    positions = tmp_path / "positions.json"
    plan = tmp_path / "plan.json"
    approved_plan = tmp_path / "approved_plan.json"
    patch_set = tmp_path / "patch_set.json"
    report_json = tmp_path / "report.json"
    report_html = tmp_path / "report.html"

    completed = _run_cli("format-extract", "--template", template, "--out", profile)
    assert completed.returncode == 0, completed.stderr
    assert profile.exists()
    assert _json_from_marker(completed.stdout, "FORMAT_EXTRACT_OK")["style_count"] >= 1

    completed = _run_cli("format-analyze", "--input", thesis, "--out", structure)
    assert completed.returncode == 0, completed.stderr
    assert structure.exists()

    completed = _run_cli("format-index", "--structure", structure, "--out", positions, "--document-id", "cli-test")
    assert completed.returncode == 0, completed.stderr
    assert positions.exists()

    completed = _run_cli(
        "format-plan",
        "--profile",
        profile,
        "--structure",
        structure,
        "--positions",
        positions,
        "--out",
        plan,
        "--task-id",
        "cli-test",
    )
    assert completed.returncode == 0, completed.stderr
    assert plan.exists()

    completed = _run_cli("format-approve", "--plan", plan, "--positions", positions, "--out", approved_plan, "--accept-all")
    assert completed.returncode == 0, completed.stderr
    assert approved_plan.exists()
    approve_payload = _json_from_marker(completed.stdout, "FORMAT_APPROVE_OK")
    assert approve_payload["accepted"] == approve_payload["review_items"]

    completed = _run_cli("format-build-patches", "--plan", approved_plan, "--positions", positions, "--out", patch_set)
    assert completed.returncode == 0, completed.stderr
    assert patch_set.exists()
    patch_payload = _json_from_marker(completed.stdout, "FORMAT_PATCH_OK")
    assert patch_payload["record_count"] >= patch_payload["executable_patch_count"]

    completed = _run_cli(
        "format-verify",
        "--profile",
        profile,
        "--input",
        thesis,
        "--formatted",
        thesis,
        "--patch-set",
        patch_set,
        "--positions",
        positions,
        "--report-json",
        report_json,
        "--report-html",
        report_html,
    )
    assert completed.returncode == 0, completed.stderr
    assert report_json.exists()
    assert report_html.exists()
    verify_payload = _json_from_marker(completed.stdout, "FORMAT_VERIFY_OK")
    assert verify_payload["status"] in {"PASS", "WARNING"}
    report_text = report_json.read_text(encoding="utf-8")
    assert "api_key" not in report_text.lower()


def test_cli_format_scan_writes_global_format_inventory(tmp_path: Path) -> None:
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Heading1"), ("这是正文段落。", None)],
    )
    scan_json = tmp_path / "scan.json"

    completed = _run_cli("format-scan", "--input", thesis, "--out", scan_json)

    assert completed.returncode == 0, completed.stderr
    payload = _json_from_marker(completed.stdout, "FORMAT_SCAN_OK")
    assert payload["defined_style_count"] >= 2
    assert payload["used_style_count"] >= 2
    assert payload["paragraph_count"] >= 2
    data = json.loads(scan_json.read_text(encoding="utf-8"))
    assert data["schema_version"] == "global_format_scan.v1"
    assert data["used_styles"]["paragraph"]["Heading1"] == 1
    assert "这是正文段落" not in json.dumps(data, ensure_ascii=False)


def test_cli_workflow_check_creates_check_only_report(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Normal"), ("这是正文段落。", "Normal")],
    )

    completed = _run_cli(
        "workflow-check",
        "--template",
        template,
        "--input",
        thesis,
        "--output-dir",
        tmp_path / "out",
        "--db",
        tmp_path / "cli.sqlite",
    )

    assert completed.returncode == 0, completed.stderr
    payload = _json_from_marker(completed.stdout, "WORKFLOW_CHECK_OK")
    assert payload["status"] == "completed"
    assert payload["report_json"] and Path(payload["report_json"]).exists()
    assert payload["report_html"] and Path(payload["report_html"]).exists()
    assert payload["message"] == "格式检查完成"


def test_cli_workflow_check_phase110_runs_rebuild_and_latest_manifest(tmp_path: Path) -> None:
    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        paragraphs=[("摘  要", "Heading1"), ("第1章 绪论", "Heading1"), ("1.1 模板小节", "Heading2")],
    )
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Heading1"), ("1.1 研究背景", "Heading2"), ("这是正文段落。", "Normal")],
    )
    out = tmp_path / "phase110-out"

    completed = _run_cli(
        "workflow-check",
        "--phase110",
        "--no-pdf-gate",
        "--template",
        template,
        "--input",
        thesis,
        "--output-dir",
        out,
        "--db",
        tmp_path / "cli.sqlite",
    )

    assert completed.returncode == 0, completed.stderr
    payload = _json_from_marker(completed.stdout, "WORKFLOW_PHASE110_OK")
    assert payload["status"] == "completed"
    assert payload["formatted_docx"] and Path(payload["formatted_docx"]).exists()
    assert payload["phase110_acceptance_report"] and Path(payload["phase110_acceptance_report"]).exists()
    assert payload["delivery_manifest"] and Path(payload["delivery_manifest"]).exists()
    assert payload["latest_output_manifest"] == str(out / "latest-output.json")
    latest = json.loads((out / "latest-output.json").read_text(encoding="utf-8"))
    assert latest["schema_version"] == "workflow_delivery_manifest.v1"
    assert latest["mode"] == "phase110_template_skeleton"
    assert latest["outputs"]["formatted_docx"] == payload["formatted_docx"]


def test_cli_workflow_check_phase111_runs_rebuild_and_latest_manifest(tmp_path: Path, monkeypatch, capsys) -> None:
    from tools.cli import main

    template = create_minimal_docx(
        tmp_path / "template.docx",
        include_heading_styles=True,
        paragraphs=[("模板封面", None), ("摘  要", None), ("第1章 绪论", "Heading1")],
    )
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("摘  要", None), ("摘要。", "Normal"), ("第1章 绪论", "Heading1"), ("正文。", "Normal")],
    )
    out = tmp_path / "phase111-out"
    captured: dict[str, object] = {}

    @dataclass(frozen=True)
    class FakePhase111Result:
        status: str
        task_id: str
        output_dir: str
        summary: dict
        artifacts: dict

        def to_dict(self) -> dict:
            return {
                "status": self.status,
                "task_id": self.task_id,
                "output_dir": self.output_dir,
                "summary": self.summary,
                "artifacts": self.artifacts,
            }

    def fake_run_phase111_pipeline(**kwargs):
        captured.update(kwargs)
        task_dir = Path(kwargs["output_dir"]) / str(kwargs["task_id"])
        task_dir.mkdir(parents=True, exist_ok=True)
        formatted = task_dir / "formatted.docx"
        formatted.write_bytes(b"fake-formatted-docx")
        summary_path = task_dir / "phase111_pipeline_summary.json"
        structural_dir = task_dir / "render_rounds" / "round_1"
        visual_dir = structural_dir / "visual_qa"
        visual_dir.mkdir(parents=True)
        structural = structural_dir / "structural_qa.json"
        visual = visual_dir / "visual_qa.json"
        structural.write_text("{}", encoding="utf-8")
        visual.write_text("{}", encoding="utf-8")
        summary = {
            "status": "PASS",
            "package_validation_status": "PASS",
            "render_status": "PASS",
            "structural_qa_status": "PASS",
            "visual_qa_status": "PASS",
            "ai_mode": kwargs["ai_mode"],
            "cover_mapping_mode": kwargs["cover_mapping_mode"],
        }
        artifacts = {"formatted_docx": str(formatted), "structural_qa": str(structural), "visual_qa": str(visual)}
        result = FakePhase111Result("PASS", str(kwargs["task_id"]), str(task_dir), summary, artifacts)
        summary_path.write_text(json.dumps(result.to_dict(), ensure_ascii=False), encoding="utf-8")
        (Path(kwargs["output_dir"]) / "latest-output.json").write_text(
            json.dumps({**result.to_dict(), "pipeline_summary": str(summary_path)}, ensure_ascii=False),
            encoding="utf-8",
        )
        return result

    monkeypatch.setattr("tools.app.task_service.run_phase111_pipeline", fake_run_phase111_pipeline)

    code = main(
        [
            "workflow-check",
            "--phase111",
            "--phase111-no-pdf",
            "--phase111-no-visual-qa",
            "--phase111-no-vision-evidence",
            "--phase111-no-gemini-visual-qa",
            "--template",
            str(template),
            "--input",
            str(thesis),
            "--output-dir",
            str(out),
            "--db",
            str(tmp_path / "cli.sqlite"),
        ]
    )
    captured_stdout = capsys.readouterr().out

    assert code == 0
    payload = _json_from_marker(captured_stdout, "WORKFLOW_PHASE111_OK")
    assert payload["status"] == "completed"
    assert payload["formatted_docx"] and Path(payload["formatted_docx"]).exists()
    assert payload["phase111_pipeline_summary"] and Path(payload["phase111_pipeline_summary"]).exists()
    assert payload["phase111_latest_output"] == str(out / "latest-output.json")
    assert payload["delivery_manifest"] and Path(payload["delivery_manifest"]).exists()
    assert captured["ai_mode"] == "gemini"
    assert captured["cover_mapping_mode"] == "gemini"
    assert captured["collect_vision_evidence"] is False
    assert captured["gemini_visual_qa"] is False
    assert captured["visual_qa"] is False
    assert captured["export_pdf"] is False


def test_cli_workflow_rollback_regenerate_and_preview_commands(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(
        tmp_path / "thesis.docx",
        include_heading_styles=True,
        paragraphs=[("第1章 绪论", "Normal"), ("这是正文段落。", "Normal")],
    )
    db = tmp_path / "cli.sqlite"

    completed = _run_cli(
        "workflow-regenerate",
        "--task-id",
        "missing-task",
        "--db",
        db,
    )
    assert completed.returncode != 0

    completed = _run_cli(
        "workflow-check",
        "--template",
        template,
        "--input",
        thesis,
        "--output-dir",
        tmp_path / "out",
        "--db",
        db,
    )
    assert completed.returncode == 0, completed.stderr
    checked = _json_from_marker(completed.stdout, "WORKFLOW_CHECK_OK")

    completed = _run_cli(
        "workflow-regenerate",
        "--task-id",
        checked["task_id"],
        "--db",
        db,
        "--output-dir",
        tmp_path / "regen",
    )
    assert completed.returncode == 0, completed.stderr
    regenerated = _json_from_marker(completed.stdout, "WORKFLOW_REGENERATE_OK")
    assert regenerated["source_task_id"] == checked["task_id"]
    assert regenerated["new_task_id"] != checked["task_id"]
    assert regenerated["report_json"] and Path(regenerated["report_json"]).exists()

    completed = _run_cli("workflow-preview", "--task-id", regenerated["new_task_id"], "--db", db)
    assert completed.returncode == 0, completed.stderr
    preview_marker = "WORKFLOW_PREVIEW_OK" if "WORKFLOW_PREVIEW_OK" in completed.stdout else "WORKFLOW_PREVIEW_SKIPPED"
    assert preview_marker in completed.stdout
    preview = _json_from_marker(completed.stdout, preview_marker)
    assert preview["task_id"] == regenerated["new_task_id"]
    if preview_marker == "WORKFLOW_PREVIEW_OK":
        assert preview["skipped"] is False
        assert preview["pdf_path"] and Path(preview["pdf_path"]).exists()
    else:
        assert preview["skipped"] is True

    completed = _run_cli("workflow-rollback", "--task-id", regenerated["new_task_id"], "--db", db)
    assert completed.returncode == 0, completed.stderr
    rollback = _json_from_marker(completed.stdout, "WORKFLOW_ROLLBACK_OK")
    assert rollback["rollback_mode"] == "full_task"
    assert Path(rollback["rolled_back_docx"]).exists()
    assert rollback["comparison_md"] and Path(rollback["comparison_md"]).exists()


def test_cli_verify_rejects_unsupported_apply_result_schema(tmp_path: Path) -> None:
    template = create_minimal_docx(tmp_path / "template.docx", include_heading_styles=True)
    thesis = create_minimal_docx(tmp_path / "thesis.docx", include_heading_styles=True)
    profile = tmp_path / "profile.json"
    structure = tmp_path / "structure.json"
    positions = tmp_path / "positions.json"
    plan = tmp_path / "plan.json"
    patch_set = tmp_path / "patch_set.json"
    bad_apply = tmp_path / "bad_apply_result.json"

    assert _run_cli("format-extract", "--template", template, "--out", profile).returncode == 0
    assert _run_cli("format-analyze", "--input", thesis, "--out", structure).returncode == 0
    assert _run_cli("format-index", "--structure", structure, "--out", positions, "--document-id", "schema-cli").returncode == 0
    assert _run_cli(
        "format-plan",
        "--profile",
        profile,
        "--structure",
        structure,
        "--positions",
        positions,
        "--out",
        plan,
        "--task-id",
        "schema-cli",
    ).returncode == 0
    assert _run_cli("format-build-patches", "--plan", plan, "--positions", positions, "--out", patch_set).returncode == 0
    bad_apply.write_text(
        '{"schema_version": 999, "input_path": "in.docx", "output_path": "out.docx", "patch_results": []}',
        encoding="utf-8",
    )

    completed = _run_cli(
        "format-verify",
        "--profile",
        profile,
        "--input",
        thesis,
        "--formatted",
        thesis,
        "--patch-set",
        patch_set,
        "--positions",
        positions,
        "--apply-result",
        bad_apply,
    )

    assert completed.returncode != 0
    assert "schema_version" in completed.stderr


def test_cli_script_help_lists_internal_commands() -> None:
    completed = _run_cli("--help")

    assert completed.returncode == 0
    assert "workflow-check" in completed.stdout
    assert "format-extract" in completed.stdout
    assert "format-approve" in completed.stdout
    assert "workflow-rollback" in completed.stdout
    assert "workflow-regenerate" in completed.stdout
    assert "workflow-preview" in completed.stdout
    assert "ooxml-validate" in completed.stdout
