from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tools.packaging.release_manifest import build_release_manifest
from tools.packaging.release_qa import run_release_qa, verify_release_files


def _make_fake_release_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist" / "ThesisFormatTool"
    dist.mkdir(parents=True)
    exe = dist / "ThesisFormatTool.exe"
    exe.write_bytes(b"fake exe for qa")
    smoke_log = tmp_path / "smoke-output.txt"
    smoke_log.write_text(
        "THESIS_FORMAT_TOOL_SMOKE_OK "
        + json.dumps(
            {
                "ok": True,
                "window_title": "论文格式检查与自动修订工具",
                "stack_count": 7,
                "project_root": r"C:\release\ThesisFormatTool\_internal",
                "data_dir": r"C:\Users\Alice\AppData\Local\ThesisFormatTool\data",
                "checks": ["docx_tool", "sqlite", "data_dir"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    build_release_manifest(
        dist_dir=dist,
        smoke_output_path=smoke_log,
        smoke_exit_code=0,
        git_commit="abc1234",
        git_dirty=False,
        git_status_count=0,
        cwd=tmp_path,
    )
    return dist


def test_verify_release_files_accepts_valid_manifest_and_checksum(tmp_path: Path) -> None:
    dist = _make_fake_release_dist(tmp_path)

    checks, manifest = verify_release_files(dist)

    assert manifest is not None
    assert all(check["ok"] for check in checks), checks


def test_verify_release_files_detects_tampered_exe(tmp_path: Path) -> None:
    dist = _make_fake_release_dist(tmp_path)
    (dist / "ThesisFormatTool.exe").write_bytes(b"tampered")

    checks, _ = verify_release_files(dist)

    failed = {check["name"] for check in checks if not check["ok"]}
    assert "manifest_exe_sha256" in failed
    assert "checksum_exe_sha256" in failed


def test_release_qa_copies_to_clean_dir_and_writes_report(tmp_path: Path) -> None:
    dist = _make_fake_release_dist(tmp_path)
    report_path = tmp_path / "qa-report.json"

    report = run_release_qa(
        source_dist=dist,
        work_dir=tmp_path / "qa-work",
        output_path=report_path,
        skip_clean_smoke=True,
    )

    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    clean_dist = Path(report["clean_dist"])
    assert report["status"] == "PASS"
    assert persisted["status"] == "PASS"
    assert clean_dist.is_dir()
    assert (clean_dist / "ThesisFormatTool.exe").is_file()
    assert persisted["clean_smoke"]["skipped"] is True


def test_release_qa_script_path_execution(tmp_path: Path) -> None:
    dist = _make_fake_release_dist(tmp_path)
    report_path = tmp_path / "qa-report.json"

    completed = subprocess.run(
        [
            sys.executable,
            "tools/packaging/release_qa.py",
            "--source-dist",
            str(dist),
            "--work-dir",
            str(tmp_path / "qa-work"),
            "--output",
            str(report_path),
            "--skip-clean-smoke",
        ],
        cwd=Path.cwd(),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert completed.returncode == 0, completed.stderr
    assert "RELEASE_QA_RESULT" in completed.stdout
    assert json.loads(report_path.read_text(encoding="utf-8"))["status"] == "PASS"
