"""DOCX to PDF preview conversion with Word-first fallback providers.

The conversion is best-effort and isolated to generated preview artifacts. It
never modifies the source DOCX and does not inspect document text.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import shutil
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tools.windows.word_pdf import export_docx_to_pdf_with_word


_UNO_RESULT_MARKER = "LIBREOFFICE_PDF_EXPORT_RESULT "


@dataclass(frozen=True)
class PdfPreviewResult:
    ok: bool
    skipped: bool
    source_docx: str
    pdf_path: str | None
    message: str
    returncode: int | None = None
    error_type: str | None = None
    provider: str | None = None
    attempts: list[dict[str, Any]] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value is not None}


def convert_docx_to_pdf(
    docx_path: str | Path,
    *,
    output_dir: str | Path | None = None,
    prefer_word: bool = True,
    word_script_path: str | Path | None = None,
    soffice_path: str | Path | None = None,
    timeout_seconds: int = 120,
) -> PdfPreviewResult:
    """Convert a generated DOCX to PDF without re-rendering document content.

    Missing Word/PowerShell/LibreOffice, conversion failures, and timeouts are
    returned as structured skipped results so the main formatting workflow
    remains safe. The preferred path is Microsoft Word COM
    ``ExportAsFixedFormat`` because it best matches the manual Word export
    workflow. Python's ``docx2pdf`` package remains a secondary Word-backed
    fallback, and LibreOffice remains only as the portable fallback.
    """

    source = Path(docx_path)
    if not source.is_file():
        raise FileNotFoundError(f"DOCX not found: {source}")
    if source.suffix.lower() != ".docx":
        raise ValueError("PDF preview only supports .docx files")

    destination_dir = Path(output_dir) if output_dir is not None else source.parent / "preview"
    destination_dir.mkdir(parents=True, exist_ok=True)
    attempts: list[dict[str, Any]] = []

    if prefer_word:
        word_result = export_docx_to_pdf_with_word(
            source,
            output_dir=destination_dir,
            script_path=word_script_path,
            timeout_seconds=timeout_seconds,
        )
        attempts.append({"provider": "word_com", **word_result.to_dict()})
        if word_result.ok and word_result.pdf_path:
            return PdfPreviewResult(
                ok=True,
                skipped=False,
                source_docx=str(source),
                pdf_path=word_result.pdf_path,
                message=word_result.message,
                returncode=word_result.returncode,
                provider="word_com",
                attempts=attempts,
            )

        docx2pdf_result = _convert_docx_to_pdf_with_docx2pdf(
            source,
            output_dir=destination_dir,
        )
        attempts.append({"provider": "docx2pdf", **docx2pdf_result.to_dict()})
        if docx2pdf_result.ok and docx2pdf_result.pdf_path:
            return PdfPreviewResult(
                ok=True,
                skipped=False,
                source_docx=str(source),
                pdf_path=docx2pdf_result.pdf_path,
                message=docx2pdf_result.message,
                returncode=docx2pdf_result.returncode,
                provider="docx2pdf",
                attempts=attempts,
            )

    libreoffice_result = _convert_docx_to_pdf_with_libreoffice(
        source,
        output_dir=destination_dir,
        soffice_path=soffice_path,
        timeout_seconds=timeout_seconds,
    )
    attempts.append({"provider": "libreoffice", **libreoffice_result.to_dict()})
    if libreoffice_result.ok:
        return PdfPreviewResult(
            **{
                **libreoffice_result.to_dict(),
                "provider": "libreoffice",
                "attempts": attempts,
            }
        )
    if prefer_word and attempts:
        preferred_attempts = attempts[:-1]
        word_message = "; ".join(str(item.get("message") or item.get("provider")) for item in preferred_attempts if item)
        message = (
            f"Word ExportAsFixedFormat/docx2pdf 导出不可用（{word_message}）；{libreoffice_result.message}"
            if word_message
            else libreoffice_result.message
        )
        error_type = _combined_error_type(
            _join_error_types([item.get("error_type") for item in preferred_attempts]),
            libreoffice_result.error_type,
        )
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=libreoffice_result.pdf_path,
            message=message,
            returncode=libreoffice_result.returncode,
            error_type=error_type,
            provider="none",
            attempts=attempts,
        )
    return PdfPreviewResult(
        **{
            **libreoffice_result.to_dict(),
            "pdf_path": libreoffice_result.pdf_path,
            "provider": "libreoffice",
            "attempts": attempts,
        }
    )


def _convert_docx_to_pdf_with_docx2pdf(
    source: Path,
    *,
    output_dir: Path,
) -> PdfPreviewResult:
    expected_pdf = output_dir / f"{source.stem}.pdf"
    if expected_pdf.exists():
        expected_pdf.unlink()

    try:
        import docx2pdf  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional dependency.
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message="未安装 docx2pdf，已尝试 Word COM/LibreOffice 兜底",
            error_type="DOCX2PDF_UNAVAILABLE",
            provider="docx2pdf",
        )

    try:
        docx2pdf.convert(str(source), str(expected_pdf))
    except Exception as exc:  # noqa: BLE001 - external Word automation can fail in many ways.
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=str(expected_pdf) if expected_pdf.exists() else None,
            message=f"docx2pdf 导出不可用或未完成，已尝试 Word COM/LibreOffice 兜底：{exc}",
            error_type="DOCX2PDF_FAILED",
            provider="docx2pdf",
        )

    if expected_pdf.is_file():
        return PdfPreviewResult(
            ok=True,
            skipped=False,
            source_docx=str(source),
            pdf_path=str(expected_pdf),
            message="docx2pdf 已直接从 formatted.docx 导出 PDF",
            returncode=0,
            provider="docx2pdf",
        )
    return PdfPreviewResult(
        ok=False,
        skipped=True,
        source_docx=str(source),
        pdf_path=None,
        message="docx2pdf 未生成 PDF，已尝试 Word COM/LibreOffice 兜底",
        error_type="DOCX2PDF_PDF_MISSING",
        provider="docx2pdf",
    )


def _convert_docx_to_pdf_with_libreoffice(
    source: Path,
    *,
    output_dir: Path,
    soffice_path: str | Path | None = None,
    timeout_seconds: int = 120,
) -> PdfPreviewResult:
    soffice = find_soffice_executable(soffice_path)
    if not soffice:
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message="未检测到 LibreOffice，已跳过页面预览/PDF 转换",
            error_type="LIBREOFFICE_UNAVAILABLE",
            provider="libreoffice",
        )
    if soffice_path is not None and not Path(soffice).exists():
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message="LibreOffice 可执行文件不可用，已跳过页面预览/PDF 转换",
            error_type="LIBREOFFICE_UNAVAILABLE",
            provider="libreoffice",
        )

    destination_dir = output_dir
    expected_pdf = destination_dir / f"{source.stem}.pdf"
    if expected_pdf.exists():
        expected_pdf.unlink()

    libreoffice_python = _libreoffice_python_for_soffice(soffice)
    if libreoffice_python:
        uno_result = _run_libreoffice_uno_pdf_export(
            source=source,
            expected_pdf=expected_pdf,
            soffice=Path(soffice),
            python_exe=libreoffice_python,
            timeout_seconds=timeout_seconds,
        )
        if uno_result.ok:
            return uno_result

    command = [
        soffice,
        "--headless",
        "--convert-to",
        "pdf",
        "--outdir",
        str(destination_dir),
        str(source),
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
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message="LibreOffice 不可用，已跳过页面预览/PDF 转换",
            error_type="LIBREOFFICE_UNAVAILABLE",
            provider="libreoffice",
        )
    except subprocess.TimeoutExpired:
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message=f"页面预览/PDF 转换超时（{timeout_seconds} 秒），已跳过",
            error_type="TIMEOUT",
            provider="libreoffice",
        )

    if completed.returncode == 0 and expected_pdf.is_file():
        return PdfPreviewResult(
            ok=True,
            skipped=False,
            source_docx=str(source),
            pdf_path=str(expected_pdf),
            message="页面预览/PDF 已生成",
            returncode=completed.returncode,
            provider="libreoffice",
        )
    return PdfPreviewResult(
        ok=False,
        skipped=True,
        source_docx=str(source),
        pdf_path=str(expected_pdf) if expected_pdf.exists() else None,
        message="页面预览/PDF 转换未完成，已跳过",
        returncode=completed.returncode,
        error_type="CONVERSION_FAILED",
        provider="libreoffice",
    )


def _libreoffice_python_for_soffice(soffice: str | Path) -> Path | None:
    program_dir = Path(soffice).expanduser().resolve().parent
    candidates = [
        program_dir / ("python.exe" if os.name == "nt" else "python"),
        program_dir / "python",
    ]
    candidates.extend(sorted(program_dir.glob("python-core-*/bin/python.exe")))
    candidates.extend(sorted(program_dir.glob("python-core-*/bin/python")))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _run_libreoffice_uno_pdf_export(
    *,
    source: Path,
    expected_pdf: Path,
    soffice: Path,
    python_exe: Path,
    timeout_seconds: int,
) -> PdfPreviewResult:
    script = Path(__file__).resolve().parents[1] / "office" / "libreoffice_pdf_export.py"
    if not script.is_file():
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message="LibreOffice UNO 导出脚本不可用，已跳过刷新目录域导出",
            error_type="LIBREOFFICE_UNO_UNAVAILABLE",
            provider="libreoffice",
        )

    profile_dir = Path(tempfile.mkdtemp(prefix="thesis-lo-profile-"))
    port = _free_local_port()
    accept_arg = f"--accept=socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext"
    listener_command = [
        str(soffice),
        "--headless",
        "--nologo",
        "--nofirststartwizard",
        "--norestore",
        "--nodefault",
        accept_arg,
        f"-env:UserInstallation={profile_dir.as_uri()}",
    ]
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    process: subprocess.Popen[str] | None = None
    try:
        process = subprocess.Popen(
            listener_command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        command = [
            str(python_exe),
            str(script),
            str(source.resolve()),
            str(expected_pdf.resolve()),
            str(port),
        ]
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
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message="LibreOffice UNO 导出依赖不可用，已退回普通 PDF 转换",
            error_type="LIBREOFFICE_UNO_UNAVAILABLE",
            provider="libreoffice",
        )
    except subprocess.TimeoutExpired:
        return PdfPreviewResult(
            ok=False,
            skipped=True,
            source_docx=str(source),
            pdf_path=None,
            message=f"LibreOffice UNO 刷新目录域导出超时（{timeout_seconds} 秒），已退回普通 PDF 转换",
            error_type="LIBREOFFICE_UNO_TIMEOUT",
            provider="libreoffice",
        )
    finally:
        if process is not None:
            _terminate_process(process)
        _safe_remove_temp_dir(profile_dir)

    payload = _parse_uno_export_result(completed.stdout, completed.stderr)
    if completed.returncode == 0 and expected_pdf.is_file() and (not payload or payload.get("ok") is not False):
        return PdfPreviewResult(
            ok=True,
            skipped=False,
            source_docx=str(source),
            pdf_path=str(expected_pdf),
            message="页面预览/PDF 已生成（已刷新目录/域）",
            returncode=completed.returncode,
            provider="libreoffice",
        )

    error = str(payload.get("error") or "").strip() if payload else ""
    message = f"LibreOffice UNO 刷新目录域导出未完成（{error}），已退回普通 PDF 转换" if error else "LibreOffice UNO 刷新目录域导出未完成，已退回普通 PDF 转换"
    return PdfPreviewResult(
        ok=False,
        skipped=True,
        source_docx=str(source),
        pdf_path=str(expected_pdf) if expected_pdf.exists() else None,
        message=message,
        returncode=completed.returncode,
        error_type=str(payload.get("error_type") or "LIBREOFFICE_UNO_FAILED") if payload else "LIBREOFFICE_UNO_FAILED",
        provider="libreoffice",
    )


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _parse_uno_export_result(stdout: str | None, stderr: str | None) -> dict[str, Any] | None:
    for stream in (stdout or "", stderr or ""):
        for line in stream.splitlines():
            if line.startswith(_UNO_RESULT_MARKER):
                raw = line[len(_UNO_RESULT_MARKER) :].strip()
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    return {"ok": False, "error_type": "LIBREOFFICE_UNO_BAD_RESULT", "error": raw[:200]}
                return parsed if isinstance(parsed, dict) else {"ok": False, "error_type": "LIBREOFFICE_UNO_BAD_RESULT"}
    return None


def _terminate_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _safe_remove_temp_dir(path: Path) -> None:
    try:
        resolved = path.resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
        if resolved == temp_root or temp_root not in resolved.parents:
            return
    except OSError:
        return
    shutil.rmtree(path, ignore_errors=True)


def _combined_error_type(word_error: object, libreoffice_error: str | None) -> str | None:
    if word_error and libreoffice_error:
        return f"{word_error}+{libreoffice_error}"
    return str(word_error or libreoffice_error or "") or None


def _join_error_types(values: list[object]) -> str | None:
    parts = [str(value) for value in values if value]
    return "+".join(parts) if parts else None


def find_soffice_executable(explicit_path: str | Path | None = None) -> str | None:
    r"""Find LibreOffice's `soffice` executable.

    LibreOffice on Windows is commonly installed under
    `C:\Program Files\LibreOffice\program\soffice.exe` without adding that
    directory to PATH.  The GUI preflight and PDF Gate should therefore check
    PATH, explicit configuration, and common install locations.
    """

    if explicit_path is not None:
        candidate = Path(explicit_path).expanduser()
        if candidate.is_dir():
            candidate = candidate / ("soffice.exe" if os.name == "nt" else "soffice")
        return str(candidate) if candidate.exists() else None

    for env_name in ("THESIS_FORMAT_TOOL_SOFFICE_PATH", "SOFFICE_PATH", "LIBREOFFICE_PATH"):
        raw = os.environ.get(env_name)
        if not raw:
            continue
        candidate = Path(raw).expanduser()
        if candidate.is_dir():
            candidate = candidate / "program" / ("soffice.exe" if os.name == "nt" else "soffice")
        if candidate.exists():
            return str(candidate)

    path_match = shutil.which("soffice") or shutil.which("soffice.exe")
    if path_match:
        return path_match

    for candidate in _candidate_soffice_paths():
        if candidate.exists():
            return str(candidate)
    return None


def _candidate_soffice_paths() -> list[Path]:
    candidates: list[Path] = []
    if os.name == "nt":
        executable_name = "soffice.exe"
        roots = [
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)"),
            os.environ.get("LOCALAPPDATA"),
        ]
        for root in roots:
            if not root:
                continue
            base = Path(root)
            candidates.append(base / "LibreOffice" / "program" / executable_name)
            candidates.extend(base.glob("LibreOffice*" + f"/program/{executable_name}"))
            candidates.append(base / "Programs" / "LibreOffice" / "program" / executable_name)
            candidates.extend(base.glob("Programs/LibreOffice*" + f"/program/{executable_name}"))
    else:
        candidates.extend(
            [
                Path("/usr/bin/soffice"),
                Path("/usr/local/bin/soffice"),
                Path("/snap/bin/libreoffice"),
                Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
            ]
        )
    # Preserve order while removing duplicates.
    return list(dict.fromkeys(candidates))
