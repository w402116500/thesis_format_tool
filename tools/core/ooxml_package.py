"""Wrapper around the bundled docx_tool Office/OOXML utilities."""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from tools.runtime_paths import PROJECT_ROOT

DOCX_TOOL_ROOT = PROJECT_ROOT / "docx_tool"
OFFICE_SCRIPTS_DIR = DOCX_TOOL_ROOT / "scripts" / "office"


@dataclass(frozen=True)
class OoxmlOperationResult:
    ok: bool
    message: str
    path: str | None = None
    details: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    target: str
    returncode: int
    stdout: str
    stderr: str

    @property
    def message(self) -> str:
        text = (self.stdout or self.stderr).strip()
        return text or ("validation passed" if self.ok else "validation failed")


class OoxmlPackageError(RuntimeError):
    pass


class OoxmlPackage:
    """Stable project-facing API for unpack/pack/validate operations.

    Business modules should depend on this wrapper instead of importing bundled
    docx_tool scripts directly.
    """

    def __init__(self, docx_tool_root: str | Path = DOCX_TOOL_ROOT) -> None:
        self.docx_tool_root = Path(docx_tool_root)
        self.office_scripts_dir = self.docx_tool_root / "scripts" / "office"
        self._ensure_available()

    def unpack(
        self,
        input_docx: str | Path,
        output_dir: str | Path,
        *,
        merge_runs: bool = True,
        simplify_redlines: bool = True,
        clean_output: bool = True,
    ) -> OoxmlOperationResult:
        input_path = Path(input_docx)
        output_path = Path(output_dir)
        self._validate_office_file(input_path)
        if clean_output and output_path.exists():
            shutil.rmtree(output_path)
        output_path.mkdir(parents=True, exist_ok=True)

        self._ensure_import_path()
        from unpack import unpack as unpack_impl  # type: ignore

        _, message = unpack_impl(
            str(input_path),
            str(output_path),
            merge_runs=merge_runs,
            simplify_redlines=simplify_redlines,
        )
        ok = not message.startswith("Error")
        if not ok:
            raise OoxmlPackageError(message)
        return OoxmlOperationResult(ok=True, message=message, path=str(output_path))

    def pack(
        self,
        input_dir: str | Path,
        output_docx: str | Path,
        *,
        original_docx: str | Path | None = None,
        validate: bool = False,
    ) -> OoxmlOperationResult:
        input_path = Path(input_dir)
        output_path = Path(output_docx)
        if not input_path.is_dir():
            raise NotADirectoryError(f"Unpacked OOXML directory not found: {input_path}")
        if output_path.suffix.lower() not in {".docx", ".pptx", ".xlsx"}:
            raise ValueError("Output must be a .docx, .pptx, or .xlsx file")

        self._ensure_import_path()
        from pack import pack as pack_impl  # type: ignore

        _, message = pack_impl(
            str(input_path),
            str(output_path),
            original_file=str(original_docx) if original_docx else None,
            validate=validate,
        )
        ok = not message.startswith("Error")
        if not ok:
            raise OoxmlPackageError(message)
        return OoxmlOperationResult(ok=True, message=message, path=str(output_path))

    def validate(
        self,
        target: str | Path,
        *,
        original_docx: str | Path | None = None,
        auto_repair: bool = False,
        verbose: bool = False,
    ) -> ValidationResult:
        target_path = Path(target).resolve()
        if not target_path.exists():
            raise FileNotFoundError(f"Validation target not found: {target_path}")
        command = [sys.executable, str(self.office_scripts_dir / "validate.py"), str(target_path)]
        if original_docx:
            command.extend(["--original", str(Path(original_docx).resolve())])
        if auto_repair:
            command.append("--auto-repair")
        if verbose:
            command.append("--verbose")
        completed = subprocess.run(
            command,
            cwd=str(self.office_scripts_dir),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
        return ValidationResult(
            ok=completed.returncode == 0,
            target=str(target_path),
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )

    def round_trip(
        self,
        input_docx: str | Path,
        work_dir: str | Path,
        output_docx: str | Path,
        *,
        validate_output: bool = True,
    ) -> tuple[OoxmlOperationResult, OoxmlOperationResult, ValidationResult | None]:
        work_path = Path(work_dir)
        unpack_result = self.unpack(input_docx, work_path)
        pack_result = self.pack(work_path, output_docx, original_docx=input_docx, validate=False)
        validation = self.validate(output_docx, original_docx=input_docx) if validate_output else None
        return unpack_result, pack_result, validation

    def _ensure_available(self) -> None:
        required = [
            self.office_scripts_dir / "unpack.py",
            self.office_scripts_dir / "pack.py",
            self.office_scripts_dir / "validate.py",
        ]
        missing = [str(path) for path in required if not path.is_file()]
        if missing:
            raise FileNotFoundError("Missing docx_tool script(s): " + ", ".join(missing))

    def _ensure_import_path(self) -> None:
        scripts_path = str(self.office_scripts_dir)
        if scripts_path not in sys.path:
            sys.path.insert(0, scripts_path)

    def _validate_office_file(self, path: Path) -> None:
        if not path.is_file():
            raise FileNotFoundError(f"Office file not found: {path}")
        if path.suffix.lower() not in {".docx", ".pptx", ".xlsx"}:
            raise ValueError("Input must be a .docx, .pptx, or .xlsx file")
