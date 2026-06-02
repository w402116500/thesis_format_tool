"""Aggregate final release acceptance evidence for the desktop client.

This gate ties together the existing packaging outputs:

- release manifest + SHA256SUMS
- clean-directory release QA
- GUI manual QA seed workflow smoke
- real DOCX corpus regression evidence
- GUI manual QA handoff/checklist
- privacy scan over the evidence artifacts

It produces one JSON and one Markdown summary for release engineering.  The
summary intentionally stores only statuses, counts, hashes, and local evidence
paths; it does not copy DOCX contents, database rows, model payloads, API keys,
or raw OOXML.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


if __package__ in {None, ""}:  # pragma: no cover - script-path execution support
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.packaging.release_manifest import sha256_file


DEFAULT_RELEASE_QA_REPORT = Path("build") / "release-qa-report.json"
DEFAULT_MANIFEST = Path("dist") / "ThesisFormatTool" / "release-manifest.json"
DEFAULT_GUI_SEED_SMOKE = Path("build") / "gui-manual-qa-smoke-report.json"
DEFAULT_DOCX_CORPUS_QA = Path("build") / "docx-corpus-qa-report.json"
DEFAULT_PHASE111_DOCX_CORPUS_QA = (
    Path("build") / "phase111-corpus-real-transformer-fixed-nogemini-visual" / "report.json"
)
DEFAULT_PHASE110_LATEST_OUTPUT = Path("build") / "phase110-release-real" / "latest-output.json"
DEFAULT_PHASE111_LATEST_OUTPUT = Path("build") / "phase111-workflow-check-real" / "latest-output.json"
DEFAULT_HANDOFF_JSON = Path("build") / "gui-manual-qa" / "handoff.json"
DEFAULT_CHECKLIST = Path("build") / "manual-release-qa-checklist.md"
DEFAULT_OUTPUT_JSON = Path("build") / "release-acceptance.json"
DEFAULT_OUTPUT_MD = Path("build") / "release-acceptance.md"

PHASE110_DELIVERY_MANIFEST_SCHEMA = "workflow_delivery_manifest.v1"
PHASE110_RELEASE_MODE = "phase110_template_skeleton"
PHASE111_RELEASE_MODE = "phase111_ai_first"

REQUIRED_PRIVACY_EXCLUDES = {
    "api_keys",
    "env_values",
    "full_thesis_text",
    "full_prompts",
    "raw_ooxml",
}

# Token rules intentionally avoid broad labels such as "API Key" or "Prompt",
# because the checklist must be allowed to say that those things are excluded.
PRIVACY_TOKEN_RULES: tuple[tuple[str, str], ...] = (
    ("chat_model_api_key", "model-secret-env-name"),
    ("za_gemini_api_key", "visual-secret-env-name"),
    ("secret-value", "known-test-secret"),
    ("authorization:", "authorization-header"),
    ("bearer ", "bearer-token"),
    ("x-goog-api-key", "provider-key-header"),
    ("sk-", "openai-style-secret"),
    ("<w:", "raw-wordprocessingml"),
    ("</w:", "raw-wordprocessingml"),
    ("<pkg:", "raw-package-xml"),
    ("word/document.xml", "raw-docx-package-path"),
    ("base64,", "inline-base64-payload"),
    ("data:image", "inline-image-payload"),
    ("data:application/pdf", "inline-pdf-payload"),
    ("-----begin private key-----", "private-key-material"),
)


@dataclass(frozen=True)
class ReleaseAcceptanceOptions:
    release_qa_report: Path | None = DEFAULT_RELEASE_QA_REPORT
    manifest_path: Path | None = DEFAULT_MANIFEST
    gui_seed_smoke_report: Path | None = DEFAULT_GUI_SEED_SMOKE
    docx_corpus_qa_report: Path | None = DEFAULT_DOCX_CORPUS_QA
    phase111_docx_corpus_qa_report: Path | None = DEFAULT_PHASE111_DOCX_CORPUS_QA
    phase110_latest_output_path: Path | None = DEFAULT_PHASE110_LATEST_OUTPUT
    phase111_latest_output_path: Path | None = DEFAULT_PHASE111_LATEST_OUTPUT
    handoff_json_path: Path | None = DEFAULT_HANDOFF_JSON
    checklist_path: Path | None = DEFAULT_CHECKLIST
    output_json_path: Path = DEFAULT_OUTPUT_JSON
    output_markdown_path: Path | None = DEFAULT_OUTPUT_MD
    installer_path: Path | None = None
    require_installer: bool = False
    allow_skipped_smoke: bool = False
    allow_missing_docx_corpus: bool = False
    allow_missing_phase111_docx_corpus: bool = False
    allow_missing_phase110_latest_output: bool = False
    allow_missing_phase111_latest_output: bool = False
    allow_missing_handoff: bool = False


def run_release_acceptance(options: ReleaseAcceptanceOptions) -> dict[str, Any]:
    """Write and return the final release acceptance report."""

    release_qa = _read_optional_json(options.release_qa_report)
    manifest = _read_optional_json(options.manifest_path)
    gui_seed = _read_optional_json(options.gui_seed_smoke_report)
    corpus = _read_optional_json(options.docx_corpus_qa_report)
    phase111_corpus = _read_optional_json(options.phase111_docx_corpus_qa_report)
    phase110_latest_output = _read_optional_json(options.phase110_latest_output_path)
    phase111_latest_output = _read_optional_json(options.phase111_latest_output_path)
    handoff = _read_optional_json(options.handoff_json_path)
    checklist_text = _read_optional_text(options.checklist_path)

    checks: list[dict[str, Any]] = []
    checks.extend(_release_qa_checks(options, release_qa))
    checks.extend(_manifest_checks(options, manifest))
    checks.extend(_gui_seed_checks(options, gui_seed))
    checks.extend(_docx_corpus_checks(options, corpus))
    checks.extend(_phase111_docx_corpus_checks(options, phase111_corpus))
    checks.extend(_phase110_latest_output_checks(options, phase110_latest_output))
    checks.extend(_phase111_latest_output_checks(options, phase111_latest_output))
    checks.extend(_handoff_checks(options, handoff))
    checks.extend(_checklist_checks(options, checklist_text))
    checks.extend(_installer_checks(options))

    privacy_scan = _scan_privacy(
        [
            options.release_qa_report,
            options.manifest_path,
            _checksum_path(options.manifest_path, manifest),
            options.gui_seed_smoke_report,
            options.docx_corpus_qa_report,
            options.phase111_docx_corpus_qa_report,
            options.phase110_latest_output_path,
            *_phase110_privacy_evidence_paths(options.phase110_latest_output_path, phase110_latest_output),
            options.phase111_latest_output_path,
            *_phase111_privacy_evidence_paths(options.phase111_latest_output_path, phase111_latest_output),
            options.handoff_json_path,
            options.checklist_path,
        ]
    )
    checks.append(
        _check(
            "privacy_scan",
            privacy_scan["ok"],
            "发布验收证据未发现密钥、模型载荷、raw OOXML 或 inline base64",
            scanned=privacy_scan["scanned"],
            issues=privacy_scan["issues"],
        )
    )

    status = "PASS" if all(item["ok"] for item in checks if item.get("required", True)) else "FAIL"
    report: dict[str, Any] = {
        "schema_version": 1,
        "kind": "release_acceptance",
        "status": status,
        "created_at_utc": _utc_now(),
        "paths": _paths_summary(options),
        "summaries": {
            "release_qa": _release_qa_summary(release_qa),
            "manifest": _manifest_summary(manifest),
            "gui_seed_smoke": _gui_seed_summary(gui_seed),
            "docx_corpus_qa": _docx_corpus_summary(corpus),
            "phase111_docx_corpus_qa": _docx_corpus_summary(phase111_corpus),
            "phase110_latest_output": _phase110_latest_output_summary(phase110_latest_output),
            "phase111_latest_output": _phase111_latest_output_summary(phase111_latest_output),
            "handoff": _handoff_summary(handoff),
            "installer": _installer_summary(options),
        },
        "checks": checks,
        "privacy_scan": privacy_scan,
        "next_steps": _next_steps(status),
        "privacy": {
            "excludes": [
                "api_keys",
                "env_values",
                "full_thesis_text",
                "model_instructions",
                "provider_request_bodies",
                "raw_ooxml",
                "inline_pdf_or_image_payloads",
                "sqlite_databases",
                "docx_binaries",
            ],
            "note": "This report stores evidence statuses/counts/hashes only; local paths are for release engineering traceability.",
        },
    }

    _write_json(options.output_json_path, report)
    if options.output_markdown_path:
        options.output_markdown_path.parent.mkdir(parents=True, exist_ok=True)
        options.output_markdown_path.write_text(_render_markdown(report), encoding="utf-8")
    return report


def _release_qa_checks(options: ReleaseAcceptanceOptions, report: dict[str, Any] | None) -> list[dict[str, Any]]:
    checks = [
        _check(
            "release_qa_report_exists",
            bool(options.release_qa_report and options.release_qa_report.is_file()),
            "clean-directory release QA 报告存在",
            path=_path_text(options.release_qa_report),
        )
    ]
    if not report:
        checks.append(_check("release_qa_status", False, "release QA 报告可读取且状态为 PASS"))
        return checks

    clean_smoke = report.get("clean_smoke") if isinstance(report.get("clean_smoke"), dict) else {}
    report_checks = report.get("checks") if isinstance(report.get("checks"), list) else []
    privacy = report.get("privacy") if isinstance(report.get("privacy"), dict) else {}
    checks.extend(
        [
            _check("release_qa_status", report.get("status") == "PASS", "release QA 状态为 PASS", actual=report.get("status")),
            _check(
                "release_qa_all_checks_passed",
                all(bool(item.get("ok")) for item in report_checks if isinstance(item, dict)) and bool(report_checks),
                "release QA 内部检查项全部通过",
                check_count=len(report_checks),
            ),
            _check(
                "release_qa_clean_smoke",
                _smoke_ok(clean_smoke, allow_skipped=options.allow_skipped_smoke),
                "洁净目录 EXE smoke 成功且未跳过",
                skipped=clean_smoke.get("skipped"),
                smoke_ok=clean_smoke.get("ok"),
            ),
            _check(
                "release_qa_privacy_excludes",
                REQUIRED_PRIVACY_EXCLUDES.issubset(set(_as_str_list(privacy.get("excludes")))),
                "release QA 声明排除密钥、全文、模型指令和 raw OOXML",
            ),
        ]
    )
    return checks


def _manifest_checks(options: ReleaseAcceptanceOptions, manifest: dict[str, Any] | None) -> list[dict[str, Any]]:
    checks = [
        _check(
            "release_manifest_exists",
            bool(options.manifest_path and options.manifest_path.is_file()),
            "release-manifest.json 存在",
            path=_path_text(options.manifest_path),
        )
    ]
    if not manifest:
        checks.append(_check("release_manifest_schema", False, "manifest 可读取且 schema_version=1"))
        return checks

    executable = manifest.get("executable") if isinstance(manifest.get("executable"), dict) else {}
    smoke = manifest.get("smoke") if isinstance(manifest.get("smoke"), dict) else {}
    privacy = manifest.get("privacy") if isinstance(manifest.get("privacy"), dict) else {}
    checksum_info = _verify_checksum(options.manifest_path, manifest)
    checks.extend(
        [
            _check("release_manifest_schema", manifest.get("schema_version") == 1, "manifest schema_version=1"),
            _check("manifest_exe_hash_present", bool(executable.get("sha256")), "manifest 记录 EXE SHA256"),
            _check(
                "manifest_build_smoke",
                _smoke_ok(smoke, allow_skipped=options.allow_skipped_smoke),
                "manifest 中构建 smoke 成功且未跳过",
                skipped=smoke.get("skipped"),
                smoke_ok=smoke.get("ok"),
                exit_code=smoke.get("exit_code"),
                payload_found=smoke.get("payload_found"),
            ),
            _check(
                "manifest_privacy_excludes",
                REQUIRED_PRIVACY_EXCLUDES.issubset(set(_as_str_list(privacy.get("excludes")))),
                "manifest 声明排除密钥、全文、模型指令和 raw OOXML",
            ),
            _check("checksum_file_exists", checksum_info["exists"], "SHA256SUMS.txt 存在", path=checksum_info["path"]),
            _check(
                "checksum_matches_manifest",
                checksum_info["matches_manifest"],
                "SHA256SUMS.txt 与 manifest EXE SHA256/文件名一致",
                checksum_name=checksum_info["checksum_name"],
                manifest_exe=checksum_info["manifest_exe"],
            ),
        ]
    )
    return checks


def _gui_seed_checks(options: ReleaseAcceptanceOptions, report: dict[str, Any] | None) -> list[dict[str, Any]]:
    checks = [
        _check(
            "gui_seed_smoke_report_exists",
            bool(options.gui_seed_smoke_report and options.gui_seed_smoke_report.is_file()),
            "GUI seed workflow smoke 报告存在",
            path=_path_text(options.gui_seed_smoke_report),
        )
    ]
    if not report:
        checks.append(_check("gui_seed_smoke_status", False, "GUI seed workflow smoke 状态为 PASS"))
        return checks

    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    checks.extend(
        [
            _check("gui_seed_smoke_status", report.get("status") == "PASS", "GUI seed workflow smoke 状态为 PASS"),
            _check(
                "gui_seed_smoke_cases",
                int(summary.get("case_count") or 0) >= 5 and int(summary.get("failed") or 0) == 0,
                "GUI seed smoke 覆盖 5 个核心路径且失败数为 0",
                case_count=summary.get("case_count"),
                failed=summary.get("failed"),
                failed_cases=summary.get("failed_cases"),
            ),
        ]
    )
    return checks


def _docx_corpus_checks(options: ReleaseAcceptanceOptions, report: dict[str, Any] | None) -> list[dict[str, Any]]:
    required = not options.allow_missing_docx_corpus
    exists = bool(options.docx_corpus_qa_report and options.docx_corpus_qa_report.is_file())
    checks = [
        _check(
            "docx_corpus_qa_report_exists",
            exists or not required,
            "真实 DOCX 回归报告存在",
            required=required,
            skipped=not exists and not required,
            path=_path_text(options.docx_corpus_qa_report),
        )
    ]
    if not report:
        checks.append(
            _check(
                "docx_corpus_qa_status",
                not required,
                "真实 DOCX 回归状态为 PASS",
                required=required,
                skipped=not required,
            )
        )
        return checks

    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    options_map = report.get("options") if isinstance(report.get("options"), dict) else {}
    results = report.get("results") if isinstance(report.get("results"), list) else []
    phase110_results = [
        item
        for item in results
        if isinstance(item, dict)
        and isinstance(item.get("delivery_manifest"), dict)
        and item["delivery_manifest"].get("recorded") is True
    ]
    phase111_results = [
        item
        for item in results
        if isinstance(item, dict)
        and isinstance(item.get("delivery_manifest"), dict)
        and item["delivery_manifest"].get("recorded") is True
        and isinstance(item.get("phase111"), dict)
    ]
    diag_count = summary.get("diagnostic_bundle_count")
    diag_redacted = summary.get("diagnostic_bundle_redacted_count")
    checks.extend(
        [
            _check("docx_corpus_qa_status", report.get("status") == "PASS", "真实 DOCX 回归状态为 PASS"),
            _check(
                "docx_corpus_rebuild_mode",
                (
                    report.get("mode") == PHASE110_RELEASE_MODE
                    and options_map.get("phase110_rebuild") is True
                )
                or (
                    report.get("mode") == "template_first_rebuild"
                    and options_map.get("template_first_rebuild") is True
                )
                or (
                    report.get("mode") == PHASE111_RELEASE_MODE
                    and options_map.get("phase111_rebuild") is True
                ),
                "真实 DOCX 回归使用 Phase110、Phase111 或兼容 Template-First Rebuild",
                mode=report.get("mode"),
                phase110_rebuild=options_map.get("phase110_rebuild"),
                phase111_rebuild=options_map.get("phase111_rebuild"),
                template_first=options_map.get("template_first_rebuild"),
            ),
            _check(
                "docx_corpus_processed_without_failures",
                int(summary.get("processed") or 0) > 0 and int(summary.get("failed") or 0) == 0,
                "真实 DOCX 回归至少处理 1 个样本且失败数为 0",
                processed=summary.get("processed"),
                failed=summary.get("failed"),
            ),
            _check(
                "docx_corpus_phase110_delivery_manifests",
                report.get("mode") != PHASE110_RELEASE_MODE
                or (
                    len(phase110_results) == int(summary.get("processed") or 0)
                    and phase110_results
                    and all(
                        item["delivery_manifest"].get("schema_version") == PHASE110_DELIVERY_MANIFEST_SCHEMA
                        and item["delivery_manifest"].get("mode") == PHASE110_RELEASE_MODE
                        and item["delivery_manifest"].get("status") == "completed"
                        and item["delivery_manifest"].get("deliverable") is True
                        and item["delivery_manifest"].get("section_judgment_complete") is True
                        and int(item["delivery_manifest"].get("parity_blocking_count") or 0) == 0
                        for item in phase110_results
                    )
                ),
                "Phase110 真实 DOCX 回归为每个样本记录可追踪交付 manifest",
                mode=report.get("mode"),
                processed=summary.get("processed"),
                phase110_delivery_manifest_count=len(phase110_results),
            ),
            _check(
                "docx_corpus_phase111_delivery_manifests",
                report.get("mode") != PHASE111_RELEASE_MODE
                or (
                    len(phase111_results) == int(summary.get("processed") or 0)
                    and phase111_results
                    and all(
                        item["delivery_manifest"].get("schema_version") == PHASE110_DELIVERY_MANIFEST_SCHEMA
                        and item["delivery_manifest"].get("mode") == PHASE111_RELEASE_MODE
                        and item["delivery_manifest"].get("status") == "completed"
                        and item["delivery_manifest"].get("deliverable") is True
                        and item["delivery_manifest"].get("phase111_pipeline_status") == "PASS"
                        and item["delivery_manifest"].get("phase111_structural_qa_status") == "PASS"
                        and item["delivery_manifest"].get("phase111_visual_qa_status") == "PASS"
                        and item["phase111"].get("pipeline_summary_recorded") is True
                        and item["phase111"].get("structural_qa_recorded") is True
                        and item["phase111"].get("visual_qa_recorded") is True
                        and item["phase111"].get("front_slot_profile_recorded") is True
                        and item["phase111"].get("toc_fallback_pageref_recorded") is True
                        and item["phase111"].get("front_slot_boundary_verified") is True
                        for item in phase111_results
                    )
                ),
                "Phase111 真实 DOCX 回归为每个样本记录可追踪交付 manifest、结构/视觉 QA、front-slot/TOC/boundary evidence",
                mode=report.get("mode"),
                processed=summary.get("processed"),
                phase111_delivery_manifest_count=len(phase111_results),
            ),
            _check(
                "docx_corpus_hashes_preserved",
                summary.get("original_hash_unchanged") is True and summary.get("template_hash_unchanged") is True,
                "原论文与模板 hash 均保持不变",
                original_hash_unchanged=summary.get("original_hash_unchanged"),
                template_hash_unchanged=summary.get("template_hash_unchanged"),
            ),
            _check(
                "docx_corpus_diagnostics_redacted",
                bool(diag_count) and diag_count == diag_redacted,
                "真实 DOCX 回归诊断包均通过脱敏检查",
                redacted=f"{diag_redacted}/{diag_count}",
            ),
            _check(
                "docx_corpus_blocking_not_deliverable",
                summary.get("blocking_not_deliverable") is True,
                "BLOCKING 输出不会被标记为可交付",
                blocking_not_deliverable=summary.get("blocking_not_deliverable"),
            ),
        ]
    )
    return checks


def _phase111_docx_corpus_checks(
    options: ReleaseAcceptanceOptions,
    report: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    required = not options.allow_missing_phase111_docx_corpus
    exists = bool(options.phase111_docx_corpus_qa_report and options.phase111_docx_corpus_qa_report.is_file())
    checks = [
        _check(
            "phase111_docx_corpus_qa_report_exists",
            exists or not required,
            "Phase111 真实 DOCX 回归报告存在",
            required=required,
            skipped=not exists and not required,
            path=_path_text(options.phase111_docx_corpus_qa_report),
        )
    ]
    if not report:
        checks.append(
            _check(
                "phase111_docx_corpus_qa_status",
                not required,
                "Phase111 真实 DOCX 回归状态为 PASS",
                required=required,
                skipped=not required,
            )
        )
        return checks

    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    options_map = report.get("options") if isinstance(report.get("options"), dict) else {}
    results = report.get("results") if isinstance(report.get("results"), list) else []
    phase111_results = [
        item
        for item in results
        if isinstance(item, dict)
        and isinstance(item.get("delivery_manifest"), dict)
        and item["delivery_manifest"].get("recorded") is True
        and isinstance(item.get("phase111"), dict)
    ]
    processed = int(summary.get("processed") or 0)
    diag_count = summary.get("diagnostic_bundle_count")
    diag_redacted = summary.get("diagnostic_bundle_redacted_count")
    checks.extend(
        [
            _check(
                "phase111_docx_corpus_qa_status",
                report.get("status") == "PASS",
                "Phase111 真实 DOCX 回归状态为 PASS",
                actual=report.get("status"),
            ),
            _check(
                "phase111_docx_corpus_rebuild_mode",
                report.get("mode") == PHASE111_RELEASE_MODE
                and options_map.get("phase111_rebuild") is True
                and options_map.get("phase111_ai_mode") == "gemini"
                and options_map.get("phase111_cover_mapping_mode") == "gemini",
                "Phase111 真实 DOCX 回归使用 Gemini AI-first Markdown 与 Gemini cover mapping",
                mode=report.get("mode"),
                phase111_rebuild=options_map.get("phase111_rebuild"),
                phase111_ai_mode=options_map.get("phase111_ai_mode"),
                phase111_cover_mapping_mode=options_map.get("phase111_cover_mapping_mode"),
            ),
            _check(
                "phase111_docx_corpus_processed_without_failures",
                processed > 0 and int(summary.get("failed") or 0) == 0,
                "Phase111 真实 DOCX 回归至少处理 1 个样本且失败数为 0",
                processed=summary.get("processed"),
                failed=summary.get("failed"),
            ),
            _check(
                "phase111_docx_corpus_delivery_manifests",
                len(phase111_results) == processed
                and bool(phase111_results)
                and all(_phase111_corpus_case_delivery_ok(item) for item in phase111_results),
                "Phase111 真实 DOCX 回归为每个样本记录可追踪交付 manifest、结构/视觉 QA、front-slot/TOC/boundary evidence",
                processed=summary.get("processed"),
                phase111_delivery_manifest_count=len(phase111_results),
            ),
            _check(
                "phase111_docx_corpus_gemini_cover_mapping",
                len(phase111_results) == processed
                and bool(phase111_results)
                and all(_phase111_corpus_case_gemini_cover_ok(item) for item in phase111_results),
                "Phase111 真实 DOCX 回归每个样本使用 Gemini 中间件和 reference-cover-first 封面映射",
                processed=summary.get("processed"),
                phase111_delivery_manifest_count=len(phase111_results),
            ),
            _check(
                "phase111_docx_corpus_boundary_policy_rendered",
                len(phase111_results) == processed
                and bool(phase111_results)
                and all(_phase111_corpus_case_boundary_policy_ok(item) for item in phase111_results),
                "Phase111 真实 DOCX 回归每个样本记录 renderer 消费的分页/分节策略",
                processed=summary.get("processed"),
                phase111_delivery_manifest_count=len(phase111_results),
            ),
            _check(
                "phase111_docx_corpus_content_lock_structure_evidence",
                len(phase111_results) == processed
                and bool(phase111_results)
                and all(_phase111_corpus_case_content_lock_structure_ok(item) for item in phase111_results),
                "Phase111 真实 DOCX 回归每个样本记录内容锁、结构索引、前置页 evidence 和确定性修复来源",
                processed=summary.get("processed"),
                phase111_delivery_manifest_count=len(phase111_results),
            ),
            _check(
                "phase111_docx_corpus_outputs_exist",
                len(phase111_results) == processed
                and bool(phase111_results)
                and all(_phase111_corpus_case_outputs_ok(item) for item in phase111_results),
                "Phase111 真实 DOCX 回归每个样本输出有效 formatted.docx 和 formatted.pdf",
                processed=summary.get("processed"),
                phase111_delivery_manifest_count=len(phase111_results),
            ),
            _check(
                "phase111_docx_corpus_hashes_preserved",
                summary.get("original_hash_unchanged") is True and summary.get("template_hash_unchanged") is True,
                "Phase111 真实 DOCX 回归保持原论文与模板 hash 不变",
                original_hash_unchanged=summary.get("original_hash_unchanged"),
                template_hash_unchanged=summary.get("template_hash_unchanged"),
            ),
            _check(
                "phase111_docx_corpus_diagnostics_redacted",
                diag_count == diag_redacted,
                "Phase111 真实 DOCX 回归诊断包均通过脱敏检查或未导出诊断包",
                redacted=f"{diag_redacted}/{diag_count}",
            ),
            _check(
                "phase111_docx_corpus_blocking_not_deliverable",
                summary.get("blocking_not_deliverable") is True,
                "Phase111 BLOCKING 输出不会被标记为可交付",
                blocking_not_deliverable=summary.get("blocking_not_deliverable"),
            ),
        ]
    )
    return checks


def _phase111_corpus_case_delivery_ok(item: dict[str, Any]) -> bool:
    manifest = item.get("delivery_manifest") if isinstance(item.get("delivery_manifest"), dict) else {}
    phase111 = item.get("phase111") if isinstance(item.get("phase111"), dict) else {}
    return (
        manifest.get("schema_version") == PHASE110_DELIVERY_MANIFEST_SCHEMA
        and manifest.get("mode") == PHASE111_RELEASE_MODE
        and manifest.get("status") == "completed"
        and manifest.get("deliverable") is True
        and manifest.get("phase111_pipeline_status") == "PASS"
        and manifest.get("phase111_structural_qa_status") == "PASS"
        and manifest.get("phase111_visual_qa_status") == "PASS"
        and manifest.get("phase111_official_gate_status") in {None, "PASS"}
        and manifest.get("phase111_content_lock_status") in {None, "PASS"}
        and manifest.get("phase111_structure_index_recorded") in {None, True}
        and manifest.get("phase111_front_section_evidence_recorded") in {None, True}
        and phase111.get("pipeline_summary_recorded") is True
        and phase111.get("structural_qa_recorded") is True
        and phase111.get("visual_qa_recorded") is True
        and phase111.get("content_lock_pass") in {None, True}
        and phase111.get("structure_index_evidence_recorded") in {None, True}
        and phase111.get("front_section_evidence_verified") in {None, True}
        and phase111.get("front_slot_profile_recorded") is True
        and phase111.get("toc_fallback_pageref_recorded") is True
        and phase111.get("front_slot_boundary_verified") is True
        and _int_or_none(phase111.get("toc_static_entry_count")) is not None
        and _int_or_none(phase111.get("toc_static_pageref_count")) is not None
        and _int_or_none(phase111.get("toc_bookmark_target_count")) is not None
        and _int_or_none(phase111.get("toc_static_entry_count")) >= 1
        and _int_or_none(phase111.get("toc_static_pageref_count")) >= _int_or_none(phase111.get("toc_static_entry_count"))
        and _int_or_none(phase111.get("toc_bookmark_target_count")) >= _int_or_none(phase111.get("toc_static_pageref_count"))
    )


def _phase111_corpus_case_gemini_cover_ok(item: dict[str, Any]) -> bool:
    manifest = item.get("delivery_manifest") if isinstance(item.get("delivery_manifest"), dict) else {}
    phase111 = item.get("phase111") if isinstance(item.get("phase111"), dict) else {}
    return (
        manifest.get("phase111_ai_mode") == "gemini"
        and manifest.get("phase111_cover_mapping_mode") == "gemini"
        and manifest.get("phase111_front_template_mode") == "reference_cover_ai_mapped"
        and phase111.get("ai_mode") == "gemini"
        and phase111.get("cover_mapping_mode") == "gemini"
        and phase111.get("cover_mapping_source") == "gemini"
        and phase111.get("cover_mapping_ai_status") == "PASS"
        and phase111.get("cover_mapping_status") == "PASS"
        and phase111.get("front_template_mode") == "reference_cover_ai_mapped"
    )


def _phase111_corpus_case_boundary_policy_ok(item: dict[str, Any]) -> bool:
    manifest = item.get("delivery_manifest") if isinstance(item.get("delivery_manifest"), dict) else {}
    phase111 = item.get("phase111") if isinstance(item.get("phase111"), dict) else {}
    return (
        bool(phase111.get("front_matter_boundary_policy"))
        and bool(phase111.get("body_start_break_policy"))
        and bool(phase111.get("between_chapters_boundary_policy"))
        and bool(phase111.get("reference_start_break_policy"))
        and manifest.get("phase111_front_matter_boundary_policy") == phase111.get("front_matter_boundary_policy")
        and manifest.get("phase111_body_start_break_policy") == phase111.get("body_start_break_policy")
        and manifest.get("phase111_between_chapters_boundary_policy") == phase111.get("between_chapters_boundary_policy")
        and manifest.get("phase111_reference_start_break_policy") == phase111.get("reference_start_break_policy")
    )


def _phase111_corpus_case_content_lock_structure_ok(item: dict[str, Any]) -> bool:
    manifest = item.get("delivery_manifest") if isinstance(item.get("delivery_manifest"), dict) else {}
    phase111 = item.get("phase111") if isinstance(item.get("phase111"), dict) else {}
    return (
        manifest.get("phase111_content_lock_status") == "PASS"
        and manifest.get("phase111_structure_index_recorded") is True
        and manifest.get("phase111_front_section_evidence_recorded") is True
        and manifest.get("phase111_repair_plan_source") == "deterministic_qa_issue_mapping"
        and manifest.get("phase111_gemini_repair_plan_enabled") is False
        and phase111.get("content_lock_pass") is True
        and phase111.get("structure_index_evidence_recorded") is True
        and phase111.get("front_section_evidence_verified") is True
        and phase111.get("repair_plan_source") == "deterministic_qa_issue_mapping"
        and phase111.get("gemini_repair_plan_enabled") is False
    )


def _phase111_corpus_case_outputs_ok(item: dict[str, Any]) -> bool:
    checks = item.get("checks") if isinstance(item.get("checks"), dict) else {}
    outputs = item.get("outputs") if isinstance(item.get("outputs"), dict) else {}
    formatted_docx = _manifest_path(outputs.get("formatted_docx"))
    formatted_pdf = _manifest_path(outputs.get("formatted_pdf"))
    return (
        checks.get("formatted_docx_exists") is True
        and checks.get("formatted_docx_zip_valid") is True
        and checks.get("formatted_pdf_exists") is True
        and bool(formatted_docx and formatted_docx.is_file() and zipfile.is_zipfile(formatted_docx))
        and bool(formatted_pdf and formatted_pdf.is_file())
    )


def _phase110_latest_output_checks(
    options: ReleaseAcceptanceOptions,
    manifest: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    required = not options.allow_missing_phase110_latest_output
    exists = bool(options.phase110_latest_output_path and options.phase110_latest_output_path.is_file())
    checks = [
        _check(
            "phase110_latest_output_manifest_exists",
            exists or not required,
            "Phase110 latest-output.json 交付索引存在",
            required=required,
            skipped=not exists and not required,
            path=_path_text(options.phase110_latest_output_path),
        )
    ]
    if not manifest:
        checks.append(
            _check(
                "phase110_latest_output_schema",
                not required,
                f"Phase110 latest-output 可读取且 schema={PHASE110_DELIVERY_MANIFEST_SCHEMA}",
                required=required,
                skipped=not required,
            )
        )
        return checks

    outputs = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
    phase110 = manifest.get("phase110") if isinstance(manifest.get("phase110"), dict) else {}
    latest_deliverable = manifest.get("latest_deliverable") if isinstance(manifest.get("latest_deliverable"), dict) else {}
    formatted_docx = _manifest_path(outputs.get("formatted_docx") or latest_deliverable.get("formatted_docx"))
    formatted_pdf = _manifest_path(
        outputs.get("formatted_pdf") or outputs.get("preview_pdf") or latest_deliverable.get("formatted_pdf")
    )
    acceptance_report_path = _manifest_path(outputs.get("phase110_acceptance_report"))
    pipeline_summary_path = _manifest_path(outputs.get("phase110_pipeline_summary"))
    pdf_gate_report_path = _manifest_path(outputs.get("phase110_pdf_gate_report"))
    acceptance = _read_optional_json(acceptance_report_path)
    pipeline = _read_optional_json(pipeline_summary_path)
    pdf_gate = _read_optional_json(pdf_gate_report_path)
    acceptance_summary = acceptance.get("summary") if isinstance(acceptance, dict) and isinstance(acceptance.get("summary"), dict) else {}
    pipeline_mode = pipeline.get("mode") if isinstance(pipeline, dict) else None
    pdf_gate_summary = pdf_gate.get("summary") if isinstance(pdf_gate, dict) and isinstance(pdf_gate.get("summary"), dict) else {}

    section_node_count = _int_or_none(phase110.get("section_node_count"))
    judged_count = _int_or_none(phase110.get("judged_section_node_count"))
    missing_count = _int_or_none(
        phase110.get("missing_section_judgment_count", phase110.get("section_judgment_missing"))
    )
    parity_blocking = _int_or_none(phase110.get("parity_blocking_count"))
    acceptance_blocking = _int_or_none(acceptance_summary.get("blocking_count"))
    acceptance_warnings = _int_or_none(acceptance_summary.get("warning_count"))

    checks.extend(
        [
            _check(
                "phase110_latest_output_schema",
                manifest.get("schema_version") == PHASE110_DELIVERY_MANIFEST_SCHEMA,
                f"Phase110 latest-output schema={PHASE110_DELIVERY_MANIFEST_SCHEMA}",
                actual=manifest.get("schema_version"),
            ),
            _check(
                "phase110_latest_output_mode",
                manifest.get("mode") == PHASE110_RELEASE_MODE,
                "Phase110 latest-output 使用模板骨架重建模式",
                mode=manifest.get("mode"),
            ),
            _check(
                "phase110_latest_output_completed",
                manifest.get("status") == "completed" and manifest.get("deliverable") is True,
                "Phase110 latest-output 标记为 completed 且 deliverable=true",
                status=manifest.get("status"),
                deliverable=manifest.get("deliverable"),
            ),
            _check(
                "phase110_formatted_docx_exists",
                bool(formatted_docx and formatted_docx.is_file()),
                "Phase110 latest-output 指向的 formatted.docx 存在",
                path=_path_text(formatted_docx),
            ),
            _check(
                "phase110_formatted_docx_zip_valid",
                bool(formatted_docx and formatted_docx.is_file() and zipfile.is_zipfile(formatted_docx)),
                "Phase110 formatted.docx 是有效 ZIP/DOCX 包",
                path=_path_text(formatted_docx),
            ),
            _check(
                "phase110_acceptance_report_pass",
                bool(
                    acceptance_report_path
                    and acceptance_report_path.is_file()
                    and acceptance
                    and acceptance.get("status") == "PASS"
                    and acceptance.get("deliverable") is True
                    and phase110.get("acceptance_status") == "PASS"
                    and phase110.get("acceptance_deliverable") is True
                ),
                "Phase110 acceptance 报告存在、PASS 且 deliverable=true",
                path=_path_text(acceptance_report_path),
                status=acceptance.get("status") if isinstance(acceptance, dict) else None,
                deliverable=acceptance.get("deliverable") if isinstance(acceptance, dict) else None,
                manifest_acceptance_status=phase110.get("acceptance_status"),
                manifest_acceptance_deliverable=phase110.get("acceptance_deliverable"),
            ),
            _check(
                "phase110_pipeline_summary_pass",
                bool(
                    pipeline_summary_path
                    and pipeline_summary_path.is_file()
                    and pipeline
                    and pipeline.get("status") == "PASS"
                    and pipeline.get("deliverable") is True
                    and pipeline_mode == PHASE110_RELEASE_MODE
                ),
                "Phase110 pipeline summary 存在、PASS、deliverable=true 且模式正确",
                path=_path_text(pipeline_summary_path),
                status=pipeline.get("status") if isinstance(pipeline, dict) else None,
                deliverable=pipeline.get("deliverable") if isinstance(pipeline, dict) else None,
                mode=pipeline_mode,
            ),
            _check(
                "phase110_section_judgment_complete",
                phase110.get("section_judgment_complete") is True
                and bool(section_node_count and section_node_count > 0)
                and judged_count == section_node_count
                and missing_count == 0,
                "Phase110 章节/小节内容判断完整且无缺失",
                section_node_count=section_node_count,
                judged_section_node_count=judged_count,
                missing_section_judgment_count=missing_count,
            ),
            _check(
                "phase110_pdf_gate_pass",
                phase110.get("pdf_gate_status") == "PASS"
                and bool(pdf_gate_report_path and pdf_gate_report_path.is_file())
                and (not pdf_gate or pdf_gate.get("status") == "PASS")
                and (not pdf_gate_summary or pdf_gate_summary.get("ready_for_delivery_pdf") is True),
                "Phase110 PDF Gate 为 PASS 且 PDF 可交付",
                path=_path_text(pdf_gate_report_path),
                manifest_pdf_gate_status=phase110.get("pdf_gate_status"),
                report_status=pdf_gate.get("status") if isinstance(pdf_gate, dict) else None,
                ready_for_delivery_pdf=pdf_gate_summary.get("ready_for_delivery_pdf"),
            ),
            _check(
                "phase110_formatted_pdf_exists",
                bool(formatted_pdf and formatted_pdf.is_file()),
                "Phase110 latest-output 指向的 PDF 预览文件存在",
                path=_path_text(formatted_pdf),
            ),
            _check(
                "phase110_parity_no_blocking",
                parity_blocking == 0 and acceptance_blocking == 0 and acceptance_warnings == 0,
                "Phase110 模板结构/验收无阻断且无发布警告",
                parity_blocking_count=parity_blocking,
                acceptance_blocking_count=acceptance_blocking,
                acceptance_warning_count=acceptance_warnings,
            ),
        ]
    )
    return checks


def _phase111_latest_output_checks(
    options: ReleaseAcceptanceOptions,
    manifest: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    required = not options.allow_missing_phase111_latest_output
    exists = bool(options.phase111_latest_output_path and options.phase111_latest_output_path.is_file())
    checks = [
        _check(
            "phase111_latest_output_manifest_exists",
            exists or not required,
            "Phase111 latest-output.json 交付索引存在",
            required=required,
            skipped=not exists and not required,
            path=_path_text(options.phase111_latest_output_path),
        )
    ]
    if not manifest:
        checks.append(
            _check(
                "phase111_latest_output_schema",
                not required,
                f"Phase111 latest-output 可读取且 schema={PHASE110_DELIVERY_MANIFEST_SCHEMA}",
                required=required,
                skipped=not required,
            )
        )
        return checks

    outputs = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
    phase111 = manifest.get("phase111") if isinstance(manifest.get("phase111"), dict) else {}
    latest_deliverable = manifest.get("latest_deliverable") if isinstance(manifest.get("latest_deliverable"), dict) else {}
    formatted_docx = _manifest_path(outputs.get("formatted_docx") or latest_deliverable.get("formatted_docx"))
    formatted_pdf = _manifest_path(outputs.get("formatted_pdf") or latest_deliverable.get("formatted_pdf"))
    pipeline_summary_path = _manifest_path(outputs.get("phase111_pipeline_summary"))
    structural_qa_path = _manifest_path(outputs.get("phase111_structural_qa"))
    visual_qa_path = _manifest_path(outputs.get("phase111_visual_qa"))
    pipeline = _read_optional_json(pipeline_summary_path)
    pipeline_summary = pipeline.get("summary") if isinstance(pipeline, dict) and isinstance(pipeline.get("summary"), dict) else {}

    checks.extend(
        [
            _check(
                "phase111_latest_output_schema",
                manifest.get("schema_version") == PHASE110_DELIVERY_MANIFEST_SCHEMA,
                f"Phase111 latest-output schema={PHASE110_DELIVERY_MANIFEST_SCHEMA}",
                actual=manifest.get("schema_version"),
            ),
            _check(
                "phase111_latest_output_mode",
                manifest.get("mode") == PHASE111_RELEASE_MODE,
                "Phase111 latest-output 使用 AI-first Markdown 模式",
                mode=manifest.get("mode"),
            ),
            _check(
                "phase111_latest_output_completed",
                manifest.get("status") == "completed" and manifest.get("deliverable") is True,
                "Phase111 latest-output 标记为 completed 且 deliverable=true",
                status=manifest.get("status"),
                deliverable=manifest.get("deliverable"),
            ),
            _check(
                "phase111_formatted_docx_exists",
                bool(formatted_docx and formatted_docx.is_file()),
                "Phase111 latest-output 指向的 formatted.docx 存在",
                path=_path_text(formatted_docx),
            ),
            _check(
                "phase111_formatted_docx_zip_valid",
                bool(formatted_docx and formatted_docx.is_file() and zipfile.is_zipfile(formatted_docx)),
                "Phase111 formatted.docx 是有效 ZIP/DOCX 包",
                path=_path_text(formatted_docx),
            ),
            _check(
                "phase111_formatted_pdf_exists",
                bool(formatted_pdf and formatted_pdf.is_file()),
                "Phase111 latest-output 指向的 formatted.pdf 存在",
                path=_path_text(formatted_pdf),
            ),
            _check(
                "phase111_pipeline_summary_pass",
                bool(
                    pipeline_summary_path
                    and pipeline_summary_path.is_file()
                    and pipeline
                    and pipeline.get("status") == "PASS"
                    and pipeline_summary.get("status") == "PASS"
                ),
                "Phase111 pipeline summary 存在且状态 PASS",
                path=_path_text(pipeline_summary_path),
                status=pipeline.get("status") if isinstance(pipeline, dict) else None,
                summary_status=pipeline_summary.get("status"),
            ),
            _check(
                "phase111_package_render_structural_visual_pass",
                phase111.get("package_validation_status") == "PASS"
                and phase111.get("render_status") == "PASS"
                and phase111.get("structural_qa_status") == "PASS"
                and phase111.get("visual_qa_status") == "PASS"
                and (phase111.get("official_gate_status") in {None, "PASS"})
                and pipeline_summary.get("package_validation_status") == "PASS"
                and pipeline_summary.get("render_status") == "PASS"
                and pipeline_summary.get("structural_qa_status") == "PASS"
                and pipeline_summary.get("visual_qa_status") == "PASS"
                and pipeline_summary.get("official_gate_status") == "PASS",
                "Phase111 package/render/structural/local visual gate 全部 PASS",
                manifest_package=phase111.get("package_validation_status"),
                manifest_render=phase111.get("render_status"),
                manifest_structural=phase111.get("structural_qa_status"),
                manifest_visual=phase111.get("visual_qa_status"),
                pipeline_package=pipeline_summary.get("package_validation_status"),
                pipeline_render=pipeline_summary.get("render_status"),
                pipeline_structural=pipeline_summary.get("structural_qa_status"),
                pipeline_visual=pipeline_summary.get("visual_qa_status"),
                pipeline_official_gate=pipeline_summary.get("official_gate_status"),
            ),
            _check(
                "phase111_content_lock_structure_evidence",
                pipeline_summary.get("content_lock_status") == "PASS"
                and int(pipeline_summary.get("content_lock_issue_count") or 0) == 0
                and pipeline_summary.get("structure_index_recorded") is True
                and pipeline_summary.get("structure_index_status") == "PASS"
                and pipeline_summary.get("front_section_evidence_recorded") is True
                and pipeline_summary.get("front_section_evidence_status") == "PASS"
                and pipeline_summary.get("repair_plan_source") == "deterministic_qa_issue_mapping"
                and pipeline_summary.get("gemini_repair_plan_enabled") is False,
                "Phase111 记录内容锁、结构索引、前置页 section evidence 和确定性修复来源",
                content_lock_status=pipeline_summary.get("content_lock_status"),
                content_lock_issue_count=pipeline_summary.get("content_lock_issue_count"),
                structure_index_status=pipeline_summary.get("structure_index_status"),
                structure_index_recorded=pipeline_summary.get("structure_index_recorded"),
                front_section_evidence_status=pipeline_summary.get("front_section_evidence_status"),
                front_section_evidence_recorded=pipeline_summary.get("front_section_evidence_recorded"),
                repair_plan_source=pipeline_summary.get("repair_plan_source"),
                gemini_repair_plan_enabled=pipeline_summary.get("gemini_repair_plan_enabled"),
            ),
            _check(
                "phase111_gemini_and_cover_mapping_pass",
                phase111.get("ai_mode") == "gemini"
                and phase111.get("cover_mapping_mode") == "gemini"
                and phase111.get("front_template_mode") == "reference_cover_ai_mapped"
                and pipeline_summary.get("cover_mapping_source") == "gemini"
                and pipeline_summary.get("cover_mapping_ai_status") == "PASS"
                and pipeline_summary.get("cover_mapping_status") == "PASS",
                "Phase111 使用 Gemini 中间件、Gemini 封面映射且 reference-cover-first 成功",
                ai_mode=phase111.get("ai_mode"),
                cover_mapping_mode=phase111.get("cover_mapping_mode"),
                front_template_mode=phase111.get("front_template_mode"),
                cover_mapping_source=pipeline_summary.get("cover_mapping_source"),
                cover_mapping_ai_status=pipeline_summary.get("cover_mapping_ai_status"),
                cover_mapping_status=pipeline_summary.get("cover_mapping_status"),
            ),
            _check(
                "phase111_pdf_export_and_qa_artifacts",
                pipeline_summary.get("pdf_export_ok") is True
                and bool(structural_qa_path and structural_qa_path.is_file())
                and bool(visual_qa_path and visual_qa_path.is_file()),
                "Phase111 PDF 导出成功且结构/视觉 QA artifact 存在",
                pdf_export_ok=pipeline_summary.get("pdf_export_ok"),
                structural_qa=_path_text(structural_qa_path),
                visual_qa=_path_text(visual_qa_path),
            ),
            _check(
                "phase111_object_counts_present",
                _int_or_none(pipeline_summary.get("table_count")) is not None
                and _int_or_none(pipeline_summary.get("image_count")) is not None,
                "Phase111 pipeline summary 记录表格/图片对象计数",
                table_count=pipeline_summary.get("table_count"),
                image_count=pipeline_summary.get("image_count"),
                equation_count=pipeline_summary.get("equation_count"),
            ),
            _check(
                "phase111_front_slot_profile_recorded",
                _int_or_none(pipeline_summary.get("front_slot_count")) is not None
                and _int_or_none(pipeline_summary.get("front_slot_count")) >= 1
                and pipeline_summary.get("front_slot_cover_detected") is True
                and pipeline_summary.get("front_slot_toc_detected") is True
                and phase111.get("front_slot_count") == pipeline_summary.get("front_slot_count"),
                "Phase111 template profile 记录封面/目录前置页 slot evidence",
                manifest_front_slot_count=phase111.get("front_slot_count"),
                pipeline_front_slot_count=pipeline_summary.get("front_slot_count"),
                cover_detected=pipeline_summary.get("front_slot_cover_detected"),
                toc_detected=pipeline_summary.get("front_slot_toc_detected"),
                roles=pipeline_summary.get("front_slot_roles"),
            ),
            _check(
                "phase111_front_slot_boundary_verified",
                pipeline_summary.get("front_slot_boundary_pass") is True
                and phase111.get("front_slot_boundary_pass") == pipeline_summary.get("front_slot_boundary_pass")
                and isinstance(pipeline_summary.get("front_slot_roles_rendered"), list)
                and len(pipeline_summary.get("front_slot_roles_rendered")) >= 1
                and pipeline_summary.get("front_slot_missing_roles") in ([], None)
                and phase111.get("front_slot_missing_roles") in ([], None),
                "Phase111 structural QA 验证前置页/摘要/目录/正文 slot 顺序与分页边界",
                manifest_front_slot_boundary_pass=phase111.get("front_slot_boundary_pass"),
                pipeline_front_slot_boundary_pass=pipeline_summary.get("front_slot_boundary_pass"),
                pipeline_front_slot_roles_rendered=pipeline_summary.get("front_slot_roles_rendered"),
                pipeline_front_slot_missing_roles=pipeline_summary.get("front_slot_missing_roles"),
                front_matter_boundary_policy=pipeline_summary.get("front_matter_boundary_policy"),
                body_start_break_policy=pipeline_summary.get("body_start_break_policy"),
            ),
            _check(
                "phase111_boundary_policy_rendered",
                bool(pipeline_summary.get("front_matter_boundary_policy"))
                and bool(pipeline_summary.get("body_start_break_policy"))
                and phase111.get("front_matter_boundary_policy") == pipeline_summary.get("front_matter_boundary_policy")
                and phase111.get("body_start_break_policy") == pipeline_summary.get("body_start_break_policy"),
                "Phase111 renderer 消费并记录前置页/正文起点分页策略",
                manifest_front_matter_boundary_policy=phase111.get("front_matter_boundary_policy"),
                pipeline_front_matter_boundary_policy=pipeline_summary.get("front_matter_boundary_policy"),
                manifest_body_start_break_policy=phase111.get("body_start_break_policy"),
                pipeline_body_start_break_policy=pipeline_summary.get("body_start_break_policy"),
                pipeline_between_chapters_boundary_policy=pipeline_summary.get("between_chapters_boundary_policy"),
            ),
            _check(
                "phase111_toc_fallback_pageref_recorded",
                _int_or_none(pipeline_summary.get("toc_static_entry_count")) is not None
                and _int_or_none(pipeline_summary.get("toc_static_entry_count")) >= 1
                and _int_or_none(pipeline_summary.get("toc_static_pageref_count")) is not None
                and _int_or_none(pipeline_summary.get("toc_static_pageref_count")) >= _int_or_none(pipeline_summary.get("toc_static_entry_count"))
                and _int_or_none(pipeline_summary.get("toc_bookmark_target_count")) is not None
                and _int_or_none(pipeline_summary.get("toc_bookmark_target_count")) >= _int_or_none(pipeline_summary.get("toc_static_pageref_count"))
                and phase111.get("toc_static_pageref_count") == pipeline_summary.get("toc_static_pageref_count"),
                "Phase111 TOC static fallback 使用 PAGEREF/bookmark evidence，避免复制旧页码",
                manifest_toc_static_pageref_count=phase111.get("toc_static_pageref_count"),
                pipeline_toc_static_entry_count=pipeline_summary.get("toc_static_entry_count"),
                pipeline_toc_static_pageref_count=pipeline_summary.get("toc_static_pageref_count"),
                pipeline_toc_bookmark_target_count=pipeline_summary.get("toc_bookmark_target_count"),
            ),
        ]
    )
    return checks


def _handoff_checks(options: ReleaseAcceptanceOptions, report: dict[str, Any] | None) -> list[dict[str, Any]]:
    required = not options.allow_missing_handoff
    exists = bool(options.handoff_json_path and options.handoff_json_path.is_file())
    checks = [
        _check(
            "gui_handoff_exists",
            exists or not required,
            "GUI 手工 QA 交接 JSON 存在",
            required=required,
            skipped=not exists and not required,
            path=_path_text(options.handoff_json_path),
        )
    ]
    if not report:
        checks.append(
            _check(
                "gui_handoff_status",
                not required,
                "GUI 手工 QA 交接状态为 READY_FOR_VISIBLE_QA",
                required=required,
                skipped=not required,
            )
        )
        return checks

    smoke = report.get("smoke") if isinstance(report.get("smoke"), dict) else {}
    corpus = report.get("docx_corpus_qa") if isinstance(report.get("docx_corpus_qa"), dict) else {}
    checks.extend(
        [
            _check(
                "gui_handoff_status",
                report.get("status") == "READY_FOR_VISIBLE_QA",
                "GUI 手工 QA 交接状态为 READY_FOR_VISIBLE_QA",
                actual=report.get("status"),
            ),
            _check("gui_handoff_smoke_passed", smoke.get("status") == "PASS", "交接单内 seed smoke 为 PASS"),
            _check(
                "gui_handoff_real_docx_summary",
                corpus.get("status") == "PASS" and int(corpus.get("processed") or 0) > 0,
                "交接单包含真实 DOCX 回归 PASS 摘要",
                corpus_status=corpus.get("status"),
                processed=corpus.get("processed"),
            ),
        ]
    )
    return checks


def _checklist_checks(options: ReleaseAcceptanceOptions, text: str | None) -> list[dict[str, Any]]:
    checks = [
        _check(
            "manual_checklist_exists",
            bool(options.checklist_path and options.checklist_path.is_file()),
            "人工验收清单存在",
            path=_path_text(options.checklist_path),
        )
    ]
    if not text:
        checks.append(_check("manual_checklist_release_sections", False, "人工验收清单包含发布/隐私/Provider 验收项"))
        return checks

    required_phrases = [
        "GUI seed workflow smoke",
        "local DOCX corpus QA",
        "Phase110 latest-output",
        "Phase111 latest-output",
        "返回处理选项",
        "ZA_GEMINI",
        "diagnostic bundle privacy",
        "Provider 能力",
        "重新检测能力",
        "不可交付",
        "安装器场景",
    ]
    missing = [phrase for phrase in required_phrases if phrase not in text]
    checks.append(
        _check(
            "manual_checklist_release_sections",
            not missing,
            "人工验收清单覆盖自动 QA、真实 DOCX、Provider、隐私和安装器",
            missing=missing,
        )
    )
    return checks


def _installer_checks(options: ReleaseAcceptanceOptions) -> list[dict[str, Any]]:
    if not options.require_installer:
        return [
            _check(
                "installer_artifact",
                True,
                "未要求安装器产物，本项作为可选项跳过",
                required=False,
                skipped=True,
                path=_path_text(options.installer_path),
            )
        ]
    path = options.installer_path
    exists = bool(path and path.is_file())
    details: dict[str, Any] = {"path": _path_text(path)}
    if exists and path:
        details.update({"size_bytes": path.stat().st_size, "sha256": sha256_file(path)})
    return [_check("installer_artifact", exists, "安装器产物存在并可计算 SHA256", **details)]


def _scan_privacy(paths: list[Path | None]) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    scanned = 0
    seen: set[Path] = set()
    for path in paths:
        if not path:
            continue
        resolved = path.resolve()
        if resolved in seen or not path.is_file():
            continue
        seen.add(resolved)
        scanned += 1
        try:
            text = path.read_text(encoding="utf-8", errors="replace").lower()
        except OSError as exc:
            issues.append({"path": _path_text(path), "categories": ["read-error"], "error": str(exc)})
            continue
        categories = sorted({category for token, category in PRIVACY_TOKEN_RULES if token in text})
        if categories:
            issues.append({"path": _path_text(path), "categories": categories})
    return {
        "ok": not issues,
        "scanned": scanned,
        "issues": issues,
        "rule_categories": sorted({category for _, category in PRIVACY_TOKEN_RULES}),
    }


def _verify_checksum(manifest_path: Path | None, manifest: dict[str, Any]) -> dict[str, Any]:
    checksums_path = _checksum_path(manifest_path, manifest)
    executable = manifest.get("executable") if isinstance(manifest.get("executable"), dict) else {}
    manifest_exe = str(executable.get("path") or "ThesisFormatTool.exe")
    manifest_hash = str(executable.get("sha256") or "")
    info: dict[str, Any] = {
        "path": _path_text(checksums_path),
        "exists": bool(checksums_path and checksums_path.is_file()),
        "matches_manifest": False,
        "checksum_name": None,
        "manifest_exe": manifest_exe,
    }
    if not checksums_path or not checksums_path.is_file():
        return info
    first_line = checksums_path.read_text(encoding="utf-8", errors="replace").splitlines()[0:1]
    if not first_line:
        return info
    parts = first_line[0].split()
    if len(parts) >= 2:
        checksum_hash = parts[0]
        checksum_name = parts[-1]
        info["checksum_name"] = checksum_name
        info["matches_manifest"] = checksum_hash == manifest_hash and checksum_name == manifest_exe
    return info


def _checksum_path(manifest_path: Path | None, manifest: dict[str, Any] | None) -> Path | None:
    if not manifest_path:
        return None
    name = "SHA256SUMS.txt"
    if manifest:
        files = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
        name = str(files.get("checksums") or name)
    return manifest_path.parent / name


def _manifest_path(value: Any) -> Path | None:
    if not value:
        return None
    try:
        path = Path(str(value))
    except TypeError:
        return None
    return path


def _phase110_privacy_evidence_paths(
    latest_output_path: Path | None,
    manifest: dict[str, Any] | None,
) -> list[Path]:
    if not isinstance(manifest, dict):
        return []
    outputs = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
    paths: list[Path] = []
    for key in (
        "phase110_acceptance_report",
        "phase110_pipeline_summary",
        "phase110_pdf_gate_report",
        "phase110_template_parity_report",
    ):
        path = _manifest_path(outputs.get(key))
        if path is not None:
            paths.append(path)
    if latest_output_path and latest_output_path.is_file():
        task_manifest = _manifest_path(outputs.get("delivery_manifest"))
        if task_manifest is not None:
            paths.append(task_manifest)
    return paths


def _phase111_privacy_evidence_paths(
    latest_output_path: Path | None,
    manifest: dict[str, Any] | None,
) -> list[Path]:
    if not isinstance(manifest, dict):
        return []
    outputs = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
    paths: list[Path] = []
    for key in (
        "phase111_pipeline_summary",
        "phase111_structural_qa",
        "phase111_visual_qa",
        "phase111_cover_mapping",
        "phase111_cover_mapping_result",
    ):
        path = _manifest_path(outputs.get(key))
        if path is not None:
            paths.append(path)
    if latest_output_path and latest_output_path.is_file():
        task_manifest = _manifest_path(outputs.get("delivery_manifest"))
        if task_manifest is not None:
            paths.append(task_manifest)
    return paths


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _smoke_ok(smoke: dict[str, Any], *, allow_skipped: bool) -> bool:
    if smoke.get("skipped") is True:
        return allow_skipped
    return (
        smoke.get("skipped") is False
        and smoke.get("ok") is True
        and (smoke.get("payload_found", True) is True)
        and (smoke.get("exit_code", 0) in {0, None})
    )


def _release_qa_summary(report: dict[str, Any] | None) -> dict[str, Any]:
    if not report:
        return {}
    clean_smoke = report.get("clean_smoke") if isinstance(report.get("clean_smoke"), dict) else {}
    manifest_summary = report.get("manifest_summary") if isinstance(report.get("manifest_summary"), dict) else {}
    return {
        "status": report.get("status"),
        "check_count": len(report.get("checks") if isinstance(report.get("checks"), list) else []),
        "clean_smoke_ok": clean_smoke.get("ok"),
        "clean_smoke_skipped": clean_smoke.get("skipped"),
        "build_smoke_ok": manifest_summary.get("build_smoke_ok"),
        "build_smoke_skipped": manifest_summary.get("build_smoke_skipped"),
    }


def _manifest_summary(manifest: dict[str, Any] | None) -> dict[str, Any]:
    if not manifest:
        return {}
    executable = manifest.get("executable") if isinstance(manifest.get("executable"), dict) else {}
    distribution = manifest.get("distribution") if isinstance(manifest.get("distribution"), dict) else {}
    smoke = manifest.get("smoke") if isinstance(manifest.get("smoke"), dict) else {}
    return {
        "schema_version": manifest.get("schema_version"),
        "artifact_type": manifest.get("artifact_type"),
        "exe_sha256": executable.get("sha256"),
        "file_count": distribution.get("file_count"),
        "build_smoke_ok": smoke.get("ok"),
        "build_smoke_skipped": smoke.get("skipped"),
    }


def _gui_seed_summary(report: dict[str, Any] | None) -> dict[str, Any]:
    if not report:
        return {}
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    return {
        "status": report.get("status"),
        "case_count": summary.get("case_count"),
        "passed": summary.get("passed"),
        "failed": summary.get("failed"),
        "failed_cases": summary.get("failed_cases"),
    }


def _docx_corpus_summary(report: dict[str, Any] | None) -> dict[str, Any]:
    if not report:
        return {}
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    options = report.get("options") if isinstance(report.get("options"), dict) else {}
    return {
        "status": report.get("status"),
        "mode": report.get("mode"),
        "template_first_rebuild": options.get("template_first_rebuild"),
        "processed": summary.get("processed"),
        "failed": summary.get("failed"),
        "pdf_gate_status_counts": summary.get("pdf_gate_status_counts"),
        "visual_status_counts": summary.get("visual_status_counts"),
        "original_hash_unchanged": summary.get("original_hash_unchanged"),
        "template_hash_unchanged": summary.get("template_hash_unchanged"),
        "diagnostic_bundle_redacted_count": summary.get("diagnostic_bundle_redacted_count"),
        "diagnostic_bundle_count": summary.get("diagnostic_bundle_count"),
        "blocking_not_deliverable": summary.get("blocking_not_deliverable"),
    }


def _phase110_latest_output_summary(manifest: dict[str, Any] | None) -> dict[str, Any]:
    if not manifest:
        return {}
    phase110 = manifest.get("phase110") if isinstance(manifest.get("phase110"), dict) else {}
    outputs = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
    latest_deliverable = manifest.get("latest_deliverable") if isinstance(manifest.get("latest_deliverable"), dict) else {}
    return {
        "schema_version": manifest.get("schema_version"),
        "task_id": manifest.get("task_id"),
        "mode": manifest.get("mode"),
        "status": manifest.get("status"),
        "deliverable": manifest.get("deliverable"),
        "formatted_docx": outputs.get("formatted_docx") or latest_deliverable.get("formatted_docx"),
        "formatted_pdf": outputs.get("formatted_pdf") or outputs.get("preview_pdf") or latest_deliverable.get("formatted_pdf"),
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
        "parity_warning_count": phase110.get("parity_warning_count"),
    }


def _phase111_latest_output_summary(manifest: dict[str, Any] | None) -> dict[str, Any]:
    if not manifest:
        return {}
    phase111 = manifest.get("phase111") if isinstance(manifest.get("phase111"), dict) else {}
    outputs = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
    latest_deliverable = manifest.get("latest_deliverable") if isinstance(manifest.get("latest_deliverable"), dict) else {}
    pipeline_summary = _read_optional_json(_manifest_path(outputs.get("phase111_pipeline_summary")))
    summary = pipeline_summary.get("summary") if isinstance(pipeline_summary, dict) and isinstance(pipeline_summary.get("summary"), dict) else {}
    return {
        "schema_version": manifest.get("schema_version"),
        "task_id": manifest.get("task_id"),
        "mode": manifest.get("mode"),
        "status": manifest.get("status"),
        "deliverable": manifest.get("deliverable"),
        "formatted_docx": outputs.get("formatted_docx") or latest_deliverable.get("formatted_docx"),
        "formatted_pdf": outputs.get("formatted_pdf") or latest_deliverable.get("formatted_pdf"),
        "pipeline_status": phase111.get("pipeline_status") or summary.get("status"),
        "package_validation_status": phase111.get("package_validation_status") or summary.get("package_validation_status"),
        "render_status": phase111.get("render_status") or summary.get("render_status"),
        "structural_qa_status": phase111.get("structural_qa_status") or summary.get("structural_qa_status"),
        "visual_qa_status": phase111.get("visual_qa_status") or summary.get("visual_qa_status"),
        "gemini_visual_qa_status": phase111.get("gemini_visual_qa_status") or summary.get("gemini_visual_qa_status"),
        "official_gate_status": phase111.get("official_gate_status") or summary.get("official_gate_status"),
        "visual_qa_required_for_pass": phase111.get("visual_qa_required_for_pass") if phase111.get("visual_qa_required_for_pass") is not None else summary.get("visual_qa_required_for_pass"),
        "content_lock_status": phase111.get("content_lock_status") or summary.get("content_lock_status"),
        "content_lock_source_status": phase111.get("content_lock_source_status") or summary.get("content_lock_source_status"),
        "content_lock_fallback_used": phase111.get("content_lock_fallback_used") if phase111.get("content_lock_fallback_used") is not None else summary.get("content_lock_fallback_used"),
        "structure_index_status": phase111.get("structure_index_status") or summary.get("structure_index_status"),
        "structure_index_recorded": phase111.get("structure_index_recorded") if phase111.get("structure_index_recorded") is not None else summary.get("structure_index_recorded"),
        "front_section_evidence_status": phase111.get("front_section_evidence_status") or summary.get("front_section_evidence_status"),
        "front_section_evidence_recorded": phase111.get("front_section_evidence_recorded") if phase111.get("front_section_evidence_recorded") is not None else summary.get("front_section_evidence_recorded"),
        "repair_plan_source": phase111.get("repair_plan_source") or summary.get("repair_plan_source"),
        "gemini_repair_plan_enabled": phase111.get("gemini_repair_plan_enabled") if phase111.get("gemini_repair_plan_enabled") is not None else summary.get("gemini_repair_plan_enabled"),
        "ai_mode": phase111.get("ai_mode") or summary.get("ai_mode"),
        "cover_mapping_mode": phase111.get("cover_mapping_mode") or summary.get("cover_mapping_mode"),
        "cover_mapping_source": summary.get("cover_mapping_source"),
        "front_template_mode": phase111.get("front_template_mode") or summary.get("front_template_mode"),
        "front_slot_count": phase111.get("front_slot_count") or summary.get("front_slot_count"),
        "front_slot_roles": phase111.get("front_slot_roles") or summary.get("front_slot_roles"),
        "front_slot_cover_detected": phase111.get("front_slot_cover_detected") if phase111.get("front_slot_cover_detected") is not None else summary.get("front_slot_cover_detected"),
        "front_slot_toc_detected": phase111.get("front_slot_toc_detected") if phase111.get("front_slot_toc_detected") is not None else summary.get("front_slot_toc_detected"),
        "front_slot_boundary_pass": phase111.get("front_slot_boundary_pass") if phase111.get("front_slot_boundary_pass") is not None else summary.get("front_slot_boundary_pass"),
        "front_slot_roles_rendered": phase111.get("front_slot_roles_rendered") or summary.get("front_slot_roles_rendered"),
        "front_slot_missing_roles": phase111.get("front_slot_missing_roles") if phase111.get("front_slot_missing_roles") is not None else summary.get("front_slot_missing_roles"),
        "front_matter_boundary_policy": phase111.get("front_matter_boundary_policy") or summary.get("front_matter_boundary_policy"),
        "body_start_break_policy": phase111.get("body_start_break_policy") or summary.get("body_start_break_policy"),
        "between_chapters_boundary_policy": phase111.get("between_chapters_boundary_policy") or summary.get("between_chapters_boundary_policy"),
        "reference_start_break_policy": phase111.get("reference_start_break_policy") or summary.get("reference_start_break_policy"),
        "toc_static_entry_count": phase111.get("toc_static_entry_count") or summary.get("toc_static_entry_count"),
        "toc_static_pageref_count": phase111.get("toc_static_pageref_count") or summary.get("toc_static_pageref_count"),
        "toc_bookmark_target_count": phase111.get("toc_bookmark_target_count") or summary.get("toc_bookmark_target_count"),
        "pdf_export_ok": summary.get("pdf_export_ok"),
        "table_count": summary.get("table_count"),
        "image_count": summary.get("image_count"),
        "render_round_count": phase111.get("render_round_count") or summary.get("render_round_count"),
    }


def _handoff_summary(report: dict[str, Any] | None) -> dict[str, Any]:
    if not report:
        return {}
    smoke = report.get("smoke") if isinstance(report.get("smoke"), dict) else {}
    corpus = report.get("docx_corpus_qa") if isinstance(report.get("docx_corpus_qa"), dict) else {}
    return {
        "status": report.get("status"),
        "smoke_status": smoke.get("status"),
        "smoke_case_count": smoke.get("case_count"),
        "docx_corpus_status": corpus.get("status"),
        "docx_corpus_processed": corpus.get("processed"),
    }


def _installer_summary(options: ReleaseAcceptanceOptions) -> dict[str, Any]:
    path = options.installer_path
    summary: dict[str, Any] = {"required": options.require_installer, "path": _path_text(path)}
    if path and path.is_file():
        summary.update({"exists": True, "size_bytes": path.stat().st_size, "sha256": sha256_file(path)})
    else:
        summary["exists"] = False
    return summary


def _paths_summary(options: ReleaseAcceptanceOptions) -> dict[str, str]:
    return {
        "release_qa_report": _path_text(options.release_qa_report),
        "manifest": _path_text(options.manifest_path),
        "checksums": _path_text(_checksum_path(options.manifest_path, _read_optional_json(options.manifest_path))),
        "gui_seed_smoke_report": _path_text(options.gui_seed_smoke_report),
        "docx_corpus_qa_report": _path_text(options.docx_corpus_qa_report),
        "phase111_docx_corpus_qa_report": _path_text(options.phase111_docx_corpus_qa_report),
        "phase110_latest_output": _path_text(options.phase110_latest_output_path),
        "phase111_latest_output": _path_text(options.phase111_latest_output_path),
        "handoff_json": _path_text(options.handoff_json_path),
        "manual_checklist": _path_text(options.checklist_path),
        "installer": _path_text(options.installer_path),
        "output_json": _path_text(options.output_json_path),
        "output_markdown": _path_text(options.output_markdown_path),
    }


def _render_markdown(report: dict[str, Any]) -> str:
    summaries = report["summaries"]
    failed = [item for item in report["checks"] if item.get("required", True) and not item["ok"]]
    lines = [
        "# Thesis Format Tool 发布验收汇总",
        "",
        f"- 状态：`{report['status']}`",
        f"- 生成时间 UTC：`{report['created_at_utc']}`",
        f"- 失败的必需检查数：`{len(failed)}`",
        "",
        "## 自动证据摘要",
        "",
        "| 证据 | 状态 | 摘要 |",
        "|---|---:|---|",
        f"| release QA | `{summaries['release_qa'].get('status', '未提供')}` | clean_smoke=`{summaries['release_qa'].get('clean_smoke_ok')}` |",
        f"| manifest/checksum | `{summaries['manifest'].get('schema_version', '未提供')}` | smoke=`{summaries['manifest'].get('build_smoke_ok')}`, exe_sha256=`{summaries['manifest'].get('exe_sha256', '未读取')}` |",
        f"| GUI seed smoke | `{summaries['gui_seed_smoke'].get('status', '未提供')}` | cases=`{summaries['gui_seed_smoke'].get('case_count')}`, failed=`{summaries['gui_seed_smoke'].get('failed')}` |",
        f"| 真实 DOCX 回归 | `{summaries['docx_corpus_qa'].get('status', '未提供')}` | mode=`{summaries['docx_corpus_qa'].get('mode')}`, processed=`{summaries['docx_corpus_qa'].get('processed')}`, failed=`{summaries['docx_corpus_qa'].get('failed')}` |",
        f"| Phase111 真实 DOCX 回归 | `{summaries['phase111_docx_corpus_qa'].get('status', '未提供')}` | mode=`{summaries['phase111_docx_corpus_qa'].get('mode')}`, processed=`{summaries['phase111_docx_corpus_qa'].get('processed')}`, failed=`{summaries['phase111_docx_corpus_qa'].get('failed')}` |",
        f"| Phase110 latest-output | `{summaries['phase110_latest_output'].get('status', '未提供')}` | acceptance=`{summaries['phase110_latest_output'].get('acceptance_status')}`, pdf_gate=`{summaries['phase110_latest_output'].get('pdf_gate_status')}`, sections=`{summaries['phase110_latest_output'].get('judged_section_node_count')}/{summaries['phase110_latest_output'].get('section_node_count')}` |",
        f"| Phase111 latest-output | `{summaries['phase111_latest_output'].get('status', '未提供')}` | pipeline=`{summaries['phase111_latest_output'].get('pipeline_status')}`, structural=`{summaries['phase111_latest_output'].get('structural_qa_status')}`, visual=`{summaries['phase111_latest_output'].get('visual_qa_status')}`, cover=`{summaries['phase111_latest_output'].get('cover_mapping_source')}` |",
        f"| GUI 手工交接 | `{summaries['handoff'].get('status', '未提供')}` | smoke=`{summaries['handoff'].get('smoke_status')}`, real_docx=`{summaries['handoff'].get('docx_corpus_status')}` |",
        f"| 隐私扫描 | `{report['privacy_scan']['ok']}` | scanned=`{report['privacy_scan']['scanned']}`, issues=`{len(report['privacy_scan']['issues'])}` |",
        "",
        "## 检查项",
        "",
        "| 结果 | 必需 | 名称 | 说明 |",
        "|---:|---:|---|---|",
    ]
    for item in report["checks"]:
        result = "✅" if item["ok"] else "❌"
        required = "是" if item.get("required", True) else "否"
        lines.append(f"| {result} | {required} | `{item['name']}` | {item['message']} |")

    lines.extend(["", "## 下一步", ""])
    lines.extend(f"- {step}" for step in report["next_steps"])
    lines.extend(
        [
            "",
            "## 隐私边界",
            "",
            "- 本汇总只记录状态、计数、哈希和本地证据路径。",
            "- 不复制 DOCX 二进制、SQLite 数据库、API Key、模型指令、provider 请求体、raw OOXML 或 PDF/图片 inline payload。",
            "",
        ]
    )
    return "\n".join(lines)


def _next_steps(status: str) -> list[str]:
    if status == "PASS":
        return [
            "将 `release-acceptance.json` / `release-acceptance.md` 与 manifest/checksum 作为发布工程证据保存。",
            "保留 Phase110 `latest-output.json`，用于追溯最新 `formatted.docx`、PDF Gate、acceptance 与章节判断覆盖。",
            "保留 Phase111 `latest-output.json`，用于追溯 AI-first Markdown、Gemini cover mapping、结构/视觉 QA 与最终 DOCX/PDF。",
            "进入可见 GUI 人工验收或发布签字；人工验收仍以 `manual-release-qa-checklist.md` 为准。",
            "确认真实 DOCX、`.env`、本地 SQLite、诊断 ZIP、build/dist 临时输出均不提交到源码仓库。",
        ]
    return [
        "先修复失败的必需检查项，不要进入普通用户发布。",
        "重新运行对应的 build/release QA/GUI seed smoke/真实 DOCX 回归/Phase110 latest-output/Phase111 latest-output/handoff 命令。",
        "修复后重新运行 `tools/packaging/release_acceptance.py`。",
    ]


def _check(name: str, ok: bool, message: str, *, required: bool = True, **details: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": name,
        "ok": bool(ok),
        "required": bool(required),
        "message": message,
    }
    cleaned = {key: value for key, value in details.items() if value is not None}
    if cleaned:
        payload["details"] = cleaned
    return payload


def _read_optional_json(path: Path | None) -> dict[str, Any] | None:
    if not path or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _read_optional_text(path: Path | None) -> str | None:
    if not path or not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _path_text(path: Path | None) -> str:
    return "" if path is None else str(path)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Aggregate final release acceptance evidence.")
    parser.add_argument("--release-qa-report", type=Path, default=DEFAULT_RELEASE_QA_REPORT)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--gui-seed-smoke-report", type=Path, default=DEFAULT_GUI_SEED_SMOKE)
    parser.add_argument("--docx-corpus-qa-report", type=Path, default=DEFAULT_DOCX_CORPUS_QA)
    parser.add_argument("--phase111-docx-corpus-qa-report", type=Path, default=DEFAULT_PHASE111_DOCX_CORPUS_QA)
    parser.add_argument("--phase110-latest-output", type=Path, default=DEFAULT_PHASE110_LATEST_OUTPUT)
    parser.add_argument("--phase111-latest-output", type=Path, default=DEFAULT_PHASE111_LATEST_OUTPUT)
    parser.add_argument("--handoff-json", type=Path, default=DEFAULT_HANDOFF_JSON)
    parser.add_argument("--checklist", type=Path, default=DEFAULT_CHECKLIST)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_OUTPUT_JSON)
    parser.add_argument("--output-md", type=Path, default=DEFAULT_OUTPUT_MD)
    parser.add_argument("--installer", type=Path)
    parser.add_argument("--require-installer", action="store_true")
    parser.add_argument("--allow-skipped-smoke", action="store_true")
    parser.add_argument("--allow-missing-docx-corpus", action="store_true")
    parser.add_argument("--allow-missing-phase111-docx-corpus", action="store_true")
    parser.add_argument("--allow-missing-phase110-latest-output", action="store_true")
    parser.add_argument("--allow-missing-phase111-latest-output", action="store_true")
    parser.add_argument("--allow-missing-handoff", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    report = run_release_acceptance(
        ReleaseAcceptanceOptions(
            release_qa_report=args.release_qa_report,
            manifest_path=args.manifest,
            gui_seed_smoke_report=args.gui_seed_smoke_report,
            docx_corpus_qa_report=args.docx_corpus_qa_report,
            phase111_docx_corpus_qa_report=args.phase111_docx_corpus_qa_report,
            phase110_latest_output_path=args.phase110_latest_output,
            phase111_latest_output_path=args.phase111_latest_output,
            handoff_json_path=args.handoff_json,
            checklist_path=args.checklist,
            output_json_path=args.output_json,
            output_markdown_path=args.output_md,
            installer_path=args.installer,
            require_installer=args.require_installer,
            allow_skipped_smoke=args.allow_skipped_smoke,
            allow_missing_docx_corpus=args.allow_missing_docx_corpus,
            allow_missing_phase111_docx_corpus=args.allow_missing_phase111_docx_corpus,
            allow_missing_phase110_latest_output=args.allow_missing_phase110_latest_output,
            allow_missing_phase111_latest_output=args.allow_missing_phase111_latest_output,
            allow_missing_handoff=args.allow_missing_handoff,
        )
    )
    failed_required = [item["name"] for item in report["checks"] if item.get("required", True) and not item["ok"]]
    print(
        "RELEASE_ACCEPTANCE_RESULT "
        + json.dumps(
            {
                "status": report["status"],
                "output_json": str(args.output_json),
                "output_md": str(args.output_md),
                "failed_required_checks": failed_required,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
