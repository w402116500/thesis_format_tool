"""Generate a non-developer manual release QA checklist.

The checklist intentionally avoids prompts, API keys, thesis text, and raw
OOXML. It summarizes automated release QA status and gives testers a guided
visible-desktop validation sheet.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


if __package__ in {None, ""}:  # pragma: no cover - script-path execution support
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


DEFAULT_OUTPUT = Path("build") / "manual-release-qa-checklist.md"
DEFAULT_PHASE110_LATEST_OUTPUT = Path("build") / "phase110-release-real" / "latest-output.json"
DEFAULT_PHASE111_LATEST_OUTPUT = Path("build") / "phase111-workflow-check-real" / "latest-output.json"


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else None


def _status_icon(ok: bool | None) -> str:
    if ok is True:
        return "✅"
    if ok is False:
        return "❌"
    return "⚪"


def _bool_from_report(report: dict[str, Any] | None, path: list[str]) -> bool | None:
    current: Any = report
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return bool(current) if isinstance(current, bool) else None


def _load_statuses(
    release_qa_report: Path | None,
    manifest_path: Path | None,
    gui_seed_smoke_report: Path | None = None,
    docx_corpus_qa_report: Path | None = None,
    phase110_latest_output: Path | None = DEFAULT_PHASE110_LATEST_OUTPUT,
    phase111_latest_output: Path | None = DEFAULT_PHASE111_LATEST_OUTPUT,
) -> dict[str, Any]:
    qa = _read_json(release_qa_report) if release_qa_report else None
    manifest = _read_json(manifest_path) if manifest_path else None
    gui_seed = _read_json(gui_seed_smoke_report) if gui_seed_smoke_report else None
    corpus = _read_json(docx_corpus_qa_report) if docx_corpus_qa_report else None
    phase110_manifest = _read_json(phase110_latest_output) if phase110_latest_output else None
    phase111_manifest = _read_json(phase111_latest_output) if phase111_latest_output else None
    qa_status = qa.get("status") if isinstance(qa, dict) else None
    gui_seed_status = gui_seed.get("status") if isinstance(gui_seed, dict) else None
    corpus_status = corpus.get("status") if isinstance(corpus, dict) else None
    corpus_summary = corpus.get("summary", {}) if isinstance(corpus, dict) and isinstance(corpus.get("summary"), dict) else {}
    corpus_options = corpus.get("options", {}) if isinstance(corpus, dict) and isinstance(corpus.get("options"), dict) else {}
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
    phase111_outputs = (
        phase111_manifest.get("outputs", {})
        if isinstance(phase111_manifest, dict) and isinstance(phase111_manifest.get("outputs"), dict)
        else {}
    )
    phase111_pipeline_summary = _read_json(Path(str(phase111_outputs.get("phase111_pipeline_summary")))) if phase111_outputs.get("phase111_pipeline_summary") else None
    phase111_summary = (
        phase111_pipeline_summary.get("summary", {})
        if isinstance(phase111_pipeline_summary, dict) and isinstance(phase111_pipeline_summary.get("summary"), dict)
        else {}
    )
    return {
        "release_qa_report": str(release_qa_report) if release_qa_report else "",
        "release_qa_status": qa_status,
        "release_qa_passed": qa_status == "PASS" if qa_status else None,
        "clean_smoke_ok": _bool_from_report(qa, ["clean_smoke", "ok"]),
        "clean_smoke_stack_count": (
            qa.get("clean_smoke", {}).get("payload", {}).get("stack_count")
            if isinstance(qa, dict)
            else None
        ),
        "manifest_path": str(manifest_path) if manifest_path else "",
        "manifest_smoke_ok": _bool_from_report(manifest, ["smoke", "ok"]),
        "manifest_smoke_skipped": (
            manifest.get("smoke", {}).get("skipped") if isinstance(manifest, dict) else None
        ),
        "manifest_exe_sha256": (
            manifest.get("executable", {}).get("sha256") if isinstance(manifest, dict) else None
        ),
        "gui_seed_smoke_report": str(gui_seed_smoke_report) if gui_seed_smoke_report else "",
        "gui_seed_smoke_passed": gui_seed_status == "PASS" if gui_seed_status else None,
        "gui_seed_smoke_case_count": (
            gui_seed.get("summary", {}).get("case_count") if isinstance(gui_seed, dict) else None
        ),
        "gui_seed_smoke_failed": (
            gui_seed.get("summary", {}).get("failed") if isinstance(gui_seed, dict) else None
        ),
        "gui_seed_smoke_failed_cases": (
            gui_seed.get("summary", {}).get("failed_cases") if isinstance(gui_seed, dict) else None
        ),
        "docx_corpus_qa_report": str(docx_corpus_qa_report) if docx_corpus_qa_report else "",
        "docx_corpus_qa_passed": corpus_status == "PASS" if corpus_status else None,
        "docx_corpus_qa_processed": corpus_summary.get("processed") if isinstance(corpus, dict) else None,
        "docx_corpus_qa_failed": corpus_summary.get("failed") if isinstance(corpus, dict) else None,
        "docx_corpus_qa_discovered": corpus_summary.get("discovered_docx") if isinstance(corpus, dict) else None,
        "docx_corpus_qa_mode": corpus.get("mode") if isinstance(corpus, dict) else None,
        "docx_corpus_qa_template_first": corpus_options.get("template_first_rebuild") if isinstance(corpus, dict) else None,
        "docx_corpus_qa_visual_status_counts": corpus_summary.get("visual_status_counts") if isinstance(corpus, dict) else None,
        "docx_corpus_qa_pdf_gate_status_counts": corpus_summary.get("pdf_gate_status_counts") if isinstance(corpus, dict) else None,
        "docx_corpus_qa_original_hash_unchanged": corpus_summary.get("original_hash_unchanged") if isinstance(corpus, dict) else None,
        "docx_corpus_qa_diagnostic_bundle_count": corpus_summary.get("diagnostic_bundle_count") if isinstance(corpus, dict) else None,
        "docx_corpus_qa_diagnostic_bundle_redacted_count": corpus_summary.get("diagnostic_bundle_redacted_count") if isinstance(corpus, dict) else None,
        "phase110_latest_output": str(phase110_latest_output) if phase110_latest_output else "",
        "phase110_latest_output_passed": (
            phase110_manifest.get("mode") == "phase110_template_skeleton"
            and phase110_manifest.get("status") == "completed"
            and phase110_manifest.get("deliverable") is True
            and phase110.get("acceptance_status") == "PASS"
            and phase110.get("pdf_gate_status") == "PASS"
            and phase110.get("section_judgment_complete") is True
            and int(phase110.get("parity_blocking_count") or 0) == 0
            if isinstance(phase110_manifest, dict)
            else None
        ),
        "phase110_acceptance_status": phase110.get("acceptance_status") if isinstance(phase110_manifest, dict) else None,
        "phase110_pdf_gate_status": phase110.get("pdf_gate_status") if isinstance(phase110_manifest, dict) else None,
        "phase110_section_node_count": phase110.get("section_node_count") if isinstance(phase110_manifest, dict) else None,
        "phase110_judged_section_node_count": phase110.get("judged_section_node_count") if isinstance(phase110_manifest, dict) else None,
        "phase110_missing_section_judgment_count": (
            phase110.get("missing_section_judgment_count", phase110.get("section_judgment_missing"))
            if isinstance(phase110_manifest, dict)
            else None
        ),
        "phase110_parity_blocking_count": phase110.get("parity_blocking_count") if isinstance(phase110_manifest, dict) else None,
        "phase111_latest_output": str(phase111_latest_output) if phase111_latest_output else "",
        "phase111_latest_output_passed": (
            phase111_manifest.get("mode") == "phase111_ai_first"
            and phase111_manifest.get("status") == "completed"
            and phase111_manifest.get("deliverable") is True
            and phase111.get("pipeline_status") == "PASS"
            and phase111.get("package_validation_status") == "PASS"
            and phase111.get("render_status") == "PASS"
            and phase111.get("structural_qa_status") == "PASS"
            and phase111.get("visual_qa_status") == "PASS"
            and phase111.get("ai_mode") == "gemini"
            and phase111.get("cover_mapping_mode") == "gemini"
            if isinstance(phase111_manifest, dict)
            else None
        ),
        "phase111_pipeline_status": phase111.get("pipeline_status") if isinstance(phase111_manifest, dict) else None,
        "phase111_package_validation_status": phase111.get("package_validation_status") if isinstance(phase111_manifest, dict) else None,
        "phase111_render_status": phase111.get("render_status") if isinstance(phase111_manifest, dict) else None,
        "phase111_structural_qa_status": phase111.get("structural_qa_status") if isinstance(phase111_manifest, dict) else None,
        "phase111_visual_qa_status": phase111.get("visual_qa_status") if isinstance(phase111_manifest, dict) else None,
        "phase111_gemini_visual_qa_status": phase111.get("gemini_visual_qa_status") if isinstance(phase111_manifest, dict) else None,
        "phase111_ai_mode": phase111.get("ai_mode") if isinstance(phase111_manifest, dict) else None,
        "phase111_cover_mapping_mode": phase111.get("cover_mapping_mode") if isinstance(phase111_manifest, dict) else None,
        "phase111_cover_mapping_source": phase111_summary.get("cover_mapping_source") if isinstance(phase111_manifest, dict) else None,
        "phase111_front_template_mode": phase111.get("front_template_mode") if isinstance(phase111_manifest, dict) else None,
        "phase111_pdf_export_ok": phase111_summary.get("pdf_export_ok") if isinstance(phase111_manifest, dict) else None,
        "phase111_table_count": phase111_summary.get("table_count") if isinstance(phase111_manifest, dict) else None,
        "phase111_image_count": phase111_summary.get("image_count") if isinstance(phase111_manifest, dict) else None,
    }


def _checkbox(label: str, detail: str = "") -> str:
    if detail:
        return f"- [ ] {label}\n  - 记录：{detail}"
    return f"- [ ] {label}"


def render_checklist(
    *,
    app_path: str,
    release_qa_report: Path | None = None,
    manifest_path: Path | None = None,
    tester_name: str = "",
    version: str = "0.1.0",
    installer_path: str = "",
    gui_seed_smoke_report: Path | None = Path("build") / "gui-manual-qa-smoke-report.json",
    docx_corpus_qa_report: Path | None = Path("build") / "docx-corpus-qa-report.json",
    phase110_latest_output: Path | None = DEFAULT_PHASE110_LATEST_OUTPUT,
    phase111_latest_output: Path | None = DEFAULT_PHASE111_LATEST_OUTPUT,
) -> str:
    statuses = _load_statuses(
        release_qa_report,
        manifest_path,
        gui_seed_smoke_report,
        docx_corpus_qa_report,
        phase110_latest_output,
        phase111_latest_output,
    )
    lines: list[str] = [
        "# Thesis Format Tool 手工发布验收清单",
        "",
        f"- 版本：`{version}`",
        f"- 生成时间 UTC：`{datetime.now(timezone.utc).isoformat()}`",
        f"- 测试人员：`{tester_name or '未填写'}`",
        f"- 应用入口：`{app_path}`",
        f"- 安装器：`{installer_path or '未使用 / 未生成'}`",
        "",
        "## 0. 自动发布 QA 摘要",
        "",
        "| 项目 | 状态 | 证据 |",
        "|---|---:|---|",
        f"| release QA report | {_status_icon(statuses['release_qa_passed'])} | `{statuses['release_qa_report'] or '未提供'}` |",
        f"| clean-directory smoke | {_status_icon(statuses['clean_smoke_ok'])} | stack_count=`{statuses['clean_smoke_stack_count']}` |",
        f"| manifest smoke | {_status_icon(statuses['manifest_smoke_ok'])} | skipped=`{statuses['manifest_smoke_skipped']}` |",
        f"| EXE SHA256 | {_status_icon(bool(statuses['manifest_exe_sha256']) if statuses['manifest_exe_sha256'] else None)} | `{statuses['manifest_exe_sha256'] or '未读取'}` |",
        f"| GUI seed workflow smoke | {_status_icon(statuses['gui_seed_smoke_passed'])} | `{statuses['gui_seed_smoke_report'] or '未提供'}`; cases=`{statuses['gui_seed_smoke_case_count']}`, failed=`{statuses['gui_seed_smoke_failed']}`, failed_cases=`{statuses['gui_seed_smoke_failed_cases']}` |",
        f"| local DOCX corpus QA | {_status_icon(statuses['docx_corpus_qa_passed'])} | `{statuses['docx_corpus_qa_report'] or '未提供'}`; mode=`{statuses['docx_corpus_qa_mode']}`, template_first=`{statuses['docx_corpus_qa_template_first']}`, discovered=`{statuses['docx_corpus_qa_discovered']}`, processed=`{statuses['docx_corpus_qa_processed']}`, failed=`{statuses['docx_corpus_qa_failed']}` |",
        f"| Phase110 latest-output | {_status_icon(statuses['phase110_latest_output_passed'])} | `{statuses['phase110_latest_output'] or '未提供'}`; acceptance=`{statuses['phase110_acceptance_status']}`, pdf_gate=`{statuses['phase110_pdf_gate_status']}`, sections=`{statuses['phase110_judged_section_node_count']}/{statuses['phase110_section_node_count']}`, missing=`{statuses['phase110_missing_section_judgment_count']}`, parity_blocking=`{statuses['phase110_parity_blocking_count']}` |",
        f"| Phase111 latest-output | {_status_icon(statuses['phase111_latest_output_passed'])} | `{statuses['phase111_latest_output'] or '未提供'}`; pipeline=`{statuses['phase111_pipeline_status']}`, structural=`{statuses['phase111_structural_qa_status']}`, visual=`{statuses['phase111_visual_qa_status']}`, gemini_visual=`{statuses['phase111_gemini_visual_qa_status']}`, cover=`{statuses['phase111_cover_mapping_source']}`, objects=`{statuses['phase111_table_count']}/{statuses['phase111_image_count']}` |",
        f"| real DOCX PDF/visual gate | {_status_icon(statuses['docx_corpus_qa_original_hash_unchanged'])} | pdf_gate=`{statuses['docx_corpus_qa_pdf_gate_status_counts'] or {}}`, visual=`{statuses['docx_corpus_qa_visual_status_counts'] or {}}`, original_hash_unchanged=`{statuses['docx_corpus_qa_original_hash_unchanged']}` |",
        f"| diagnostic bundle privacy | {_status_icon((statuses['docx_corpus_qa_diagnostic_bundle_count'] == statuses['docx_corpus_qa_diagnostic_bundle_redacted_count']) if statuses['docx_corpus_qa_diagnostic_bundle_count'] else None)} | redacted=`{statuses['docx_corpus_qa_diagnostic_bundle_redacted_count']}/{statuses['docx_corpus_qa_diagnostic_bundle_count']}` |",
        "",
        "> 若任一自动 QA 项为 ❌，不要进入普通用户验收；先交回开发处理。",
        "",
        "## 1. 环境准备",
        "",
        _checkbox("在一台普通 Windows 用户环境中测试，避免直接在源码开发目录中测试。"),
        _checkbox("确认没有使用真实论文全文作为公开截图或外发材料。"),
        _checkbox("如已运行本地真实 DOCX 语料 QA，确认清单第 0 节显示 processed/failed 统计；不要附带或外发语料文件内容。"),
        _checkbox("如需要模型功能，确认 `.env` 或环境变量已配置，但不要记录 API Key。"),
        _checkbox("确认原始模板 DOCX 与论文 DOCX 有备份。"),
        "",
        "## 2. 启动与基础界面",
        "",
        _checkbox("双击启动应用，窗口标题显示“论文格式检查与自动修订工具”。"),
        _checkbox("启动后没有出现多余控制台黑窗或 Python 报错窗口。"),
        _checkbox("欢迎页文案可理解，普通用户能找到开始按钮。"),
        _checkbox("可进入设置/历史页面，并能返回主流程。"),
        "",
        "## 3. 文件选择与仅检查模式",
        "",
        _checkbox("选择模板 DOCX、论文 DOCX、输出目录。"),
        _checkbox("选择“仅检查格式”或等效选项后开始处理。"),
        _checkbox("如启用“智能修订建议”，确认会使用 `.env` 中的模型配置；未配置或模型不可用时可降级到规则模式，界面不显示 API Key。"),
        _checkbox("处理进度页有阶段提示，界面没有卡死。"),
        _checkbox("完成后生成 HTML/JSON 报告。"),
        _checkbox("仅检查模式不生成 `formatted.docx`。"),
        _checkbox("结果页能打开 HTML 报告和输出目录。"),
        "",
        "## 4. 自动修订与交付文件",
        "",
        _checkbox("选择“检查并自动修订”或等效选项后开始处理。"),
        _checkbox("如选择 Phase111 AI-first Markdown 实验模式，确认界面显示 Gemini/视觉证据相关说明；完成后输出目录存在 `latest-output.json`、`phase111_pipeline_summary.json`、`formatted.docx` 和 `formatted.pdf`。"),
        _checkbox("如使用 Phase111，确认自动 QA 摘要显示 pipeline/package/render/structural/visual 均通过，cover mapping 来源为 Gemini，前置页策略为 reference-cover-first。"),
        _checkbox("完成后生成 `formatted.docx`。"),
        _checkbox("如使用 Phase110 默认路线，确认输出目录存在 `latest-output.json`，其中 acceptance=PASS、PDF Gate=PASS、章节/小节判断完整且 parity_blocking=0。"),
        _checkbox("原始论文 DOCX 未被覆盖。"),
        _checkbox("结果页“打开格式化论文”按钮可用并能打开文件。"),
        _checkbox("结果页“查看对比摘要”按钮可用，摘要用普通用户能理解的语言说明修改前后差异。"),
        _checkbox("结果页能按每个位置展示结构化修改摘要，至少包含位置、对象类型、动作、修改前/后、执行/评审状态，且不暴露 OOXML、Prompt 或 API Key。"),
        _checkbox("结果页“导出位置摘要”按钮可用并生成 `position-summary.md`，用于记录需复核的特定位置；文件不包含 OOXML、Prompt、API Key 或论文全文。"),
        _checkbox("结果页“生成回滚副本”按钮可用，点击后生成 `rollback-all.docx`，且不覆盖原始论文或 `formatted.docx`。"),
        _checkbox("如未安装 LibreOffice，结果页“页面预览/PDF”能力显示为禁用，并给出清晰提示；如已安装，点击后生成并打开 PDF 预览文件。"),
        _checkbox("报告中能看到修改摘要、规则检查结果、警告/阻断数量。"),
        _checkbox("HTML 报告中的问题位置与修改/跳过项能通过同一 `position_id` 锚点互相定位，用户不需要查看 JSON 或 OOXML。"),
        "",
        "## 5. 人工评审流程",
        "",
        _checkbox("使用包含低置信度/需确认项的样例论文触发人工评审。"),
        _checkbox("评审页展示位置、原文预览、建议动作、原因和风险等级。"),
        _checkbox("分别验证接受建议、应用到类似项、改为正文/其他角色、跳过至少一种决策。"),
        _checkbox("使用“应用到类似项”后，报告/对比摘要能看到同类项被人工确认，且没有把对象级安全确认错误改成样式修改。"),
        _checkbox("人工评审暂停期间关闭/返回后，可在设置页点击“继续最近待评审任务”恢复评审。"),
        _checkbox("提交评审后流程能继续完成。"),
        _checkbox("报告中能看到人工确认记录和跳过项。"),
        "",
        "## 6. 审阅版 DOCX",
        "",
        _checkbox("启用“生成审阅版”选项。"),
        _checkbox("完成后生成 `review.docx`。"),
        _checkbox("结果页“打开审阅版”按钮可用。"),
        _checkbox("Word 中能看到批注或审阅标记，且不会替换原文件。"),
        _checkbox("Word 批注中能看到与 HTML 报告/`position-summary.md` 一致的位置说明和 `position_id` 编号，便于定位同一问题位置。"),
        "",
        "## 7. 设置、历史、诊断与隐私",
        "",
        _checkbox("设置页能刷新环境状态。"),
        _checkbox("设置页“Provider 能力”区能显示 DeepSeek 文本 Agent、Gemini 视觉审核、Word COM、LibreOffice 与 PDF Gate 状态。"),
        _checkbox("点击“重新检测能力”后能更新最近检测时间和可用/降级说明，界面不显示 API Key、鉴权头、令牌或环境变量原值。"),
        _checkbox("若未安装 Word，“尝试刷新目录/域”选项被禁用或提交后被安全跳过；若已安装 Word，则记录刷新结果。"),
        _checkbox("历史任务列表能显示最近任务。"),
        _checkbox("点击“从最近任务重新生成”后创建新任务/新输出，不覆盖历史任务或原始论文。"),
        _checkbox("模板库能显示最近使用模板或为空状态。"),
        _checkbox("导出诊断包成功。"),
        _checkbox("设置页能列出已导出的诊断包，并能删除诊断包文件和记录。"),
        _checkbox("诊断包说明不包含 API Key、论文全文、完整 Prompt 或原始 OOXML。"),
        _checkbox("清理缓存文件只删除缓存/冒烟目录，不删除 SQLite 数据库、诊断 ZIP、用户原始 DOCX 或工作流输出目录。"),
        _checkbox("清理历史/模板记录按钮行为符合提示，不误删用户原始 DOCX。"),
        "",
        "## 8. 失败恢复",
        "",
        _checkbox("启动较长任务后点击取消，进度页进入“正在安全取消”或等效状态，最终保留原始文件并提供重试/返回入口。"),
        _checkbox("用错误文件路径、损坏 DOCX 或不可写输出目录触发失败。"),
        _checkbox("失败页说明清楚，并提示原文件未被覆盖。"),
        _checkbox("若出现阻断性校验问题，报告/结果页明确标记输出不可交付。"),
        _checkbox("可返回文件选择页修正输入。"),
        _checkbox("Phase111 模型/配置失败时，失败页明确提示检查 ZA_GEMINI 配置或改用 Phase110，并显示“返回处理选项”入口。"),
        _checkbox("点击“返回处理选项”后保留当前文件选择，重新刷新 Gemini 配置状态，可切换到推荐的 Phase110 模板骨架重建后重试。"),
        _checkbox("损坏 DOCX 风险错误不显示“返回处理选项”，只允许返回文件选择并建议诊断，避免在错误输入上反复切换模式。"),
        _checkbox("可使用重试按钮重新开始新任务。"),
        "",
        "## 9. 安装器场景（如适用）",
        "",
        _checkbox("安装器能正常安装到普通用户目录。"),
        _checkbox("开始菜单/桌面快捷方式能启动应用。"),
        _checkbox("卸载后程序文件被移除，用户数据目录按预期保留或清理。"),
        _checkbox("若发布签名安装器，签名验证通过且 Windows 不显示未知发布者。"),
        "",
        "## 10. 验收结论",
        "",
        "- [ ] 通过，可发布给下一批测试用户。",
        "- [ ] 有条件通过，需记录已知问题。",
        "- [ ] 不通过，阻止发布。",
        "",
        "### 问题记录",
        "",
        "| 编号 | 页面/步骤 | 现象 | 复现文件 | 严重程度 | 处理结论 |",
        "|---|---|---|---|---|---|",
        "| 1 |  |  |  |  |  |",
        "| 2 |  |  |  |  |  |",
        "",
        "### 签字",
        "",
        "- 测试人员：",
        "- 日期：",
        "- 发布负责人：",
        "",
    ]
    return "\n".join(lines)


def write_checklist(
    *,
    output_path: Path,
    app_path: str,
    release_qa_report: Path | None = None,
    manifest_path: Path | None = None,
    tester_name: str = "",
    version: str = "0.1.0",
    installer_path: str = "",
    gui_seed_smoke_report: Path | None = Path("build") / "gui-manual-qa-smoke-report.json",
    docx_corpus_qa_report: Path | None = Path("build") / "docx-corpus-qa-report.json",
    phase110_latest_output: Path | None = DEFAULT_PHASE110_LATEST_OUTPUT,
    phase111_latest_output: Path | None = DEFAULT_PHASE111_LATEST_OUTPUT,
) -> str:
    text = render_checklist(
        app_path=app_path,
        release_qa_report=release_qa_report,
        manifest_path=manifest_path,
        tester_name=tester_name,
        version=version,
        installer_path=installer_path,
        gui_seed_smoke_report=gui_seed_smoke_report,
        docx_corpus_qa_report=docx_corpus_qa_report,
        phase110_latest_output=phase110_latest_output,
        phase111_latest_output=phase111_latest_output,
    )
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(text, encoding="utf-8")
    return text


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate a manual desktop release QA checklist.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--app-path", default=str(Path("dist") / "ThesisFormatTool" / "ThesisFormatTool.exe"))
    parser.add_argument("--release-qa-report", type=Path, default=Path("build") / "release-qa-report.json")
    parser.add_argument("--manifest", type=Path, default=Path("dist") / "ThesisFormatTool" / "release-manifest.json")
    parser.add_argument("--tester-name", default="")
    parser.add_argument("--version", default="0.1.0")
    parser.add_argument("--installer-path", default="")
    parser.add_argument("--gui-seed-smoke-report", type=Path, default=Path("build") / "gui-manual-qa-smoke-report.json")
    parser.add_argument("--docx-corpus-qa-report", type=Path, default=Path("build") / "docx-corpus-qa-report.json")
    parser.add_argument("--phase110-latest-output", type=Path, default=DEFAULT_PHASE110_LATEST_OUTPUT)
    parser.add_argument("--phase111-latest-output", type=Path, default=DEFAULT_PHASE111_LATEST_OUTPUT)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    write_checklist(
        output_path=args.output,
        app_path=args.app_path,
        release_qa_report=args.release_qa_report,
        manifest_path=args.manifest,
        tester_name=args.tester_name,
        version=args.version,
        installer_path=args.installer_path,
        gui_seed_smoke_report=args.gui_seed_smoke_report,
        docx_corpus_qa_report=args.docx_corpus_qa_report,
        phase110_latest_output=args.phase110_latest_output,
        phase111_latest_output=args.phase111_latest_output,
    )
    print(
        "MANUAL_QA_CHECKLIST_OK "
        + json.dumps({"output": str(args.output), "version": args.version}, ensure_ascii=False, sort_keys=True)
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
