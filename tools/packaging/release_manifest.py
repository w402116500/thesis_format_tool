"""Generate release metadata for the Windows desktop distribution.

The manifest is intentionally limited to artifact checksums, build metadata,
and a sanitized packaged-smoke summary. It must not include API keys, .env
values, full thesis text, prompts, or raw OOXML payloads.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


if __package__ in {None, ""}:  # pragma: no cover - script-path execution support
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SMOKE_PREFIX = "THESIS_FORMAT_TOOL_SMOKE_OK "
DEFAULT_MANIFEST_NAME = "release-manifest.json"
DEFAULT_CHECKSUMS_NAME = "SHA256SUMS.txt"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_smoke_payload(smoke_output: str) -> dict[str, Any] | None:
    """Return the JSON payload emitted by the packaged smoke entrypoint."""

    for line in smoke_output.splitlines():
        line = line.strip()
        if not line.startswith(SMOKE_PREFIX):
            continue
        payload_text = line[len(SMOKE_PREFIX) :].strip()
        try:
            payload = json.loads(payload_text)
        except json.JSONDecodeError:
            return None
        return payload if isinstance(payload, dict) else None
    return None


def _path_mode(value: Any, *, expected_marker: str) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    normalized = value.replace("\\", "/")
    if expected_marker in normalized:
        return "expected"
    return "custom"


def sanitize_smoke_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Keep release-safe smoke details while dropping local absolute paths."""

    if not payload:
        return {"payload_found": False}
    checks = payload.get("checks")
    if not isinstance(checks, list):
        checks = []
    checks = [str(item) for item in checks if isinstance(item, str)]
    return {
        "payload_found": True,
        "ok": bool(payload.get("ok")),
        "window_title": str(payload.get("window_title", "")),
        "stack_count": payload.get("stack_count") if isinstance(payload.get("stack_count"), int) else None,
        "checks": checks,
        "project_root_mode": _path_mode(payload.get("project_root"), expected_marker="/_internal"),
        "data_dir_mode": _path_mode(payload.get("data_dir"), expected_marker="/ThesisFormatTool/data"),
    }


def _git_output(args: list[str], cwd: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def detect_git_metadata(cwd: Path) -> dict[str, Any]:
    commit = _git_output(["rev-parse", "--short", "HEAD"], cwd)
    status = _git_output(["status", "--short"], cwd)
    return {
        "commit": commit,
        "dirty": bool(status),
        "status_count": 0 if not status else len([line for line in status.splitlines() if line.strip()]),
    }


def distribution_summary(dist_dir: Path, excluded_paths: set[Path]) -> dict[str, int]:
    files = [
        path
        for path in dist_dir.rglob("*")
        if path.is_file() and path.resolve() not in excluded_paths
    ]
    return {
        "file_count": len(files),
        "total_size_bytes": sum(path.stat().st_size for path in files),
    }


def build_release_manifest(
    *,
    dist_dir: Path,
    exe_name: str = "ThesisFormatTool.exe",
    manifest_name: str = DEFAULT_MANIFEST_NAME,
    checksums_name: str = DEFAULT_CHECKSUMS_NAME,
    smoke_output_path: Path | None = None,
    smoke_exit_code: int | None = None,
    smoke_skipped: bool = False,
    app_name: str = "ThesisFormatTool",
    git_commit: str | None = None,
    git_dirty: bool | None = None,
    git_status_count: int | None = None,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Write release manifest and checksum files, returning the manifest."""

    dist_dir = dist_dir.resolve()
    exe_path = dist_dir / exe_name
    if not exe_path.is_file():
        raise FileNotFoundError(f"Executable not found: {exe_path}")

    manifest_path = dist_dir / manifest_name
    checksums_path = dist_dir / checksums_name
    excluded = {manifest_path.resolve(), checksums_path.resolve()}

    smoke_text = ""
    if smoke_output_path is not None and smoke_output_path.is_file():
        smoke_text = smoke_output_path.read_text(encoding="utf-8", errors="replace")
    smoke_payload = parse_smoke_payload(smoke_text)

    repo_root = (cwd or Path.cwd()).resolve()
    git = detect_git_metadata(repo_root)
    if git_commit is not None:
        git["commit"] = git_commit
    if git_dirty is not None:
        git["dirty"] = git_dirty
    if git_status_count is not None:
        git["status_count"] = git_status_count

    exe_hash = sha256_file(exe_path)
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "app_name": app_name,
        "artifact_type": "windows-pyinstaller-onefolder",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "git": git,
        "builder": {
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "distribution": distribution_summary(dist_dir, excluded),
        "executable": {
            "path": exe_name,
            "size_bytes": exe_path.stat().st_size,
            "sha256": exe_hash,
        },
        "smoke": {
            "skipped": smoke_skipped,
            "exit_code": smoke_exit_code,
            **sanitize_smoke_payload(smoke_payload),
        },
        "privacy": {
            "excludes": [
                "api_keys",
                "env_values",
                "full_thesis_text",
                "full_prompts",
                "raw_ooxml",
                "local_absolute_smoke_paths",
            ]
        },
        "files": {
            "manifest": manifest_name,
            "checksums": checksums_name,
        },
    }

    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    checksums_path.write_text(f"{exe_hash}  {exe_name}\n", encoding="utf-8")
    return manifest


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate Windows release manifest and SHA256SUMS.")
    parser.add_argument("--dist-dir", required=True, type=Path)
    parser.add_argument("--exe-name", default="ThesisFormatTool.exe")
    parser.add_argument("--manifest-name", default=DEFAULT_MANIFEST_NAME)
    parser.add_argument("--checksums-name", default=DEFAULT_CHECKSUMS_NAME)
    parser.add_argument("--smoke-output", type=Path)
    parser.add_argument("--smoke-exit-code", type=int)
    parser.add_argument("--smoke-skipped", action="store_true")
    parser.add_argument("--app-name", default="ThesisFormatTool")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    manifest = build_release_manifest(
        dist_dir=args.dist_dir,
        exe_name=args.exe_name,
        manifest_name=args.manifest_name,
        checksums_name=args.checksums_name,
        smoke_output_path=args.smoke_output,
        smoke_exit_code=args.smoke_exit_code,
        smoke_skipped=args.smoke_skipped,
        app_name=args.app_name,
    )
    print(
        "RELEASE_MANIFEST_OK "
        + json.dumps(
            {
                "manifest": manifest["files"]["manifest"],
                "checksums": manifest["files"]["checksums"],
                "exe_sha256": manifest["executable"]["sha256"],
                "smoke_skipped": manifest["smoke"]["skipped"],
                "smoke_payload_found": manifest["smoke"]["payload_found"],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
