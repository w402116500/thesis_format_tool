"""Runtime environment preflight checks."""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, asdict
from pathlib import Path

from tools.agents.llm_client import load_chat_model_config
from tools.agents.orchestrator import checkpoint_status
from tools.core.pdf_preview import find_soffice_executable
from tools.runtime_paths import DATA_DIR, PROJECT_ROOT
from tools.rebuild.visual_qa import load_za_gemini_config


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    message: str
    severity: str = "info"


@dataclass(frozen=True)
class PreflightReport:
    ok: bool
    checks: list[CheckResult]

    def to_dict(self) -> dict:
        return {"ok": self.ok, "checks": [asdict(c) for c in self.checks]}


class PreflightChecker:
    def __init__(self, project_root: Path = PROJECT_ROOT) -> None:
        self.project_root = project_root

    def run(self, *, output_dir: str | Path | None = None) -> PreflightReport:
        checks = [
            self._check_docx_tool(),
            self._check_sqlite(),
            self._check_env_file(),
            self._check_model_config(),
            self._check_za_gemini_config(),
            self._check_langgraph_checkpoint(),
            self._check_word(),
            self._check_libreoffice(),
            self._check_data_dir(),
        ]
        if output_dir is not None:
            checks.append(self._check_output_dir(Path(output_dir)))
        blocking_ok = all(c.ok for c in checks if c.severity == "blocking")
        return PreflightReport(ok=blocking_ok, checks=checks)

    def _check_docx_tool(self) -> CheckResult:
        path = self.project_root / "docx_tool" / "scripts" / "office" / "unpack.py"
        return CheckResult(
            name="docx_tool",
            ok=path.is_file(),
            message="docx_tool 可用" if path.is_file() else f"缺少 {path}",
            severity="blocking",
        )

    def _check_sqlite(self) -> CheckResult:
        try:
            sqlite3.connect(":memory:").close()
            return CheckResult("sqlite", True, "SQLite 可用", "blocking")
        except Exception as exc:  # pragma: no cover - very environment-specific
            return CheckResult("sqlite", False, f"SQLite 不可用: {exc}", "blocking")

    def _check_env_file(self) -> CheckResult:
        path = self.project_root / ".env"
        return CheckResult(
            "env_file",
            path.is_file(),
            ".env 存在" if path.is_file() else ".env 不存在，可在设置页配置模型",
            "warning",
        )

    def _check_model_config(self) -> CheckResult:
        config = load_chat_model_config(env_path=self.project_root / ".env")
        if not config.is_configured:
            return CheckResult(
                "model_config",
                False,
                "模型配置未完整加载；智能修订建议会自动切换为规则模式",
                "warning",
            )
        return CheckResult(
            "model_config",
            True,
            f"模型配置已加载：{config.provider}/{config.model_name}（API Key 不会显示或入库）",
            "info",
        )

    def _check_za_gemini_config(self) -> CheckResult:
        config = load_za_gemini_config(env_path=self.project_root / ".env")
        if not config.is_configured:
            return CheckResult(
                "za_gemini_config",
                False,
                "ZA_GEMINI_* 未完整配置；PDF/截图视觉审核会降级为人工评审",
                "warning",
            )
        return CheckResult(
            "za_gemini_config",
            True,
            f"ZetaTechs Gemini 视觉模型配置已加载：{config.model_name}（API Key 不会显示或入库）",
            "info",
        )

    def _check_langgraph_checkpoint(self) -> CheckResult:
        status = checkpoint_status(DATA_DIR / "langgraph_checkpoints.sqlite")
        return CheckResult(
            "langgraph_checkpoint",
            True,
            f"{status.message}；checkpoint DB: {status.path}",
            "info" if status.sqlite_saver_available else "warning",
        )

    def _check_word(self) -> CheckResult:
        # Conservative detection: pywin32/COM is optional and not imported here.
        possible = [
            Path(os.environ.get("ProgramFiles", "")) / "Microsoft Office",
            Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft Office",
        ]
        ok = any(p.exists() for p in possible)
        return CheckResult(
            "word",
            ok,
            "检测到 Microsoft Office 目录" if ok else "未检测到 Word；将禁用 Word COM 后处理",
            "warning",
        )

    def _check_libreoffice(self) -> CheckResult:
        soffice = find_soffice_executable()
        return CheckResult(
            "libreoffice",
            soffice is not None,
            f"LibreOffice 可用：{soffice}" if soffice else "未检测到 LibreOffice；将禁用部分转换/预览能力",
            "warning",
        )

    def _check_data_dir(self) -> CheckResult:
        path = DATA_DIR
        return _check_writable_directory(path, name="data_dir", label="data 目录")

    def _check_output_dir(self, path: Path) -> CheckResult:
        return _check_writable_directory(path, name="output_dir", label="输出目录")


def _check_writable_directory(path: Path, *, name: str, label: str) -> CheckResult:
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return CheckResult(name, True, f"{label}可写", "blocking")
        except Exception as exc:
            return CheckResult(name, False, f"{label}不可写: {exc}", "blocking")


def run_preflight(*, output_dir: str | Path | None = None) -> PreflightReport:
    return PreflightChecker().run(output_dir=output_dir)
