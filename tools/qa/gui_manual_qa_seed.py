"""Generate a privacy-safe visible-GUI manual QA seed bundle.

The bundle gives release testers synthetic DOCX files, a generated checklist,
and a manifest with hashes only.  It must not capture API keys, prompts, real
thesis text, raw OOXML, databases, or environment values.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


if __package__ in {None, ""}:  # pragma: no cover - script-path execution support
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.db.repositories import sha256_file
from tools.packaging.manual_qa_checklist import DEFAULT_PHASE110_LATEST_OUTPUT, DEFAULT_PHASE111_LATEST_OUTPUT, write_checklist
from tools.qa.sample_docx_factory import create_complex_thesis_docx, create_corrupted_docx, create_minimal_docx

DEFAULT_OUTPUT_DIR = Path("build") / "gui-manual-qa"
DEFAULT_CHECKLIST = Path("build") / "manual-release-qa-checklist.md"
DEFAULT_APP_PATH = str(Path("dist") / "ThesisFormatTool" / "ThesisFormatTool.exe")

FORBIDDEN_MANIFEST_TOKENS = {
    "api_key",
    "apikey",
    "chat_model_api_key",
    "secret-value",
    "raw ooxml",
    "<w:",
    "</w:",
}


@dataclass(frozen=True)
class GuiManualQaSeedOptions:
    output_dir: Path = DEFAULT_OUTPUT_DIR
    checklist_path: Path = DEFAULT_CHECKLIST
    app_path: str = DEFAULT_APP_PATH
    version: str = "0.1.0"
    tester_name: str = "QA"
    release_qa_report: Path | None = Path("build") / "release-qa-report.json"
    manifest_path: Path | None = Path("dist") / "ThesisFormatTool" / "release-manifest.json"
    installer_path: str = ""
    gui_seed_smoke_report: Path | None = Path("build") / "gui-manual-qa-smoke-report.json"
    docx_corpus_qa_report: Path | None = Path("build") / "docx-corpus-qa-report.json"
    phase110_latest_output: Path | None = DEFAULT_PHASE110_LATEST_OUTPUT
    phase111_latest_output: Path | None = DEFAULT_PHASE111_LATEST_OUTPUT


def create_gui_manual_qa_seed(options: GuiManualQaSeedOptions) -> dict[str, Any]:
    """Create synthetic files and a redacted manifest for visible desktop QA."""

    output_dir = options.output_dir.resolve()
    samples_dir = output_dir / "samples"
    output_dir.mkdir(parents=True, exist_ok=True)
    samples_dir.mkdir(parents=True, exist_ok=True)

    files: dict[str, Path] = {
        "template": _create_template_docx(samples_dir / "school-template.docx"),
        "auto_fix_thesis": _create_auto_fix_docx(samples_dir / "thesis-auto-fix.docx"),
        "review_thesis": _create_review_docx(samples_dir / "thesis-needs-review.docx"),
        "check_only_thesis": _create_check_only_docx(samples_dir / "thesis-check-only.docx"),
        "corrupted_thesis": create_corrupted_docx(samples_dir / "thesis-corrupted.docx"),
    }

    checklist_text = write_checklist(
        output_path=options.checklist_path,
        app_path=options.app_path,
        release_qa_report=options.release_qa_report,
        manifest_path=options.manifest_path,
        tester_name=options.tester_name,
        version=options.version,
        installer_path=options.installer_path,
        gui_seed_smoke_report=options.gui_seed_smoke_report,
        docx_corpus_qa_report=options.docx_corpus_qa_report,
        phase110_latest_output=options.phase110_latest_output,
        phase111_latest_output=options.phase111_latest_output,
    )
    readme_path = output_dir / "README.md"
    readme_path.write_text(_render_readme(options=options, files=files), encoding="utf-8")

    manifest = _build_manifest(options=options, output_dir=output_dir, files=files, checklist_text=checklist_text)
    manifest_path = output_dir / "manifest.json"
    serialized = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    _assert_redacted(serialized)
    manifest_path.write_text(serialized, encoding="utf-8")
    return manifest


def _create_template_docx(path: Path) -> Path:
    return create_minimal_docx(
        path,
        include_heading_styles=True,
        text="模板示例：学校论文格式要求",
        normal_font_size_half_points=24,
        normal_first_line_indent=480,
        normal_line_spacing="360",
        margins={"top": 1440, "right": 1440, "bottom": 1440, "left": 1440, "header": 720, "footer": 720},
    )


def _create_auto_fix_docx(path: Path) -> Path:
    return create_minimal_docx(
        path,
        include_heading_styles=True,
        body_items=[
            ("p", "目录", None),
            ("p", "摘要", None),
            ("p", "这是自动修订样例摘要正文，用于检查样式套用和对比摘要。", "Normal"),
            ("p", "第1章 绪论", "Normal"),
            ("p", "1.1 研究背景", "Normal"),
            ("p", "这是一个需要从默认正文样式修订为模板正文样式的段落。", None),
            ("p", "图 1-1 系统结构", None),
            ("p", "表 1-1 实验结果", None),
            ("p", "参考文献", None),
            ("p", "[1] 示例作者. 本地格式处理示例.", None),
        ],
        header_text="学校论文页眉",
        footer_text="第 1 页",
    )


def _create_review_docx(path: Path) -> Path:
    return create_complex_thesis_docx(path, body_paragraph_count=10)


def _create_check_only_docx(path: Path) -> Path:
    return create_minimal_docx(
        path,
        include_heading_styles=True,
        paragraphs=[
            ("摘要", None),
            ("这是仅检查样例正文，不应生成 formatted.docx。", "Normal"),
            ("第1章 绪论", "Heading1"),
            ("1.1 研究背景", "Heading2"),
            ("这是用于报告按钮、输出目录按钮和 HTML 报告检查的样例。", "Normal"),
        ],
        include_toc_field=True,
    )


def _build_manifest(
    *,
    options: GuiManualQaSeedOptions,
    output_dir: Path,
    files: dict[str, Path],
    checklist_text: str,
) -> dict[str, Any]:
    sample_records = {}
    for key, path in files.items():
        sample_records[key] = {
            "name": path.name,
            "relative_path": _relative_to(path, output_dir),
            "size_bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "purpose": _sample_purpose(key),
        }
    checklist_path = options.checklist_path.resolve()
    return {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "bundle": {
            "output_dir": str(output_dir),
            "readme": "README.md",
            "checklist_path": str(checklist_path),
            "checklist_sha256": _sha256_text(checklist_text),
            "app_path": options.app_path,
            "version": options.version,
            "phase110_latest_output": (
                str(options.phase110_latest_output.resolve()) if options.phase110_latest_output else ""
            ),
            "phase111_latest_output": (
                str(options.phase111_latest_output.resolve()) if options.phase111_latest_output else ""
            ),
        },
        "samples": sample_records,
        "privacy": {
            "synthetic_only": True,
            "records_hashes_not_content": True,
            "excludes": ["api keys", "environment values", "full thesis text", "model instructions", "databases", "raw package XML"],
        },
        "recommended_visible_flows": [
            "check_only_report",
            "auto_fix_outputs",
            "human_review_apply_similar_resume",
            "review_docx",
            "rollback_regenerate",
            "diagnostics_cache_cleanup",
            "corrupted_docx_failure",
            "libreoffice_pdf_preview_or_degrade",
        ],
    }


def _sample_purpose(key: str) -> str:
    return {
        "template": "格式模板输入",
        "auto_fix_thesis": "自动修订、对比摘要、回滚副本、PDF 预览入口",
        "review_thesis": "人工评审、应用到类似项、继续最近待评审任务、review.docx",
        "check_only_thesis": "仅检查模式与报告按钮",
        "corrupted_thesis": "损坏 DOCX 失败恢复路径",
    }[key]


def _render_readme(*, options: GuiManualQaSeedOptions, files: dict[str, Path]) -> str:
    rel = {key: _relative_to(path, options.output_dir.resolve()) for key, path in files.items()}
    return "\n".join(
        [
            "# GUI 手工 QA 种子包",
            "",
            "本目录只包含合成样例，不包含真实论文全文、API Key、Prompt、数据库或原始 OOXML。",
            "",
            "## 文件",
            "",
            f"- 模板 DOCX：`{rel['template']}`",
            f"- 自动修订样例：`{rel['auto_fix_thesis']}`",
            f"- 人工评审样例：`{rel['review_thesis']}`",
            f"- 仅检查样例：`{rel['check_only_thesis']}`",
            f"- 损坏文件样例：`{rel['corrupted_thesis']}`",
            f"- 验收清单：`{options.checklist_path.resolve()}`",
            f"- 真实 DOCX 语料 QA 报告（如已提供）：`{options.docx_corpus_qa_report.resolve() if options.docx_corpus_qa_report else '未提供'}`",
            f"- Phase110 latest-output（如已提供）：`{options.phase110_latest_output.resolve() if options.phase110_latest_output else '未提供'}`",
            f"- Phase111 latest-output（如已提供）：`{options.phase111_latest_output.resolve() if options.phase111_latest_output else '未提供'}`",
            "",
            "## 建议顺序",
            "",
            "1. 启动可见桌面客户端。",
            "2. 使用模板 DOCX + 仅检查样例，验证仅检查不生成 `formatted.docx`。",
            "3. 使用模板 DOCX + 自动修订样例，验证报告、格式化论文、对比摘要、回滚副本和页面预览/PDF。",
            "3a. 使用 Phase110 默认路线时，验证 `latest-output.json` 指向最新 `formatted.docx` 且 acceptance/PDF Gate/章节判断通过。",
            "3b. 使用 Phase111 AI-first 路线时，验证 `latest-output.json` 指向最新 `formatted.docx`/`formatted.pdf` 且 pipeline/package/render/structural/visual/Gemini cover mapping 通过。",
            "4. 使用模板 DOCX + 人工评审样例，验证接受、跳过、应用到类似项、暂停后从设置页继续最近待评审任务。",
            "5. 启用生成审阅版，验证 `review.docx` 不覆盖原文件。",
            "6. 使用损坏文件样例，验证失败恢复说明和诊断建议。",
            "7. 勾选生成的验收清单并只记录现象、路径和结论，不复制 API Key、论文全文、Prompt、JSON 内部数据或 OOXML。",
            "",
            "## 可重新生成",
            "",
            "```powershell",
            "python tools/qa/gui_manual_qa_seed.py `",
            "  --output-dir build/gui-manual-qa `",
            "  --checklist build/manual-release-qa-checklist.md `",
            "  --app-path dist/ThesisFormatTool/ThesisFormatTool.exe `",
            "  --tester-name QA",
            "```",
            "",
        ]
    )


def _relative_to(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve())).replace("\\", "/")
    except ValueError:
        return str(path.resolve())


def _sha256_text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _assert_redacted(serialized_manifest: str) -> None:
    lowered = serialized_manifest.lower()
    for token in FORBIDDEN_MANIFEST_TOKENS:
        if token in lowered:
            raise ValueError(f"manifest contains forbidden token: {token}")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate synthetic GUI manual QA files and checklist.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--checklist", type=Path, default=DEFAULT_CHECKLIST)
    parser.add_argument("--app-path", default=DEFAULT_APP_PATH)
    parser.add_argument("--version", default="0.1.0")
    parser.add_argument("--tester-name", default="QA")
    parser.add_argument("--release-qa-report", type=Path, default=Path("build") / "release-qa-report.json")
    parser.add_argument("--manifest", type=Path, default=Path("dist") / "ThesisFormatTool" / "release-manifest.json")
    parser.add_argument("--installer-path", default="")
    parser.add_argument("--gui-seed-smoke-report", type=Path, default=Path("build") / "gui-manual-qa-smoke-report.json")
    parser.add_argument("--docx-corpus-qa-report", type=Path, default=Path("build") / "docx-corpus-qa-report.json")
    parser.add_argument("--phase110-latest-output", type=Path, default=DEFAULT_PHASE110_LATEST_OUTPUT)
    parser.add_argument("--phase111-latest-output", type=Path, default=DEFAULT_PHASE111_LATEST_OUTPUT)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    manifest = create_gui_manual_qa_seed(
        GuiManualQaSeedOptions(
            output_dir=args.output_dir,
            checklist_path=args.checklist,
            app_path=args.app_path,
            version=args.version,
            tester_name=args.tester_name,
            release_qa_report=args.release_qa_report,
            manifest_path=args.manifest,
            installer_path=args.installer_path,
            gui_seed_smoke_report=args.gui_seed_smoke_report,
            docx_corpus_qa_report=args.docx_corpus_qa_report,
            phase110_latest_output=args.phase110_latest_output,
            phase111_latest_output=args.phase111_latest_output,
        )
    )
    print(
        "GUI_MANUAL_QA_SEED_OK "
        + json.dumps(
            {
                "output_dir": str(Path(args.output_dir)),
                "sample_count": len(manifest["samples"]),
                "manifest": str(Path(args.output_dir) / "manifest.json"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
