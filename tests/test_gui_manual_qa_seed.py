from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

from tools.qa.gui_manual_qa_seed import GuiManualQaSeedOptions, create_gui_manual_qa_seed


def test_gui_manual_qa_seed_creates_samples_checklist_and_redacted_manifest(tmp_path: Path) -> None:
    output_dir = tmp_path / "gui-seed"
    checklist = tmp_path / "manual-release-qa-checklist.md"

    manifest = create_gui_manual_qa_seed(
        GuiManualQaSeedOptions(
            output_dir=output_dir,
            checklist_path=checklist,
            app_path="dist/ThesisFormatTool/ThesisFormatTool.exe",
            tester_name="QA",
            release_qa_report=None,
            manifest_path=None,
        )
    )

    manifest_path = output_dir / "manifest.json"
    readme_path = output_dir / "README.md"
    assert manifest_path.exists()
    assert readme_path.exists()
    assert checklist.exists()
    assert manifest["schema_version"] == 1
    assert set(manifest["samples"]) == {
        "template",
        "auto_fix_thesis",
        "review_thesis",
        "check_only_thesis",
        "corrupted_thesis",
    }
    for sample in manifest["samples"].values():
        sample_path = output_dir / sample["relative_path"]
        assert sample_path.exists()
        assert sample["size_bytes"] == sample_path.stat().st_size
        assert len(sample["sha256"]) == 64

    checklist_text = checklist.read_text(encoding="utf-8")
    assert "继续最近待评审任务" in checklist_text
    assert "页面预览/PDF" in checklist_text
    assert "应用到类似项" in checklist_text
    assert "诊断包说明不包含 API Key" in checklist_text

    readme = readme_path.read_text(encoding="utf-8")
    assert "人工评审样例" in readme
    assert "thesis-needs-review.docx" in readme
    assert "不复制 API Key" in readme

    manifest_text = json.dumps(json.loads(manifest_path.read_text(encoding="utf-8")), ensure_ascii=False).lower()
    assert "api_key" not in manifest_text
    assert "chat_model_api_key" not in manifest_text
    assert "<w:" not in manifest_text
    assert "</w:" not in manifest_text
    assert "prompt" not in manifest_text
    assert "raw package xml" in manifest_text
    assert "这是第" not in manifest_text


def test_gui_manual_qa_seed_docx_files_are_valid_and_corrupted_file_is_invalid(tmp_path: Path) -> None:
    output_dir = tmp_path / "seed"
    manifest = create_gui_manual_qa_seed(
        GuiManualQaSeedOptions(
            output_dir=output_dir,
            checklist_path=tmp_path / "manual.md",
            release_qa_report=None,
            manifest_path=None,
        )
    )

    for key in ["template", "auto_fix_thesis", "review_thesis", "check_only_thesis"]:
        path = output_dir / manifest["samples"][key]["relative_path"]
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
        assert "word/document.xml" in names
        assert "word/styles.xml" in names

    corrupted = output_dir / manifest["samples"]["corrupted_thesis"]["relative_path"]
    assert not zipfile.is_zipfile(corrupted)


def test_gui_manual_qa_seed_script_path_execution(tmp_path: Path) -> None:
    output_dir = tmp_path / "script-seed"
    checklist = tmp_path / "script-manual.md"

    completed = subprocess.run(
        [
            sys.executable,
            "tools/qa/gui_manual_qa_seed.py",
            "--output-dir",
            str(output_dir),
            "--checklist",
            str(checklist),
            "--app-path",
            "dist/ThesisFormatTool/ThesisFormatTool.exe",
            "--tester-name",
            "QA",
            "--gui-seed-smoke-report",
            str(tmp_path / "missing-smoke.json"),
            "--docx-corpus-qa-report",
            str(tmp_path / "missing-corpus.json"),
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert completed.returncode == 0, completed.stderr
    assert "GUI_MANUAL_QA_SEED_OK" in completed.stdout
    assert (output_dir / "manifest.json").exists()
    assert (output_dir / "samples" / "school-template.docx").exists()
    checklist_text = checklist.read_text(encoding="utf-8")
    assert "继续最近待评审任务" in checklist_text
    assert "GUI seed workflow smoke" in checklist_text
    assert "local DOCX corpus QA" in checklist_text


def test_gui_manual_qa_seed_release_docs_include_seed_command() -> None:
    docs = Path("docs/packaging_windows.md").read_text(encoding="utf-8")
    assert "tools/qa/gui_manual_qa_seed.py" in docs
    assert "--gui-seed-smoke-report build/gui-manual-qa-smoke-report.json" in docs
    assert "--phase110-latest-output build/phase110-release-real/latest-output.json" in docs
    assert "build/gui-manual-qa/samples/" in docs
    assert "不替代用户批准的真实 DOCX 语料 QA" in docs
