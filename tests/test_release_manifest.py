from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from tools.packaging.release_manifest import build_release_manifest, parse_smoke_payload


def test_parse_smoke_payload_extracts_packaged_marker() -> None:
    payload = {"ok": True, "stack_count": 7, "checks": ["docx_tool", "sqlite"]}
    text = "noise\nTHESIS_FORMAT_TOOL_SMOKE_OK " + json.dumps(payload, ensure_ascii=False) + "\n"

    assert parse_smoke_payload(text) == payload


def test_release_manifest_writes_checksum_and_sanitizes_smoke_paths(tmp_path: Path) -> None:
    dist = tmp_path / "dist" / "ThesisFormatTool"
    dist.mkdir(parents=True)
    exe = dist / "ThesisFormatTool.exe"
    exe.write_bytes(b"fake packaged executable")

    smoke_payload = {
        "ok": True,
        "window_title": "论文格式助手",
        "stack_count": 7,
        "project_root": r"C:\Users\Alice\project\dist\ThesisFormatTool\_internal",
        "data_dir": r"C:\Users\Alice\AppData\Local\ThesisFormatTool\data",
        "checks": ["docx_tool", "sqlite", "data_dir"],
    }
    smoke_log = tmp_path / "smoke-output.txt"
    smoke_log.write_text(
        "before\nTHESIS_FORMAT_TOOL_SMOKE_OK "
        + json.dumps(smoke_payload, ensure_ascii=False)
        + "\nafter\n",
        encoding="utf-8",
    )

    manifest = build_release_manifest(
        dist_dir=dist,
        smoke_output_path=smoke_log,
        smoke_exit_code=0,
        git_commit="abc1234",
        git_dirty=False,
        git_status_count=0,
        cwd=tmp_path,
    )

    expected_hash = hashlib.sha256(b"fake packaged executable").hexdigest()
    manifest_path = dist / "release-manifest.json"
    checksums_path = dist / "SHA256SUMS.txt"
    persisted = json.loads(manifest_path.read_text(encoding="utf-8"))
    persisted_text = json.dumps(persisted, ensure_ascii=False)

    assert manifest["schema_version"] == 1
    assert persisted["executable"]["sha256"] == expected_hash
    assert persisted["executable"]["path"] == "ThesisFormatTool.exe"
    assert persisted["smoke"]["payload_found"] is True
    assert persisted["smoke"]["ok"] is True
    assert persisted["smoke"]["project_root_mode"] == "expected"
    assert persisted["smoke"]["data_dir_mode"] == "expected"
    assert "Alice" not in persisted_text
    assert r"C:\Users" not in persisted_text
    assert checksums_path.read_text(encoding="utf-8") == f"{expected_hash}  ThesisFormatTool.exe\n"


def test_build_windows_script_invokes_release_manifest_generator() -> None:
    script = Path("tools/packaging/build_windows.ps1").read_text(encoding="utf-8")

    assert "release_manifest.py" in script
    assert "release-manifest.json" in script
    assert "SHA256SUMS.txt" in script
    assert "release_qa.py" in script
    assert "release-qa-report.json" in script
    assert "workflow-check" in script
    assert "--phase110" in script
    assert "--phase111" in script
    assert "phase110-release-real" in script
    assert "phase111-workflow-check-real" in script
    assert "Phase110TemplatePath" in script
    assert "Phase110InputPath" in script
    assert "Phase111TemplatePath" in script
    assert "Phase111InputPath" in script
    assert "DefaultTemplateName" in script
    assert "DefaultThesisName" in script
    assert "0x683C" in script
    assert "0x5B66" in script


def test_build_windows_phase110_sample_paths_are_ascii_safe() -> None:
    script = Path("tools/packaging/build_windows.ps1").read_text(encoding="utf-8")

    assert 'test_thesis\\reference_template.docx' not in script
    assert 'test_thesis\\source_thesis.docx' not in script
    assert '"reference_template.docx"' not in script
    assert '"source_thesis.docx"' not in script
    assert "Windows PowerShell 5.1 can parse UTF-8-without-BOM scripts as ANSI" in script


def test_build_windows_phase111_sample_paths_are_ascii_safe() -> None:
    script = Path("tools/packaging/build_windows.ps1").read_text(encoding="utf-8")

    assert 'test_thesis\\reference_template.docx' not in script
    assert 'test_thesis\\source_thesis.docx' not in script
    assert "SkipPhase111ReleaseSample" in script
    assert "Phase111 latest-output" in script
    assert "0x683C" in script
    assert "0x5B66" in script


def test_release_manifest_script_path_execution(tmp_path: Path) -> None:
    dist = tmp_path / "dist" / "ThesisFormatTool"
    dist.mkdir(parents=True)
    (dist / "ThesisFormatTool.exe").write_bytes(b"script path exe")

    completed = subprocess.run(
        [
            sys.executable,
            "tools/packaging/release_manifest.py",
            "--dist-dir",
            str(dist),
            "--smoke-skipped",
        ],
        cwd=Path.cwd(),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    assert completed.returncode == 0, completed.stderr
    assert "RELEASE_MANIFEST_OK" in completed.stdout
    assert (dist / "release-manifest.json").is_file()
