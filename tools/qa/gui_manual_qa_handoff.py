"""Prepare a visible-GUI manual QA handoff bundle.

The handoff command combines the existing synthetic seed generator, workflow
smoke runner, and manual checklist renderer into one release-prep step.  It
does not replace visible desktop QA; it creates a privacy-safe package that a
tester can open and follow without reading JSON, databases, prompts, or OOXML.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


if __package__ in {None, ""}:  # pragma: no cover - script-path execution support
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.packaging.manual_qa_checklist import DEFAULT_PHASE110_LATEST_OUTPUT, DEFAULT_PHASE111_LATEST_OUTPUT, write_checklist
from tools.qa.gui_manual_qa_seed import (
    DEFAULT_APP_PATH,
    DEFAULT_CHECKLIST,
    DEFAULT_OUTPUT_DIR,
    FORBIDDEN_MANIFEST_TOKENS,
    GuiManualQaSeedOptions,
    create_gui_manual_qa_seed,
)
from tools.qa.gui_manual_qa_seed_smoke import (
    DEFAULT_REPORT as DEFAULT_SMOKE_REPORT,
    GuiManualQaSeedSmokeOptions,
    run_gui_manual_qa_seed_smoke,
)

DEFAULT_HANDOFF = DEFAULT_OUTPUT_DIR / "HANDOFF.md"
DEFAULT_HANDOFF_JSON = DEFAULT_OUTPUT_DIR / "handoff.json"


@dataclass(frozen=True)
class GuiManualQaHandoffOptions:
    seed_dir: Path = DEFAULT_OUTPUT_DIR
    workflow_output_dir: Path = DEFAULT_OUTPUT_DIR / "workflow-smoke"
    smoke_report_path: Path = DEFAULT_SMOKE_REPORT
    checklist_path: Path = DEFAULT_CHECKLIST
    handoff_path: Path = DEFAULT_HANDOFF
    handoff_json_path: Path | None = DEFAULT_HANDOFF_JSON
    app_path: str = DEFAULT_APP_PATH
    version: str = "0.1.0"
    tester_name: str = "QA"
    release_qa_report: Path | None = Path("build") / "release-qa-report.json"
    release_manifest_path: Path | None = Path("dist") / "ThesisFormatTool" / "release-manifest.json"
    docx_corpus_qa_report: Path | None = Path("build") / "docx-corpus-qa-report.json"
    phase110_latest_output: Path | None = DEFAULT_PHASE110_LATEST_OUTPUT
    phase111_latest_output: Path | None = DEFAULT_PHASE111_LATEST_OUTPUT
    installer_path: str = ""
    db_path: Path | None = None
    run_ooxml_validation: bool = False


def prepare_gui_manual_qa_handoff(options: GuiManualQaHandoffOptions) -> dict[str, Any]:
    """Generate seed files, run seed smoke, refresh checklist, and write handoff."""

    seed_dir = options.seed_dir.resolve()
    smoke_report_path = options.smoke_report_path.resolve()
    checklist_path = options.checklist_path.resolve()
    handoff_path = options.handoff_path.resolve()
    handoff_json_path = options.handoff_json_path.resolve() if options.handoff_json_path else None

    create_gui_manual_qa_seed(
        GuiManualQaSeedOptions(
            output_dir=seed_dir,
            checklist_path=checklist_path,
            app_path=options.app_path,
            version=options.version,
            tester_name=options.tester_name,
            release_qa_report=options.release_qa_report,
            manifest_path=options.release_manifest_path,
            installer_path=options.installer_path,
            gui_seed_smoke_report=smoke_report_path,
            docx_corpus_qa_report=options.docx_corpus_qa_report,
            phase110_latest_output=options.phase110_latest_output,
            phase111_latest_output=options.phase111_latest_output,
        )
    )

    smoke_report = run_gui_manual_qa_seed_smoke(
        GuiManualQaSeedSmokeOptions(
            seed_dir=seed_dir,
            output_dir=options.workflow_output_dir,
            report_path=smoke_report_path,
            db_path=options.db_path,
            create_seed=False,
            run_ooxml_validation=options.run_ooxml_validation,
        )
    )

    checklist_text = write_checklist(
        output_path=checklist_path,
        app_path=options.app_path,
        release_qa_report=options.release_qa_report,
        manifest_path=options.release_manifest_path,
        tester_name=options.tester_name,
        version=options.version,
        installer_path=options.installer_path,
        gui_seed_smoke_report=smoke_report_path,
        docx_corpus_qa_report=options.docx_corpus_qa_report,
        phase110_latest_output=options.phase110_latest_output,
        phase111_latest_output=options.phase111_latest_output,
    )

    seed_manifest_path = seed_dir / "manifest.json"
    manifest = _refresh_seed_manifest(
        seed_manifest_path=seed_manifest_path,
        checklist_text=checklist_text,
        handoff_path=handoff_path,
        smoke_report_path=smoke_report_path,
        docx_corpus_qa_report=options.docx_corpus_qa_report,
        phase110_latest_output=options.phase110_latest_output,
        phase111_latest_output=options.phase111_latest_output,
    )

    summary = _build_handoff_summary(
        options=options,
        seed_manifest_path=seed_manifest_path,
        smoke_report=smoke_report,
        checklist_path=checklist_path,
        handoff_path=handoff_path,
        handoff_json_path=handoff_json_path,
        manifest=manifest,
    )
    handoff_text = _render_handoff(summary=summary, manifest=manifest, smoke_report=smoke_report)
    _assert_redacted(handoff_text)
    handoff_path.parent.mkdir(parents=True, exist_ok=True)
    handoff_path.write_text(handoff_text, encoding="utf-8")

    if handoff_json_path:
        handoff_json_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
        _assert_redacted(serialized)
        handoff_json_path.write_text(serialized, encoding="utf-8")
    return summary


def _refresh_seed_manifest(
    *,
    seed_manifest_path: Path,
    checklist_text: str,
    handoff_path: Path,
    smoke_report_path: Path,
    docx_corpus_qa_report: Path | None,
    phase110_latest_output: Path | None,
    phase111_latest_output: Path | None,
) -> dict[str, Any]:
    manifest = json.loads(seed_manifest_path.read_text(encoding="utf-8"))
    bundle = manifest.setdefault("bundle", {})
    bundle["checklist_sha256"] = _sha256_text(checklist_text)
    bundle["handoff_path"] = str(handoff_path)
    bundle["gui_seed_smoke_report"] = str(smoke_report_path)
    bundle["docx_corpus_qa_report"] = str(docx_corpus_qa_report.resolve()) if docx_corpus_qa_report else ""
    bundle["phase110_latest_output"] = str(phase110_latest_output.resolve()) if phase110_latest_output else ""
    bundle["phase111_latest_output"] = str(phase111_latest_output.resolve()) if phase111_latest_output else ""
    bundle["handoff_prepared_at_utc"] = _utc_now()
    serialized = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    _assert_redacted(serialized)
    seed_manifest_path.write_text(serialized, encoding="utf-8")
    return manifest


def _build_handoff_summary(
    *,
    options: GuiManualQaHandoffOptions,
    seed_manifest_path: Path,
    smoke_report: dict[str, Any],
    checklist_path: Path,
    handoff_path: Path,
    handoff_json_path: Path | None,
    manifest: dict[str, Any],
) -> dict[str, Any]:
    smoke_summary = smoke_report.get("summary", {}) if isinstance(smoke_report.get("summary"), dict) else {}
    status = "READY_FOR_VISIBLE_QA" if smoke_report.get("status") == "PASS" else "NEEDS_DEV_REVIEW"
    corpus = _load_optional_json(options.docx_corpus_qa_report)
    corpus_summary = corpus.get("summary", {}) if isinstance(corpus.get("summary"), dict) else {}
    corpus_options = corpus.get("options", {}) if isinstance(corpus.get("options"), dict) else {}
    phase110_manifest = _load_optional_json(options.phase110_latest_output)
    phase111_manifest = _load_optional_json(options.phase111_latest_output)
    phase110 = (
        phase110_manifest.get("phase110", {})
        if isinstance(phase110_manifest, dict) and isinstance(phase110_manifest.get("phase110"), dict)
        else {}
    )
    phase111 = (
        phase111_manifest.get("phase111", {})
        if isinstance(phase111_manifest, dict) and isinstance(phase111_manifest.get("phase111"), dict)
        else {}
    )
    return {
        "schema_version": 1,
        "kind": "gui_manual_qa_handoff",
        "status": status,
        "created_at_utc": _utc_now(),
        "app_path": options.app_path,
        "version": options.version,
        "paths": {
            "seed_dir": str(options.seed_dir.resolve()),
            "seed_manifest": str(seed_manifest_path),
            "smoke_report": str(options.smoke_report_path.resolve()),
            "workflow_output_dir": str(options.workflow_output_dir.resolve()),
            "checklist": str(checklist_path),
            "handoff_markdown": str(handoff_path),
            "handoff_json": str(handoff_json_path) if handoff_json_path else None,
            "docx_corpus_qa_report": str(options.docx_corpus_qa_report.resolve()) if options.docx_corpus_qa_report else "",
            "phase110_latest_output": str(options.phase110_latest_output.resolve()) if options.phase110_latest_output else "",
            "phase111_latest_output": str(options.phase111_latest_output.resolve()) if options.phase111_latest_output else "",
        },
        "smoke": {
            "status": smoke_report.get("status"),
            "case_count": smoke_summary.get("case_count"),
            "passed": smoke_summary.get("passed"),
            "failed": smoke_summary.get("failed"),
            "failed_cases": smoke_summary.get("failed_cases"),
        },
        "samples": {
            key: {
                "name": value.get("name"),
                "relative_path": value.get("relative_path"),
                "purpose": value.get("purpose"),
            }
            for key, value in (manifest.get("samples") or {}).items()
            if isinstance(value, dict)
        },
        "docx_corpus_qa": {
            "status": corpus.get("status") if corpus else None,
            "mode": corpus.get("mode") if corpus else None,
            "discovered": corpus_summary.get("discovered_docx"),
            "processed": corpus_summary.get("processed"),
            "failed": corpus_summary.get("failed"),
            "provided": corpus is not None,
            "template_first_rebuild": corpus_options.get("template_first_rebuild"),
            "visual_qa": corpus_options.get("visual_qa"),
            "visual_status_counts": corpus_summary.get("visual_status_counts"),
            "pdf_gate_status_counts": corpus_summary.get("pdf_gate_status_counts"),
            "diagnostic_bundle_count": corpus_summary.get("diagnostic_bundle_count"),
            "diagnostic_bundle_redacted_count": corpus_summary.get("diagnostic_bundle_redacted_count"),
            "original_hash_unchanged": corpus_summary.get("original_hash_unchanged"),
            "template_hash_unchanged": corpus_summary.get("template_hash_unchanged"),
            "blocking_not_deliverable": corpus_summary.get("blocking_not_deliverable"),
        },
        "phase110_latest_output": {
            "provided": phase110_manifest is not None,
            "mode": phase110_manifest.get("mode") if phase110_manifest else None,
            "status": phase110_manifest.get("status") if phase110_manifest else None,
            "deliverable": phase110_manifest.get("deliverable") if phase110_manifest else None,
            "acceptance_status": phase110.get("acceptance_status"),
            "acceptance_deliverable": phase110.get("acceptance_deliverable"),
            "pdf_gate_status": phase110.get("pdf_gate_status"),
            "section_judgment_complete": phase110.get("section_judgment_complete"),
            "section_node_count": phase110.get("section_node_count"),
            "judged_section_node_count": phase110.get("judged_section_node_count"),
            "missing_section_judgment_count": phase110.get(
                "missing_section_judgment_count",
                phase110.get("section_judgment_missing"),
            ),
            "parity_blocking_count": phase110.get("parity_blocking_count"),
        },
        "phase111_latest_output": {
            "provided": phase111_manifest is not None,
            "mode": phase111_manifest.get("mode") if phase111_manifest else None,
            "status": phase111_manifest.get("status") if phase111_manifest else None,
            "deliverable": phase111_manifest.get("deliverable") if phase111_manifest else None,
            "pipeline_status": phase111.get("pipeline_status"),
            "package_validation_status": phase111.get("package_validation_status"),
            "render_status": phase111.get("render_status"),
            "structural_qa_status": phase111.get("structural_qa_status"),
            "visual_qa_status": phase111.get("visual_qa_status"),
            "gemini_visual_qa_status": phase111.get("gemini_visual_qa_status"),
            "ai_mode": phase111.get("ai_mode"),
            "cover_mapping_mode": phase111.get("cover_mapping_mode"),
            "front_template_mode": phase111.get("front_template_mode"),
        },
        "privacy": {
            "synthetic_only": True,
            "excludes": ["API keys", "environment values", "full thesis text", "model instructions", "databases", "raw package XML"],
        },
    }


def _render_handoff(*, summary: dict[str, Any], manifest: dict[str, Any], smoke_report: dict[str, Any]) -> str:
    paths = summary["paths"]
    smoke = summary["smoke"]
    corpus = summary["docx_corpus_qa"]
    phase110 = summary["phase110_latest_output"]
    phase111 = summary["phase111_latest_output"]
    samples = summary["samples"]
    ready = summary["status"] == "READY_FOR_VISIBLE_QA"
    lines = [
        "# GUI 手工 QA 交接单",
        "",
        f"- 状态：`{summary['status']}`",
        f"- 应用入口：`{summary['app_path']}`",
        f"- 版本：`{summary['version']}`",
        f"- 生成时间 UTC：`{summary['created_at_utc']}`",
        "",
        "## 自动准备结果",
        "",
        f"- 种子目录：`{paths['seed_dir']}`",
        f"- 种子 manifest：`{paths['seed_manifest']}`",
        f"- 自动 workflow smoke：`{paths['smoke_report']}`",
        f"- 手工验收清单：`{paths['checklist']}`",
        f"- 真实 DOCX 语料 QA：`{paths['docx_corpus_qa_report'] or '未提供'}`",
        f"- Phase110 latest-output：`{paths.get('phase110_latest_output') or '未提供'}`",
        f"- Phase111 latest-output：`{paths.get('phase111_latest_output') or '未提供'}`",
        f"- smoke 状态：`{smoke['status']}`，cases=`{smoke['case_count']}`，passed=`{smoke['passed']}`，failed=`{smoke['failed']}`",
        f"- 真实语料状态：`{corpus['status'] or '未提供'}`，mode=`{corpus.get('mode') or '未提供'}`，processed=`{corpus['processed']}`，failed=`{corpus['failed']}`",
        f"- Phase110 状态：acceptance=`{phase110.get('acceptance_status')}`，pdf_gate=`{phase110.get('pdf_gate_status')}`，sections=`{phase110.get('judged_section_node_count')}/{phase110.get('section_node_count')}`，missing=`{phase110.get('missing_section_judgment_count')}`，parity_blocking=`{phase110.get('parity_blocking_count')}`",
        f"- Phase111 状态：pipeline=`{phase111.get('pipeline_status')}`，structural=`{phase111.get('structural_qa_status')}`，visual=`{phase111.get('visual_qa_status')}`，gemini_visual=`{phase111.get('gemini_visual_qa_status')}`，cover_mode=`{phase111.get('cover_mapping_mode')}`，front=`{phase111.get('front_template_mode')}`",
        f"- 真实语料 PDF Gate：`{corpus.get('pdf_gate_status_counts') or {}}`；视觉审核：`{corpus.get('visual_status_counts') or {}}`",
        f"- 真实语料原文 hash 保持：`{corpus.get('original_hash_unchanged')}`；诊断包脱敏：`{corpus.get('diagnostic_bundle_redacted_count')}/{corpus.get('diagnostic_bundle_count')}`",
        "",
    ]
    if not ready:
        lines.extend(
            [
                "> 自动 seed workflow smoke 未通过。不要进入普通用户可见 GUI 验收；先查看 smoke 报告并交回开发处理。",
                "",
            ]
        )
    lines.extend(
        [
            "## 合成样例",
            "",
            "| 用途 | 文件 | 说明 |",
            "|---|---|---|",
        ]
    )
    for key in ["template", "check_only_thesis", "auto_fix_thesis", "review_thesis", "corrupted_thesis"]:
        item = samples.get(key, {})
        lines.append(f"| {key} | `{item.get('relative_path', '')}` | {item.get('purpose', '')} |")
    lines.extend(
        [
            "",
            "## 可见 GUI 验收顺序",
            "",
            "1. 双击或运行应用入口，确认无多余控制台黑窗。",
            "2. 使用模板 + 仅检查样例，确认只生成报告，不生成 `formatted.docx`。",
            "3. 使用模板 + 自动修订样例，确认 `formatted.docx`、HTML 报告、对比摘要、位置摘要、回滚副本和 PDF 预览/降级入口。",
            "3a. 使用 Phase110 默认路线时，确认输出目录 `latest-output.json` 指向最新 `formatted.docx`，且 acceptance/PDF Gate PASS、章节/小节判断完整。",
            "4. 使用模板 + 人工评审样例，确认接受、跳过、应用到类似项、暂停后从设置页继续最近待评审任务。",
            "5. 启用生成审阅版，确认 `review.docx` 批注显示与 HTML 报告/`position-summary.md` 一致的 `position_id`。",
            "6. 使用损坏 DOCX 样例，确认失败恢复、原文件未覆盖和诊断建议。",
            "6a. 临时移除或故意留空 ZA_GEMINI 配置后触发 Phase111 模型错误，确认失败页提示检查 ZA_GEMINI 或改用 Phase110，并可点击“返回处理选项”切换模式。",
            "7. 进入设置页，确认 Provider 能力区、重新检测能力按钮、DeepSeek/Gemini/Word COM/LibreOffice/PDF Gate 降级说明和密钥隐藏。",
            "8. 按手工验收清单逐项勾选并记录问题编号、页面/步骤、现象和处理结论。",
            "9. 如已运行真实 DOCX 语料 QA，只在问题单中引用报告统计和本地文件名，不复制或外发语料内容。",
            "",
            "## 隐私边界",
            "",
            "- 本交接包只使用合成 DOCX 样例。",
            "- 不记录 API Key、环境变量值、真实论文全文、模型指令、数据库内容或底层包 XML。",
            "- 截图和问题单只记录现象、按钮文案、本地文件名/路径和验收结论。",
            "",
            "## 重新生成命令",
            "",
            "```powershell",
            "python tools/qa/gui_manual_qa_handoff.py `",
            f"  --seed-dir {paths['seed_dir']} `",
            f"  --workflow-output-dir {paths['workflow_output_dir']} `",
            f"  --smoke-report {paths['smoke_report']} `",
            f"  --checklist {paths['checklist']} `",
            f"  --handoff {paths['handoff_markdown']} `",
            f"  --app-path {summary['app_path']} `",
            '  --tester-name "QA"',
            "```",
            "",
        ]
    )
    failed_cases = smoke.get("failed_cases") or []
    if failed_cases:
        lines.extend(["## 未通过自动用例", "", ", ".join(str(item) for item in failed_cases), ""])
    return "\n".join(lines)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_optional_json(path: Path | None) -> dict[str, Any]:
    if not path or not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else {}


def _assert_redacted(text: str) -> None:
    lowered = text.lower()
    for token in FORBIDDEN_MANIFEST_TOKENS:
        if token in lowered:
            raise ValueError(f"handoff contains forbidden token: {token}")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prepare GUI manual QA seed, smoke report, checklist, and handoff notes.")
    parser.add_argument("--seed-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--workflow-output-dir", type=Path, default=DEFAULT_OUTPUT_DIR / "workflow-smoke")
    parser.add_argument("--smoke-report", type=Path, default=DEFAULT_SMOKE_REPORT)
    parser.add_argument("--checklist", type=Path, default=DEFAULT_CHECKLIST)
    parser.add_argument("--handoff", type=Path, default=DEFAULT_HANDOFF)
    parser.add_argument("--handoff-json", type=Path, default=DEFAULT_HANDOFF_JSON)
    parser.add_argument("--app-path", default=DEFAULT_APP_PATH)
    parser.add_argument("--version", default="0.1.0")
    parser.add_argument("--tester-name", default="QA")
    parser.add_argument("--release-qa-report", type=Path, default=Path("build") / "release-qa-report.json")
    parser.add_argument("--manifest", type=Path, default=Path("dist") / "ThesisFormatTool" / "release-manifest.json")
    parser.add_argument("--docx-corpus-qa-report", type=Path, default=Path("build") / "docx-corpus-qa-report.json")
    parser.add_argument("--phase110-latest-output", type=Path, default=DEFAULT_PHASE110_LATEST_OUTPUT)
    parser.add_argument("--phase111-latest-output", type=Path, default=DEFAULT_PHASE111_LATEST_OUTPUT)
    parser.add_argument("--installer-path", default="")
    parser.add_argument("--db-path", type=Path)
    parser.add_argument("--run-ooxml-validation", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    summary = prepare_gui_manual_qa_handoff(
        GuiManualQaHandoffOptions(
            seed_dir=args.seed_dir,
            workflow_output_dir=args.workflow_output_dir,
            smoke_report_path=args.smoke_report,
            checklist_path=args.checklist,
            handoff_path=args.handoff,
            handoff_json_path=args.handoff_json,
            app_path=args.app_path,
            version=args.version,
            tester_name=args.tester_name,
            release_qa_report=args.release_qa_report,
            release_manifest_path=args.manifest,
            docx_corpus_qa_report=args.docx_corpus_qa_report,
            phase110_latest_output=args.phase110_latest_output,
            phase111_latest_output=args.phase111_latest_output,
            installer_path=args.installer_path,
            db_path=args.db_path,
            run_ooxml_validation=args.run_ooxml_validation,
        )
    )
    print(
        "GUI_MANUAL_QA_HANDOFF_RESULT "
        + json.dumps(
            {
                "status": summary["status"],
                "smoke_status": summary["smoke"]["status"],
                "case_count": summary["smoke"]["case_count"],
                "handoff": summary["paths"]["handoff_markdown"],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if summary["status"] == "READY_FOR_VISIBLE_QA" else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
