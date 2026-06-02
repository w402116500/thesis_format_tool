"""Clean-directory release QA for the Windows desktop distribution.

This script verifies a built PyInstaller one-folder artifact after copying it
to a clean QA directory. It checks manifest/checksum integrity and can run the
packaged smoke entrypoint from the copied location.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


if __package__ in {None, ""}:  # pragma: no cover - script-path execution support
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.packaging.release_manifest import (
    DEFAULT_CHECKSUMS_NAME,
    DEFAULT_MANIFEST_NAME,
    SMOKE_PREFIX,
    parse_smoke_payload,
    sanitize_smoke_payload,
    sha256_file,
)


EXE_NAME = "ThesisFormatTool.exe"
DEFAULT_QA_DIR_NAME = "ThesisFormatTool-clean"


def _check(name: str, ok: bool, message: str, **details: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"name": name, "ok": bool(ok), "message": message}
    if details:
        item["details"] = details
    return item


def _safe_rmtree(target: Path, allowed_parent: Path) -> None:
    target_resolved = target.resolve()
    parent_resolved = allowed_parent.resolve()
    if target_resolved == parent_resolved or parent_resolved not in target_resolved.parents:
        raise ValueError(f"Refusing to delete outside QA work directory: {target_resolved}")
    shutil.rmtree(target_resolved)


def copy_to_clean_dir(
    source_dist: Path,
    work_dir: Path,
    *,
    clean_name: str = DEFAULT_QA_DIR_NAME,
) -> Path:
    source_dist = source_dist.resolve()
    work_dir = work_dir.resolve()
    target = work_dir / clean_name
    if not source_dist.is_dir():
        raise FileNotFoundError(f"Release dist directory not found: {source_dist}")
    work_dir.mkdir(parents=True, exist_ok=True)
    if target.exists():
        _safe_rmtree(target, work_dir)
    shutil.copytree(source_dist, target)
    return target


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    return value


def _parse_checksum_line(text: str) -> tuple[str | None, str | None]:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(maxsplit=1)
        if len(parts) != 2:
            return None, None
        return parts[0].lower(), parts[1].strip()
    return None, None


def verify_release_files(
    dist_dir: Path,
    *,
    manifest_name: str = DEFAULT_MANIFEST_NAME,
    checksums_name: str = DEFAULT_CHECKSUMS_NAME,
    require_build_smoke: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    dist_dir = dist_dir.resolve()
    manifest_path = dist_dir / manifest_name
    checksums_path = dist_dir / checksums_name
    checks: list[dict[str, Any]] = []
    manifest: dict[str, Any] | None = None

    checks.append(_check("dist_dir_exists", dist_dir.is_dir(), f"发布目录: {dist_dir}"))
    checks.append(_check("manifest_exists", manifest_path.is_file(), f"manifest: {manifest_name}"))
    checks.append(_check("checksums_exists", checksums_path.is_file(), f"checksums: {checksums_name}"))

    if manifest_path.is_file():
        try:
            manifest = _read_json(manifest_path)
            checks.append(_check("manifest_json", True, "manifest JSON 可读取"))
        except Exception as exc:
            checks.append(_check("manifest_json", False, f"manifest JSON 读取失败: {exc}"))
            manifest = None
    else:
        checks.append(_check("manifest_json", False, "manifest 缺失，无法读取"))

    if manifest is None:
        return checks, None

    checks.append(
        _check(
            "manifest_schema",
            manifest.get("schema_version") == 1,
            "manifest schema_version 必须为 1",
            actual=manifest.get("schema_version"),
        )
    )
    exe_info = manifest.get("executable") if isinstance(manifest.get("executable"), dict) else {}
    exe_rel = exe_info.get("path") if isinstance(exe_info.get("path"), str) else EXE_NAME
    exe_path = dist_dir / exe_rel
    checks.append(_check("exe_exists", exe_path.is_file(), f"EXE: {exe_rel}"))
    actual_hash: str | None = None
    if exe_path.is_file():
        actual_hash = sha256_file(exe_path)
        checks.append(
            _check(
                "manifest_exe_sha256",
                actual_hash == str(exe_info.get("sha256", "")).lower(),
                "manifest 中 EXE SHA256 与实际文件一致",
                actual=actual_hash,
                expected=exe_info.get("sha256"),
            )
        )
        checks.append(
            _check(
                "manifest_exe_size",
                exe_path.stat().st_size == exe_info.get("size_bytes"),
                "manifest 中 EXE size 与实际文件一致",
                actual=exe_path.stat().st_size,
                expected=exe_info.get("size_bytes"),
            )
        )

    if checksums_path.is_file():
        checksum_hash, checksum_name = _parse_checksum_line(checksums_path.read_text(encoding="utf-8"))
        checks.append(
            _check(
                "checksum_exe_name",
                checksum_name == exe_rel,
                "SHA256SUMS.txt 指向 EXE 文件",
                actual=checksum_name,
                expected=exe_rel,
            )
        )
        checks.append(
            _check(
                "checksum_exe_sha256",
                actual_hash is not None and checksum_hash == actual_hash,
                "SHA256SUMS.txt 中 EXE SHA256 与实际文件一致",
                actual=checksum_hash,
                expected=actual_hash,
            )
        )

    smoke = manifest.get("smoke") if isinstance(manifest.get("smoke"), dict) else {}
    build_smoke_ok = (
        bool(smoke.get("payload_found"))
        and bool(smoke.get("ok"))
        and smoke.get("skipped") is False
        and smoke.get("exit_code") == 0
    )
    checks.append(
        _check(
            "manifest_build_smoke",
            build_smoke_ok or not require_build_smoke,
            "manifest 记录的构建 smoke 必须成功且未跳过",
            skipped=smoke.get("skipped"),
            payload_found=smoke.get("payload_found"),
            smoke_ok=smoke.get("ok"),
            exit_code=smoke.get("exit_code"),
        )
    )
    privacy = manifest.get("privacy") if isinstance(manifest.get("privacy"), dict) else {}
    excludes = privacy.get("excludes") if isinstance(privacy.get("excludes"), list) else []
    checks.append(
        _check(
            "manifest_privacy_excludes",
            {"api_keys", "env_values", "full_thesis_text", "full_prompts", "raw_ooxml"}.issubset(set(excludes)),
            "manifest 声明不包含密钥、全文、Prompt 和原始 OOXML",
        )
    )
    return checks, manifest


def run_clean_smoke(dist_dir: Path, *, timeout_seconds: int = 60) -> dict[str, Any]:
    dist_dir = dist_dir.resolve()
    exe_path = dist_dir / EXE_NAME
    smoke_output_path = dist_dir.parent / "clean-smoke-output.txt"
    smoke_output_path.unlink(missing_ok=True)

    env = os.environ.copy()
    env["THESIS_FORMAT_TOOL_SMOKE"] = "1"
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["THESIS_FORMAT_TOOL_SMOKE_OUTPUT"] = str(smoke_output_path)

    completed = subprocess.run(
        [str(exe_path), "--smoke"],
        cwd=dist_dir,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds,
        check=False,
    )
    smoke_text_parts = [completed.stdout, completed.stderr]
    if smoke_output_path.is_file():
        smoke_text_parts.insert(0, smoke_output_path.read_text(encoding="utf-8", errors="replace"))
    smoke_text = "\n".join(part for part in smoke_text_parts if part)
    payload = parse_smoke_payload(smoke_text)
    sanitized_payload = sanitize_smoke_payload(payload)
    ok = (
        completed.returncode == 0
        and bool(sanitized_payload.get("payload_found"))
        and bool(sanitized_payload.get("ok"))
        and (sanitized_payload.get("stack_count") or 0) >= 6
    )
    return {
        "ok": ok,
        "exit_code": completed.returncode,
        "marker_found": SMOKE_PREFIX in smoke_text,
        "output_file_created": smoke_output_path.is_file(),
        "payload": sanitized_payload,
    }


def _manifest_summary(manifest: dict[str, Any] | None) -> dict[str, Any]:
    if not manifest:
        return {}
    executable = manifest.get("executable") if isinstance(manifest.get("executable"), dict) else {}
    distribution = manifest.get("distribution") if isinstance(manifest.get("distribution"), dict) else {}
    smoke = manifest.get("smoke") if isinstance(manifest.get("smoke"), dict) else {}
    return {
        "schema_version": manifest.get("schema_version"),
        "app_name": manifest.get("app_name"),
        "artifact_type": manifest.get("artifact_type"),
        "exe_path": executable.get("path"),
        "exe_sha256": executable.get("sha256"),
        "file_count": distribution.get("file_count"),
        "total_size_bytes": distribution.get("total_size_bytes"),
        "build_smoke_ok": bool(smoke.get("ok")),
        "build_smoke_skipped": smoke.get("skipped"),
    }


def run_release_qa(
    *,
    source_dist: Path,
    work_dir: Path,
    output_path: Path,
    skip_clean_smoke: bool = False,
    allow_skipped_build_smoke: bool = False,
    timeout_seconds: int = 60,
) -> dict[str, Any]:
    copied_dist = copy_to_clean_dir(source_dist, work_dir)
    checks, manifest = verify_release_files(
        copied_dist,
        require_build_smoke=not allow_skipped_build_smoke,
    )

    clean_smoke: dict[str, Any] = {"skipped": skip_clean_smoke}
    if skip_clean_smoke:
        checks.append(_check("clean_dist_smoke", True, "已按参数跳过 clean-directory EXE smoke"))
    else:
        try:
            clean_smoke = {"skipped": False, **run_clean_smoke(copied_dist, timeout_seconds=timeout_seconds)}
            checks.append(
                _check(
                    "clean_dist_smoke",
                    bool(clean_smoke.get("ok")),
                    "复制到洁净目录后的 EXE smoke 成功",
                    exit_code=clean_smoke.get("exit_code"),
                    marker_found=clean_smoke.get("marker_found"),
                    output_file_created=clean_smoke.get("output_file_created"),
                )
            )
        except Exception as exc:
            clean_smoke = {"skipped": False, "ok": False, "error": str(exc)}
            checks.append(_check("clean_dist_smoke", False, f"clean-directory EXE smoke 失败: {exc}"))

    status = "PASS" if all(item["ok"] for item in checks) else "FAIL"
    report: dict[str, Any] = {
        "schema_version": 1,
        "status": status,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_dist": str(source_dist.resolve()),
        "clean_dist": str(copied_dist.resolve()),
        "checks": checks,
        "manifest_summary": _manifest_summary(manifest),
        "clean_smoke": clean_smoke,
        "privacy": {
            "excludes": [
                "api_keys",
                "env_values",
                "full_thesis_text",
                "full_prompts",
                "raw_ooxml",
                "local_absolute_smoke_paths",
            ],
            "note": "QA report may include local artifact paths for release engineering traceability.",
        },
    }
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run clean-directory QA for a ThesisFormatTool release dist.")
    parser.add_argument("--source-dist", type=Path, default=Path("dist") / "ThesisFormatTool")
    parser.add_argument("--work-dir", type=Path, default=Path("build") / "release-qa")
    parser.add_argument("--output", type=Path, default=Path("build") / "release-qa-report.json")
    parser.add_argument("--skip-clean-smoke", action="store_true")
    parser.add_argument("--allow-skipped-build-smoke", action="store_true")
    parser.add_argument("--timeout-seconds", type=int, default=60)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    report = run_release_qa(
        source_dist=args.source_dist,
        work_dir=args.work_dir,
        output_path=args.output,
        skip_clean_smoke=args.skip_clean_smoke,
        allow_skipped_build_smoke=args.allow_skipped_build_smoke,
        timeout_seconds=args.timeout_seconds,
    )
    print(
        "RELEASE_QA_RESULT "
        + json.dumps(
            {
                "status": report["status"],
                "output": str(args.output),
                "checks": len(report["checks"]),
                "clean_smoke_skipped": report["clean_smoke"].get("skipped"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
