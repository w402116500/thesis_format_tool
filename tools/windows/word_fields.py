"""Optional Microsoft Word field refresh integration.

This module is intentionally best-effort: it only targets generated output
copies and returns structured skip/failure metadata when PowerShell or Word COM
is unavailable. It never reads or logs document text.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

RESULT_MARKER = "WORD_REFRESH_FIELDS_RESULT "
DEFAULT_SCRIPT_PATH = Path(__file__).with_name("word_refresh_fields.ps1")


@dataclass(frozen=True)
class WordRefreshResult:
    ok: bool
    skipped: bool
    target_path: str
    message: str
    returncode: int | None = None
    error_type: str | None = None
    updated_fields: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value is not None}


def refresh_docx_fields(
    docx_path: str | Path,
    *,
    enabled: bool = True,
    script_path: str | Path | None = None,
    timeout_seconds: int = 90,
) -> WordRefreshResult:
    """Refresh TOC/field values in a generated DOCX using Word COM if available.

    The operation is optional and non-blocking for the overall workflow. Missing
    PowerShell, missing script, missing Word, COM failures, and timeouts are
    reported as ``skipped=True`` so the deterministic OOXML pipeline remains
    usable on machines without Microsoft Word.
    """

    target = Path(docx_path)
    if not enabled:
        return WordRefreshResult(
            ok=False,
            skipped=True,
            target_path=str(target),
            message="未启用 Word 目录/域刷新",
            error_type="DISABLED",
        )
    if not target.is_file():
        raise FileNotFoundError(f"DOCX not found: {target}")
    if target.suffix.lower() != ".docx":
        raise ValueError("Word field refresh only supports .docx files")

    script = Path(script_path) if script_path is not None else DEFAULT_SCRIPT_PATH
    if not script.is_file():
        return WordRefreshResult(
            ok=False,
            skipped=True,
            target_path=str(target),
            message="Word 域刷新脚本不可用，已跳过",
            returncode=None,
            error_type="SCRIPT_MISSING",
        )

    command = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-DocxPath",
        str(target),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError:
        return WordRefreshResult(
            ok=False,
            skipped=True,
            target_path=str(target),
            message="PowerShell 不可用，已跳过 Word 目录/域刷新",
            error_type="POWERSHELL_UNAVAILABLE",
        )
    except subprocess.TimeoutExpired:
        return WordRefreshResult(
            ok=False,
            skipped=True,
            target_path=str(target),
            message=f"Word 目录/域刷新超时（{timeout_seconds} 秒），已跳过",
            error_type="TIMEOUT",
        )

    payload = _parse_result_payload(completed.stdout, completed.stderr)
    if payload is not None:
        return _result_from_payload(target, payload, completed.returncode)

    if completed.returncode == 0:
        return WordRefreshResult(
            ok=True,
            skipped=False,
            target_path=str(target),
            message="Word 目录/域刷新完成",
            returncode=completed.returncode,
        )
    return WordRefreshResult(
        ok=False,
        skipped=True,
        target_path=str(target),
        message="Word 目录/域刷新未完成，已跳过",
        returncode=completed.returncode,
        error_type="WORD_REFRESH_FAILED",
    )


def _parse_result_payload(stdout: str, stderr: str) -> dict[str, Any] | None:
    for line in [*stdout.splitlines(), *stderr.splitlines()]:
        if RESULT_MARKER not in line:
            continue
        _, payload_text = line.split(RESULT_MARKER, 1)
        try:
            payload = json.loads(payload_text.strip())
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def _result_from_payload(target: Path, payload: dict[str, Any], returncode: int) -> WordRefreshResult:
    ok = bool(payload.get("ok"))
    skipped = bool(payload.get("skipped", not ok))
    message = str(payload.get("message") or ("Word 目录/域刷新完成" if ok else "Word 目录/域刷新未完成，已跳过"))
    error_type = payload.get("error_type")
    updated_fields = payload.get("updated_fields")
    try:
        updated_fields = int(updated_fields) if updated_fields is not None else None
    except (TypeError, ValueError):
        updated_fields = None
    return WordRefreshResult(
        ok=ok,
        skipped=skipped,
        target_path=str(target),
        message=message,
        returncode=returncode,
        error_type=str(error_type) if error_type else None,
        updated_fields=updated_fields,
    )
