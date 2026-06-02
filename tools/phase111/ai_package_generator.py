"""Phase111 AI Markdown package generator.

The MVP is intentionally model-pluggable but deterministic by default.  It
creates the same output shape that a Vision/Text model is expected to return:
a workflow_bundle-compatible Markdown package plus sidecar indexes.  The
offline fallback only reorganizes existing DOCX evidence and object assets; it
does not rewrite thesis content.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .gemini_client import Phase111GeminiClient
from .package import Phase111PackageValidator
from .schemas import (
    PHASE111_AI_PACKAGE_REQUEST_SCHEMA_VERSION,
    PHASE111_AI_PACKAGE_RESULT_SCHEMA_VERSION,
    PHASE111_CONTENT_LOCK_REPORT_SCHEMA_VERSION,
    PHASE111_STRUCTURE_INDEX_SCHEMA_VERSION,
    EquationIndex,
    FigureIndex,
    Phase111Manifest,
    ReferenceIndex,
    TableIndex,
)

AI_PACKAGE_OUTPUT_SCHEMA_VERSION = "phase111_ai_package_output.v1"
AI_SECTION_OUTPUT_SCHEMA_VERSION = "phase111_ai_section_output.v1"


@dataclass(frozen=True)
class Phase111AiPackageGeneratorOptions:
    mode: str = "deterministic_fallback"
    model_provider: str = "offline"
    model_name: str = "rule-based"
    preserve_content: bool = True
    allow_fallback_on_ai_failure: bool = False
    gemini_generation_strategy: str = "by_section"


class Phase111AiPackageGenerator:
    """Generate a normalized Markdown package from Phase111 evidence."""

    def generate(
        self,
        *,
        source_raw_text_json: str | Path,
        template_profile_json: str | Path,
        output_dir: str | Path,
        source_extracted_dir: str | Path | None = None,
        template_extracted_dir: str | Path | None = None,
        prompt_dir: str | Path | None = None,
        response_dir: str | Path | None = None,
        options: Phase111AiPackageGeneratorOptions | None = None,
        gemini_client: Phase111GeminiClient | None = None,
    ) -> dict[str, Any]:
        options = options or Phase111AiPackageGeneratorOptions()
        raw_path = Path(source_raw_text_json)
        template_path = Path(template_profile_json)
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "assets" / "images").mkdir(parents=True, exist_ok=True)
        (out / "assets" / "tables").mkdir(parents=True, exist_ok=True)
        (out / "assets" / "equations").mkdir(parents=True, exist_ok=True)

        raw = json.loads(raw_path.read_text(encoding="utf-8"))
        template_profile = json.loads(template_path.read_text(encoding="utf-8"))
        prompt_payload = self._build_prompt_payload(
            raw,
            template_profile,
            options,
            source_extracted_dir=source_extracted_dir,
            template_extracted_dir=template_extracted_dir,
        )
        prompt_path = self._write_prompt(prompt_payload, prompt_dir, out)

        assets = self._copy_assets(raw, out, source_extracted_dir)
        fallback_package = self._build_markdown_package(raw, template_profile, assets)
        ai_response_path: Path | None = None
        ai_status = "SKIP"
        ai_error: str | None = None
        content_lock_report: dict[str, Any] | None = None
        if options.mode == "gemini":
            client = gemini_client or Phase111GeminiClient()
            if options.gemini_generation_strategy == "whole_document":
                ai_package, ai_response_path, ai_status, ai_error = self._generate_with_gemini(
                    prompt_payload=prompt_payload,
                    output_dir=out,
                    response_dir=response_dir,
                    client=client,
                )
                if ai_package is not None:
                    try:
                        package = self._package_from_ai_output(ai_package)
                    except Exception as exc:  # noqa: BLE001 - invalid model package must not crash pipeline.
                        ai_status = "INVALID_PACKAGE"
                        ai_error = str(exc)
                        if options.allow_fallback_on_ai_failure:
                            package = fallback_package
                        else:
                            return self._failed_ai_result(
                                out=out,
                                raw_path=raw_path,
                                template_path=template_path,
                                prompt_path=prompt_path,
                                response_path=ai_response_path,
                                options=options,
                                gemini_client=client,
                                ai_status=ai_status,
                                ai_error=ai_error,
                            )
                elif options.allow_fallback_on_ai_failure:
                    package = fallback_package
                else:
                    return self._failed_ai_result(
                        out=out,
                        raw_path=raw_path,
                        template_path=template_path,
                        prompt_path=prompt_path,
                        response_path=ai_response_path,
                        options=options,
                        gemini_client=client,
                        ai_status=ai_status,
                        ai_error=ai_error,
                    )
            else:
                package, ai_response_path, ai_status, ai_error = self._generate_with_gemini_by_sections(
                    fallback_package=fallback_package,
                    prompt_payload=prompt_payload,
                    output_dir=out,
                    response_dir=response_dir,
                    client=client,
                    allow_partial=options.allow_fallback_on_ai_failure,
                )
                if ai_status not in {"PASS", "PARTIAL"} and not options.allow_fallback_on_ai_failure:
                    return self._failed_ai_result(
                        out=out,
                        raw_path=raw_path,
                        template_path=template_path,
                        prompt_path=prompt_path,
                        response_path=ai_response_path,
                        options=options,
                        gemini_client=client,
                        ai_status=ai_status,
                        ai_error=ai_error,
                    )
            content_lock_report = self._content_lock_report(fallback_package, package, mode=options.mode, ai_status=ai_status)
            if content_lock_report["status"] == "FAIL":
                if options.allow_fallback_on_ai_failure:
                    package = fallback_package
                    ai_status = "CONTENT_LOCK_FALLBACK"
                    ai_error = "Gemini markdown changed locked thesis content; deterministic fallback package used"
                    content_lock_report = {
                        **self._content_lock_report(fallback_package, package, mode=options.mode, ai_status=ai_status),
                        "source_status": "FAIL",
                        "fallback_used": True,
                        "source_issue_count": len(content_lock_report.get("issues") or []),
                        "source_issues_sample": (content_lock_report.get("issues") or [])[:20],
                    }
                else:
                    return self._failed_ai_result(
                        out=out,
                        raw_path=raw_path,
                        template_path=template_path,
                        prompt_path=prompt_path,
                        response_path=ai_response_path,
                        options=options,
                        gemini_client=client,
                        ai_status="CONTENT_LOCK_FAIL",
                        ai_error="AI markdown changed locked thesis content",
                    )
        else:
            package = fallback_package
            content_lock_report = self._content_lock_report(fallback_package, package, mode=options.mode, ai_status=ai_status)
        package = self._normalize_equation_package(package, raw, assets)
        self._write_package_files(out, package)
        structure_index = self._write_structure_index(out, package)
        content_lock_report = content_lock_report or self._content_lock_report(fallback_package, package, mode=options.mode, ai_status=ai_status)
        (out / "content_lock_report.json").write_text(json.dumps(content_lock_report, ensure_ascii=False, indent=2), encoding="utf-8")
        response_path = ai_response_path or self._write_response_manifest(package, response_dir, out, options)

        validation = Phase111PackageValidator().validate(out, out_json=out / "package_validation.json")
        result = {
            "schema_version": PHASE111_AI_PACKAGE_RESULT_SCHEMA_VERSION,
            "mode": options.mode,
            "model_provider": "zatechs_gemini" if options.mode == "gemini" else options.model_provider,
            "model_name": str((gemini_client.config.model_name if gemini_client is not None else None) or options.model_name) if options.mode == "gemini" else options.model_name,
            "source_raw_text_json": str(raw_path),
            "template_profile_json": str(template_path),
            "normalized_md_dir": str(out),
            "prompt_path": str(prompt_path),
            "response_path": str(response_path),
            "package_validation": (out / "package_validation.json").as_posix(),
            "content_lock_report": (out / "content_lock_report.json").as_posix(),
            "structure_index": (out / "structure_index.json").as_posix(),
            "status": validation.status,
            "summary": {
                "chapter_count": len(package["chapter_files"]),
                "table_count": len(package["tables"]),
                "figure_count": len(package["figures"]),
                "reference_count": len(package["references"]),
                "equation_count": len(package["equations"]),
                "validation_status": validation.status,
                "validation_blocking_count": validation.summary.get("blocking_count", 0),
                "content_lock_status": content_lock_report.get("status"),
                "content_lock_source_status": content_lock_report.get("source_status", content_lock_report.get("status")),
                "content_lock_issue_count": len(content_lock_report.get("issues") or []),
                "content_lock_fallback_used": bool(content_lock_report.get("fallback_used")),
                "structure_index_status": structure_index.get("status"),
                "structure_heading_count": (structure_index.get("summary") or {}).get("heading_count", 0),
                "ai_status": ai_status,
                "ai_error": ai_error,
                "gemini_generation_strategy": options.gemini_generation_strategy if options.mode == "gemini" else "none",
            },
        }
        (out / "ai_package_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _failed_ai_result(
        self,
        *,
        out: Path,
        raw_path: Path,
        template_path: Path,
        prompt_path: Path,
        response_path: Path | None,
        options: Phase111AiPackageGeneratorOptions,
        gemini_client: Phase111GeminiClient | None,
        ai_status: str,
        ai_error: str | None,
    ) -> dict[str, Any]:
        failed_model_name = options.model_name
        if gemini_client is not None:
            failed_model_name = str(gemini_client.config.model_name or options.model_name)
        result = {
            "schema_version": PHASE111_AI_PACKAGE_RESULT_SCHEMA_VERSION,
            "mode": options.mode,
            "model_provider": "zatechs_gemini",
            "model_name": failed_model_name,
            "source_raw_text_json": str(raw_path),
            "template_profile_json": str(template_path),
            "normalized_md_dir": str(out),
            "prompt_path": str(prompt_path),
            "response_path": str(response_path) if response_path else None,
            "package_validation": None,
            "status": "FAIL",
            "summary": {
                "validation_status": "NOT_RUN",
                "ai_status": ai_status,
                "ai_error": ai_error,
            },
        }
        (out / "ai_package_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _build_prompt_payload(
        self,
        raw: dict[str, Any],
        template_profile: dict[str, Any],
        options: Phase111AiPackageGeneratorOptions,
        *,
        source_extracted_dir: str | Path | None = None,
        template_extracted_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        return {
            "schema_version": PHASE111_AI_PACKAGE_REQUEST_SCHEMA_VERSION,
            "mode": options.mode,
            "model_provider": options.model_provider,
            "model_name": options.model_name,
            "task": "Generate workflow_bundle-compatible Markdown package without changing thesis content.",
            "hard_rules": [
                "Do not rewrite, summarize, translate, expand, shorten, or polish thesis text.",
                "Only reorganize text into Markdown files and structural placeholders.",
                "Markdown heading display may imitate template heading_display policy, but canonical heading words must remain unchanged.",
                "Do not copy template thesis heading words; only imitate numbering shell, chapter marker, and safe spacing.",
                "Confirm Markdown heading hierarchy before applying style: chapter/back-matter headings use #, 1.1-style headings use ##, and 1.1.1-style headings use ###.",
                "Do not flatten numbered subheadings into chapter-level # headings only because their visual style resembles the reference template.",
                "Tables, images, references and equations must be represented through sidecar indexes/placeholders.",
                "For images, use source_figure_candidates when available: preserve image_id/path/caption/anchor/order and do not assign images by global media filename order.",
                "figure_index.json must record caption, image path, chapter, position_hint, anchor indexes, render_mode, and keep_with_caption for each rendered image.",
                "If the source document already contains a table of contents, keep it only as TOC evidence; never put raw TOC lines into abstract or chapter Markdown.",
            ],
            "output_schema": {
                "schema_version": AI_PACKAGE_OUTPUT_SCHEMA_VERSION,
                "files": [
                    {"path": "manifest.json", "content": "{...json...}"},
                    {"path": "00-摘要.md", "content": "# 摘  要\n\n..."},
                    {"path": "00-Abstract.md", "content": "# Abstract\n\n..."},
                    {"path": "01-绪论.md", "content": "# {template-derived chapter display heading}\n\n..."},
                    {"path": "REFERENCES.md", "content": "# 参考文献\n\n..."},
                    {"path": "table_index.json", "content": "{...json...}"},
                    {"path": "figure_index.json", "content": "{...json...}"},
                    {"path": "reference_index.json", "content": "{...json...}"},
                    {"path": "equation_index.json", "content": "{...json...}"},
                ],
            },
            "source_summary": raw.get("summary", {}),
            "source_items": raw.get("items", [])[:500],
            "source_images": raw.get("images", []),
            "source_figure_candidates": raw.get("figure_candidates", [])[:200],
            "source_equations": raw.get("equations", []),
            "vision_evidence": {
                "source": self._vision_evidence(source_extracted_dir, "source"),
                "template": self._vision_evidence(template_extracted_dir, "template"),
            },
            "template_policy": {
                "toc": (template_profile.get("toc_style_profile") or {}).get("render_mode", "word_toc_field"),
                "table": (template_profile.get("table_style_profile") or {}).get("default_border_model", "three_line_table"),
                "figure": template_profile.get("figure_style_profile") or {},
                "front_template": template_profile.get("front_template") or {},
                "section_profiles": template_profile.get("section_profiles") or {},
                "heading_display": self._heading_display_policy(template_profile),
            },
        }

    def _heading_display_policy(self, template_profile: dict[str, Any]) -> dict[str, Any]:
        profile = template_profile.get("heading_style_profile") if isinstance(template_profile.get("heading_style_profile"), dict) else {}
        h1 = profile.get("heading_1") if isinstance(profile.get("heading_1"), dict) else {}
        h2 = profile.get("heading_2") if isinstance(profile.get("heading_2"), dict) else {}
        h3 = profile.get("heading_3") if isinstance(profile.get("heading_3"), dict) else {}
        h1_examples = self._string_examples(h1.get("examples"))
        return {
            "schema_version": "phase111_heading_display_policy.v1",
            "rules": [
                "Imitate reference thesis heading display examples when formatting Markdown headings.",
                "Preserve source heading core semantic words exactly; changes are format_only.",
                "Do not copy template thesis heading words or rename source chapters.",
                "If a heading pattern is uncertain, preserve source heading text.",
                "Set Markdown heading levels from semantic hierarchy before styling: chapters/back matter use #, 1.1-style headings use ##, and 1.1.1-style headings use ###.",
                "Do not flatten subheadings into chapter-level # headings only because they visually resemble template chapter entries.",
                "When compact CJK subheading examples omit the number-title separator, still keep one space before Latin or ASCII acronym titles.",
            ],
            "heading_1": {
                "examples": h1_examples[:5],
                "numbering_style": self._h1_numbering_style(h1_examples),
                "number_title_separator": self._h1_number_title_separator(h1_examples),
                "chapter_marker_separator": self._h1_chapter_marker_separator(h1_examples),
                "title_spacing": self._h1_title_spacing(h1_examples),
            },
            "heading_2": self._subheading_display_policy(h2),
            "heading_3": self._subheading_display_policy(h3),
        }

    def _string_examples(self, value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        result: list[str] = []
        for item in value:
            text = str(item or "").strip()
            if text:
                result.append(text)
        return result

    def _h1_numbering_style(self, examples: list[str]) -> str:
        if any(re.match(r"^\s*第\s*[一二三四五六七八九十百零〇\d]+\s*章", item) for item in examples):
            return "chapter_prefix"
        if any(re.match(r"^\s*\d+\s*\S+", item) for item in examples):
            return "leading_number"
        return "preserve"

    def _h1_number_title_separator(self, examples: list[str]) -> str:
        separators: list[str] = []
        for item in examples:
            match = re.match(r"^\s*\d+(\s*)\S+", item)
            if match:
                separators.append("space" if match.group(1) else "none")
        return self._dominant_text(separators, "space")

    def _h1_chapter_marker_separator(self, examples: list[str]) -> str:
        separators: list[str] = []
        for item in examples:
            match = re.match(r"^\s*第\s*[一二三四五六七八九十百零〇\d]+\s*章(\s*)\S+", item)
            if match:
                separators.append("space" if match.group(1) else "none")
        return self._dominant_text(separators, "space")

    def _h1_title_spacing(self, examples: list[str]) -> str:
        for item in examples:
            core, _ = self._split_chapter_heading_core(item, None)
            compact = re.sub(r"\s+", "", core)
            if 2 <= len(compact) <= 3 and re.fullmatch(r"[\u4e00-\u9fff]+", compact or "") and re.search(r"[\u4e00-\u9fff]\s+[\u4e00-\u9fff]", core):
                return "space_between_short_cjk_chars"
        return "preserve"

    def _subheading_display_policy(self, profile: Any) -> dict[str, Any]:
        raw = profile if isinstance(profile, dict) else {}
        text_policy = raw.get("text_policy") if isinstance(raw.get("text_policy"), dict) else {}
        examples = self._string_examples(raw.get("examples") or text_policy.get("examples"))
        return {
            "examples": examples[:5],
            "number_title_separator": str(text_policy.get("number_title_separator") or self._infer_subheading_separator(examples)),
            "latin_title_separator": "space",
        }

    def _infer_subheading_separator(self, examples: list[str]) -> str:
        separators: list[str] = []
        for item in examples:
            match = re.match(r"^\s*\d+(?:\.\d+)+(\s*)\S+", item)
            if match:
                separators.append("space" if match.group(1) else "none")
        return self._dominant_text(separators, "preserve")

    def _dominant_text(self, values: list[str], default: str) -> str:
        counts: dict[str, int] = {}
        for value in values:
            if value:
                counts[value] = counts.get(value, 0) + 1
        if not counts:
            return default
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]

    def _vision_evidence(self, extracted_dir: str | Path | None, document_id: str) -> dict[str, Any]:
        if extracted_dir is None:
            return {"available": False, "reason": "extracted_dir_not_provided", "pages": []}
        root = Path(extracted_dir)
        page_text_json = root / f"{document_id}_pdf_page_text.json"
        if not page_text_json.is_file():
            return {"available": False, "reason": "page_text_json_missing", "pages": []}
        try:
            payload = json.loads(page_text_json.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - prompt evidence should degrade cleanly.
            return {"available": False, "reason": f"page_text_json_invalid: {exc}", "pages": []}
        pages: list[dict[str, Any]] = []
        for page in payload.get("pages", []) if isinstance(payload.get("pages"), list) else []:
            if not isinstance(page, dict):
                continue
            image_path = str(page.get("image") or "")
            pages.append(
                {
                    "page": page.get("page"),
                    "text": str(page.get("text") or "")[:4000],
                    "image": image_path if image_path and Path(image_path).is_file() else None,
                }
            )
        return {
            "available": bool(pages),
            "page_text_json": str(page_text_json),
            "pdf_path": payload.get("pdf_path"),
            "page_count": (payload.get("summary") or {}).get("page_count", len(pages)),
            "pages": pages[:80],
        }

    def _write_prompt(self, payload: dict[str, Any], prompt_dir: str | Path | None, output_dir: Path) -> Path:
        directory = Path(prompt_dir) if prompt_dir is not None else output_dir / "_ai" / "prompts"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "ai_package_request.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def _generate_with_gemini(
        self,
        *,
        prompt_payload: dict[str, Any],
        output_dir: Path,
        response_dir: str | Path | None,
        client: Phase111GeminiClient,
    ) -> tuple[dict[str, Any] | None, Path, str, str | None]:
        directory = Path(response_dir) if response_dir is not None else output_dir / "_ai" / "responses"
        directory.mkdir(parents=True, exist_ok=True)
        response_path = directory / "gemini_ai_package_response.json"
        prompt = (
            "你是论文格式 Markdown 包生成器。只输出 JSON 对象，不要输出 Markdown 代码块。"
            "必须严格遵守输入 hard_rules，不得改写论文语义内容。"
            "输出 JSON 的 schema_version 必须是 phase111_ai_package_output.v1。"
            "files 中每个元素必须包含 path 与 content；content 是文件完整内容字符串。"
            "\n\n输入：\n"
            + json.dumps(prompt_payload, ensure_ascii=False, indent=2)
        )
        response = client.generate_json(
            prompt=prompt,
            response_schema_version=AI_PACKAGE_OUTPUT_SCHEMA_VERSION,
        )
        response_path.write_text(json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8")
        if response.get("status") != "PASS" or not isinstance(response.get("parsed"), dict):
            return None, response_path, str(response.get("status") or "ERROR"), str(response.get("error") or "")
        return response["parsed"], response_path, "PASS", None


    def _generate_with_gemini_by_sections(
        self,
        *,
        fallback_package: dict[str, Any],
        prompt_payload: dict[str, Any],
        output_dir: Path,
        response_dir: str | Path | None,
        client: Phase111GeminiClient,
        allow_partial: bool,
    ) -> tuple[dict[str, Any], Path, str, str | None]:
        """Generate markdown files section-by-section with Gemini.

        This keeps the model call small and bounded.  Index files and manifest
        stay program-owned; Gemini may only return a single Markdown body for
        each existing section file.  If a section call fails and partial
        fallback is allowed, the deterministic section markdown is retained.
        """

        directory = Path(response_dir) if response_dir is not None else output_dir / "_ai" / "responses"
        directory.mkdir(parents=True, exist_ok=True)
        response_path = directory / "gemini_ai_package_sections_response.json"
        section_results: list[dict[str, Any]] = []
        markdown_files = dict(fallback_package.get("markdown_files") or {})
        section_specs = self._section_specs_for_package(fallback_package, prompt_payload)
        failed: list[str] = []
        passed = 0
        if not client.is_configured:
            payload = {
                "schema_version": "phase111_ai_section_batch_result.v1",
                "status": "CONFIG_MISSING",
                "model_name": client.config.model_name,
                "sections": [],
                "error": "ZA_GEMINI_* configuration is incomplete",
            }
            response_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return fallback_package, response_path, "CONFIG_MISSING", payload["error"]

        for spec in section_specs:
            prompt = self._section_prompt(spec, prompt_payload)
            response = client.generate_json(
                prompt=prompt,
                response_schema_version=AI_SECTION_OUTPUT_SCHEMA_VERSION,
            )
            result_record = {
                "section_id": spec["section_id"],
                "path": spec["path"],
                "status": response.get("status"),
                "model_name": response.get("model_name"),
                "error_type": response.get("error_type"),
                "error": response.get("error"),
            }
            parsed = response.get("parsed") if isinstance(response.get("parsed"), dict) else None
            if response.get("status") == "PASS" and parsed is not None:
                try:
                    content = self._section_markdown_from_ai(parsed, expected_path=str(spec["path"]))
                    markdown_files[str(spec["path"])] = content
                    result_record["applied"] = True
                    passed += 1
                except Exception as exc:  # noqa: BLE001 - section fallback must remain structured.
                    result_record["status"] = "INVALID_SECTION"
                    result_record["error"] = str(exc)
                    result_record["applied"] = False
                    failed.append(str(spec["path"]))
                    if not allow_partial:
                        section_results.append(result_record)
                        break
            else:
                result_record["applied"] = False
                failed.append(str(spec["path"]))
                if not allow_partial:
                    section_results.append(result_record)
                    break
            section_results.append(result_record)

        status = "PASS" if not failed and passed == len(section_specs) else "PARTIAL" if allow_partial and passed > 0 else "ERROR"
        payload = {
            "schema_version": "phase111_ai_section_batch_result.v1",
            "status": status,
            "model_name": client.config.model_name,
            "generation_strategy": "by_section",
            "section_count": len(section_specs),
            "passed_count": passed,
            "failed_count": len(failed),
            "failed_paths": failed,
            "sections": section_results,
        }
        response_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        if status == "ERROR" and not allow_partial:
            return fallback_package, response_path, "ERROR", f"Gemini by-section generation failed at: {', '.join(failed[:3])}"
        package = dict(fallback_package)
        package["markdown_files"] = markdown_files
        chapter_order = list(getattr(fallback_package.get("manifest"), "chapter_order", []))
        package["chapter_files"] = {
            name: markdown_files[name]
            for name in chapter_order
            if name != getattr(fallback_package.get("manifest"), "reference_file", "REFERENCES.md") and name in markdown_files
        }
        return package, response_path, status, None if status == "PASS" else f"partial Gemini section fallback: {len(failed)} failed"

    def _section_specs_for_package(self, package: dict[str, Any], prompt_payload: dict[str, Any]) -> list[dict[str, Any]]:
        manifest = package.get("manifest")
        markdown_files = dict(package.get("markdown_files") or {})
        order: list[str] = []
        for candidate in [
            getattr(manifest, "abstract_cn_file", "00-摘要.md"),
            getattr(manifest, "abstract_en_file", "00-Abstract.md"),
            *list(getattr(manifest, "chapter_order", [])),
        ]:
            if candidate and candidate in markdown_files and candidate not in order:
                order.append(candidate)
        specs: list[dict[str, Any]] = []
        for index, path in enumerate(order, start=1):
            content = str(markdown_files.get(path) or "")
            section_type = self._section_type_for_path(path, manifest)
            specs.append(
                {
                    "section_id": f"section_{index:03d}",
                    "path": path,
                    "section_type": section_type,
                    "source_markdown": content,
                    "template_policy": self._compact_section_template_policy(prompt_payload.get("template_policy", {})),
                    "hard_rules": prompt_payload.get("hard_rules", []),
                    "vision_evidence": self._section_vision_evidence(prompt_payload, path, section_type),
                }
            )
        return specs

    def _compact_section_template_policy(self, policy: Any) -> dict[str, Any]:
        """Keep per-section Gemini prompts bounded.

        The full template profile can contain thousands of OOXML-derived
        section/header/footer samples.  That is renderer-owned information and
        should not be resent to Gemini for every Markdown section.  The section
        model only needs a compact formatting contract.
        """

        raw = policy if isinstance(policy, dict) else {}
        return {
            "toc": raw.get("toc", "word_toc_field"),
            "table": raw.get("table", "three_line_table"),
            "figure": raw.get("figure") if isinstance(raw.get("figure"), dict) else {},
            "heading_display": raw.get("heading_display") if isinstance(raw.get("heading_display"), dict) else {},
            "chapter_heading_policy": "match the reference thesis chapter-heading style; keep original title words unchanged",
            "heading_hierarchy_policy": "confirm semantic heading levels before style: chapter/#, 1.1/##, 1.1.1/###; do not flatten subheadings to chapter level",
            "abstract_policy": "keep abstract/keywords wording unchanged; only normalize Markdown heading and spacing",
            "reference_policy": "keep every reference entry unchanged",
            "content_edit": "forbidden",
        }

    def _section_type_for_path(self, path: str, manifest: Any) -> str:
        if path == getattr(manifest, "abstract_cn_file", "00-摘要.md"):
            return "abstract_cn"
        if path == getattr(manifest, "abstract_en_file", "00-Abstract.md"):
            return "abstract_en"
        if path == getattr(manifest, "reference_file", "REFERENCES.md"):
            return "references"
        return "chapter"

    def _section_vision_evidence(self, prompt_payload: dict[str, Any], path: str, section_type: str) -> dict[str, Any]:
        # Keep section prompts bounded.  We pass only compact page-count and the
        # first few textual snippets; exact page-to-section alignment can be
        # improved later without changing the section output contract.
        evidence = prompt_payload.get("vision_evidence") if isinstance(prompt_payload.get("vision_evidence"), dict) else {}
        result: dict[str, Any] = {}
        for side in ["source", "template"]:
            payload = evidence.get(side) if isinstance(evidence.get(side), dict) else {}
            pages = payload.get("pages") if isinstance(payload.get("pages"), list) else []
            result[side] = {
                "available": bool(payload.get("available")),
                "page_count": payload.get("page_count"),
                "section_type": section_type,
                "sample_pages": [
                    {"page": page.get("page"), "text": str(page.get("text") or "")[:500]}
                    for page in pages[:1]
                    if isinstance(page, dict)
                ],
            }
        return result

    def _section_prompt(self, spec: dict[str, Any], prompt_payload: dict[str, Any]) -> str:
        section_request = {
            "schema_version": "phase111_ai_section_request.v1",
            "task": "Normalize exactly one thesis Markdown section without changing semantic content.",
            "output_schema_version": AI_SECTION_OUTPUT_SCHEMA_VERSION,
            "required_output": {
                "schema_version": AI_SECTION_OUTPUT_SCHEMA_VERSION,
                "section_id": spec["section_id"],
                "path": spec["path"],
                "content_md": "complete markdown content for this one file",
            },
            "hard_rules": spec.get("hard_rules") or [],
            "additional_rules": [
                "Only output one JSON object, never Markdown fences.",
                "Return content_md for the requested path only; do not output manifest or sidecar indexes.",
                "Do not add template thesis content, movie/SpringBoot/Vue3 sample content, or generated translations.",
                "Preserve original thesis wording; formatting spaces and heading normalization are allowed.",
                "For Markdown headings, imitate template_policy.heading_display examples and rules only as display formatting.",
                "Before style imitation, confirm hierarchy from the heading text: chapter/back matter -> #, 1.1 -> ##, 1.1.1 -> ###.",
                "Do not change a 1.1 or 1.1.1 semantic subheading into a # chapter heading.",
                "Never copy template heading core words or rename source headings; keep every source heading's semantic words.",
                "If a heading display pattern is uncertain, preserve the source heading text.",
                "Do not include raw table of contents lines inside abstracts or chapters.",
            ],
            "section": {
                "section_id": spec["section_id"],
                "path": spec["path"],
                "section_type": spec["section_type"],
                "source_markdown": spec["source_markdown"],
            },
            "template_policy": spec.get("template_policy", {}),
            "vision_evidence": spec.get("vision_evidence", {}),
        }
        return (
            "你是论文格式 Markdown 单章节整理器。只输出 JSON 对象，不要输出 Markdown 代码块。"
            "你只能整理当前一个 Markdown 文件，不能输出整篇论文包。"
            "必须严格遵守 hard_rules，不得改写论文语义内容。"
            f"输出 JSON 的 schema_version 必须是 {AI_SECTION_OUTPUT_SCHEMA_VERSION}。"
            "\n\n输入：\n"
            + json.dumps(section_request, ensure_ascii=False, indent=2)
        )

    def _section_markdown_from_ai(self, parsed: dict[str, Any], *, expected_path: str) -> str:
        path = str(parsed.get("path") or expected_path).replace("\\", "/").strip("/")
        if path != expected_path:
            raise ValueError(f"section path mismatch: expected {expected_path}, got {path}")
        content = parsed.get("content_md")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("section content_md must be a non-empty string")
        forbidden = ["模板演示", "ExampleFramework", "Template Demo"]
        for token in forbidden:
            if token in content:
                raise ValueError(f"section content contains forbidden template text: {token}")
        return content.rstrip() + "\n"

    def _package_from_ai_output(self, ai_output: dict[str, Any]) -> dict[str, Any]:
        files = ai_output.get("files")
        if not isinstance(files, list):
            raise ValueError("AI package output must contain files[]")
        file_map: dict[str, str] = {}
        for item in files:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").replace("\\", "/").strip("/")
            content = item.get("content")
            if not path or not isinstance(content, str):
                continue
            if Path(path).is_absolute() or ".." in Path(path).parts:
                raise ValueError(f"unsafe AI package file path: {path}")
            file_map[path] = content

        manifest = Phase111Manifest.from_dict(self._json_file(file_map, "manifest.json"))
        table_payload = self._json_file(file_map, "table_index.json", default={"tables": []})
        figure_payload = self._json_file(file_map, "figure_index.json", default={"figures": []})
        reference_payload = self._json_file(file_map, "reference_index.json", default={"references": [], "inline_citations": []})
        equation_payload = self._json_file(file_map, "equation_index.json", default={"equations": []})
        markdown_files = {
            path: content
            for path, content in file_map.items()
            if path.lower().endswith(".md")
        }
        return {
            "manifest": manifest,
            "markdown_files": markdown_files,
            "chapter_files": {name: markdown_files[name] for name in manifest.chapter_order if name != manifest.reference_file and name in markdown_files},
            "tables": table_payload.get("tables", []) if isinstance(table_payload.get("tables"), list) else [],
            "figures": figure_payload.get("figures", []) if isinstance(figure_payload.get("figures"), list) else [],
            "references": reference_payload.get("references", []) if isinstance(reference_payload.get("references"), list) else [],
            "inline_citations": reference_payload.get("inline_citations", []) if isinstance(reference_payload.get("inline_citations"), list) else [],
            "equations": equation_payload.get("equations", []) if isinstance(equation_payload.get("equations"), list) else [],
            "template_profile_summary": {"source": "gemini"},
        }

    def _json_file(self, file_map: dict[str, str], path: str, *, default: dict[str, Any] | None = None) -> dict[str, Any]:
        if path not in file_map:
            if default is not None:
                return default
            raise ValueError(f"AI package output missing required file: {path}")
        parsed = json.loads(file_map[path])
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list) and default is not None:
            list_keys = {
                "table_index.json": "tables",
                "figure_index.json": "figures",
                "reference_index.json": "references",
                "equation_index.json": "equations",
            }
            key = list_keys.get(path)
            if key:
                schema_versions = {
                    "table_index.json": "phase111_table_index.v1",
                    "figure_index.json": "phase111_figure_index.v1",
                    "reference_index.json": "phase111_reference_index.v1",
                    "equation_index.json": "phase111_equation_index.v1",
                }
                payload: dict[str, Any] = {"schema_version": schema_versions[path], key: parsed}
                if path == "reference_index.json":
                    payload.setdefault("inline_citations", [])
                return payload
        raise ValueError(f"AI package JSON file must be an object: {path}")

    def _write_response_manifest(
        self,
        package: dict[str, Any],
        response_dir: str | Path | None,
        output_dir: Path,
        options: Phase111AiPackageGeneratorOptions,
    ) -> Path:
        directory = Path(response_dir) if response_dir is not None else output_dir / "_ai" / "responses"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "ai_package_response.json"
        payload = {
            "schema_version": PHASE111_AI_PACKAGE_RESULT_SCHEMA_VERSION,
            "mode": options.mode,
            "files": [{"path": name, "kind": "markdown"} for name in package["markdown_files"].keys()],
            "indexes": ["table_index.json", "figure_index.json", "reference_index.json", "equation_index.json"],
            "content_edit": "forbidden",
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def _copy_assets(
        self,
        raw: dict[str, Any],
        output_dir: Path,
        source_extracted_dir: str | Path | None,
    ) -> dict[str, dict[str, str]]:
        copied_images: dict[str, dict[str, str]] = {}
        copied_equations: dict[str, dict[str, str]] = {}
        for image in raw.get("images", []):
            image_id = str(image.get("id") or "")
            source_path = Path(str(image.get("path") or ""))
            if source_extracted_dir and not source_path.is_file():
                candidate = Path(source_extracted_dir) / "assets" / "images" / str(image.get("filename") or "")
                if candidate.is_file():
                    source_path = candidate
            if not image_id or not source_path.is_file():
                continue
            target = output_dir / "assets" / "images" / source_path.name
            shutil.copyfile(source_path, target)
            copied_images[image_id] = {
                "source_path": str(source_path),
                "path": f"assets/images/{target.name}",
                "filename": target.name,
                "original_part": str(image.get("original_part") or ""),
                "sha256": str(image.get("sha256") or ""),
            }
        for equation in raw.get("equations", []):
            equation_id = str(equation.get("id") or "")
            source_path = Path(str(equation.get("path") or ""))
            if source_extracted_dir and not source_path.is_file():
                candidate = Path(source_extracted_dir) / "assets" / "equations" / str(equation.get("filename") or "")
                if candidate.is_file():
                    source_path = candidate
            if source_path.is_file():
                target = output_dir / "assets" / "equations" / source_path.name
                shutil.copyfile(source_path, target)
                if equation_id:
                    copied_equations[equation_id] = {
                        "source_path": str(source_path),
                        "path": f"assets/equations/{target.name}",
                        "filename": target.name,
                        "source_type": str(equation.get("source_type") or "omml_xml"),
                        "text": str(equation.get("text") or ""),
                        "sha256": str(equation.get("sha256") or ""),
                    }
        return {"images": copied_images, "equations": copied_equations}

    def _build_markdown_package(
        self,
        raw: dict[str, Any],
        template_profile: dict[str, Any],
        assets: dict[str, dict[str, str]],
    ) -> dict[str, Any]:
        items = list(raw.get("items") or [])
        cn_idx = self._find_index(items, lambda item: item.get("role_hint") == "cn_abstract_title")
        en_idx = self._find_index(items, lambda item: item.get("role_hint") == "en_abstract_title")
        toc_idx = self._find_index(items, lambda item: item.get("role_hint") == "toc_title")
        references_idx = self._find_index(items, lambda item: item.get("role_hint") == "references_title")
        first_chapter_idx = self._first_body_chapter_index(items, cn_idx=cn_idx, en_idx=en_idx, toc_idx=toc_idx, references_idx=references_idx)

        cn_items = self._slice_between(items, cn_idx, self._first_not_none_after(cn_idx, [en_idx, toc_idx, first_chapter_idx, references_idx]))
        en_items = self._slice_between(items, en_idx, self._first_not_none_after(en_idx, [toc_idx, first_chapter_idx, references_idx])) if en_idx is not None else []
        chapter_items = items[first_chapter_idx: references_idx if references_idx is not None else len(items)] if first_chapter_idx is not None else items
        reference_items = items[references_idx:] if references_idx is not None else []
        toc_items = self._slice_between(items, toc_idx, first_chapter_idx if first_chapter_idx is not None else references_idx) if toc_idx is not None else []

        markdown_files: dict[str, str] = {
            "00-摘要.md": self._abstract_markdown(cn_items, title="# 摘  要"),
            "00-Abstract.md": self._abstract_markdown(en_items, title="# Abstract"),
            "toc_source_evidence.md": self._toc_evidence_markdown(toc_items),
        }
        heading_policy = self._heading_display_policy(template_profile)
        chapter_files, tables, figures, equations = self._chapter_markdown_files(
            self._attach_figure_candidates_to_items(chapter_items, raw),
            assets,
            heading_policy,
        )
        markdown_files.update(chapter_files)
        markdown_files["REFERENCES.md"] = self._references_markdown(reference_items)

        references, inline_citations = self._reference_index(reference_items, markdown_files)
        manifest = Phase111Manifest(
            chapter_order=[*chapter_files.keys(), "REFERENCES.md"],
        )
        return {
            "manifest": manifest,
            "markdown_files": markdown_files,
            "chapter_files": chapter_files,
            "tables": tables,
            "figures": figures,
            "references": references,
            "inline_citations": inline_citations,
            "equations": equations,
            "template_profile_summary": {
                "toc": template_profile.get("toc_style_profile", {}),
                "heading_display": heading_policy,
                "pagination": "manifest_default",
            },
        }

    def _chapter_markdown_files(
        self,
        items: list[dict[str, Any]],
        assets: dict[str, dict[str, str]],
        heading_policy: dict[str, Any] | None = None,
    ) -> tuple[dict[str, str], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        policy = heading_policy if isinstance(heading_policy, dict) else {}
        chapters: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        tables: list[dict[str, Any]] = []
        figures: list[dict[str, Any]] = []
        equations: list[dict[str, Any]] = []
        equations_by_id = assets.get("equations") if isinstance(assets.get("equations"), dict) else {}
        image_ids = list((assets.get("images") or {}).keys())
        image_cursor = 0
        used_image_ids: set[str] = set()
        figure_candidates = self._figure_candidates_by_body_index(items)
        used_equation_ids: set[str] = set()
        for item in items:
            if item.get("role_hint") == "chapter_heading_candidate":
                current = {"title": str(item.get("text") or f"第{len(chapters) + 1}章"), "items": []}
                chapters.append(current)
                continue
            if current is None:
                current = {"title": f"第{len(chapters) + 1}章", "items": []}
                chapters.append(current)
            current["items"].append(item)

        files: dict[str, str] = {}
        for chapter_number, chapter in enumerate(chapters, start=1):
            title = str(chapter.get("title") or f"第{chapter_number}章")
            filename = self._safe_filename(f"{chapter_number:02d}-{self._chapter_name(title, chapter_number)}.md")
            display_title = self._format_heading_display(title, 1, chapter_number, policy)
            lines = [f"# {display_title}", ""]
            for item in chapter.get("items", []):
                if item.get("type") == "table":
                    table_id = f"table_{len(tables) + 1:03d}"
                    table_rows = self._table_rows_with_equation_refs(item, equations_by_id)
                    tables.append(
                        {
                            "id": table_id,
                            "chapter": chapter_number,
                            "caption": "",
                            "rows": table_rows,
                            "row_count": item.get("row_count", 0),
                            "column_count": item.get("column_count", 0),
                            "border_model": "three_line_table",
                        }
                    )
                    for row in table_rows:
                        for cell in row:
                            for equation_ref in self._cell_equation_refs(cell):
                                equation = self._equation_index_entry(equation_ref, chapter_number, equations_by_id)
                                if equation and equation["id"] not in used_equation_ids:
                                    equations.append(equation)
                                    used_equation_ids.add(equation["id"])
                    lines.extend([f"[[TABLE:{table_id}]]", ""])
                    continue
                text = str(item.get("text") or "")
                if not text and item.get("contains_drawing"):
                    item_body_index = self._safe_int(item.get("body_index"))
                    image_id, image_cursor = self._drawing_image_id_for_item(
                        item,
                        image_ids=image_ids,
                        assets=assets,
                        used_image_ids=used_image_ids,
                        image_cursor=image_cursor,
                    )
                    if not image_id:
                        continue
                    used_image_ids.add(image_id)
                    image_meta = (assets.get("images") or {}).get(image_id, {})
                    candidate = (figure_candidates.get(item_body_index) or {}).get(image_id, {}) if item_body_index is not None else {}
                    figure_id = f"fig_{len(figures) + 1:03d}"
                    caption = str(candidate.get("caption") or "")
                    figures.append(
                        {
                            "id": figure_id,
                            "image_id": image_id,
                            "path": image_meta.get("path"),
                            "caption": caption,
                            "chapter": chapter_number,
                            "anchor_body_index": item.get("body_index"),
                            "anchor_paragraph_index": item.get("paragraph_index"),
                            "caption_body_index": candidate.get("caption_body_index"),
                            "caption_paragraph_index": candidate.get("caption_paragraph_index"),
                            "caption_position": candidate.get("caption_position") or ("after" if caption else ""),
                            "position_hint": "",
                            "render_mode": "centered_image_with_caption",
                            "keep_with_caption": True,
                            "source_original_part": image_meta.get("original_part"),
                            "source_sha256": image_meta.get("sha256"),
                        }
                    )
                    alt = caption or figure_id
                    lines.extend([f"![{alt}]({image_meta.get('path')})", ""])
                    continue
                if item.get("contains_math"):
                    equation_refs = item.get("equation_refs") if isinstance(item.get("equation_refs"), list) else []
                    for equation_ref in equation_refs:
                        equation = self._equation_index_entry(equation_ref, chapter_number, equations_by_id)
                        if not equation:
                            continue
                        if equation["id"] not in used_equation_ids:
                            equations.append(equation)
                            used_equation_ids.add(equation["id"])
                        lines.extend([f"[[EQUATION:{equation['id']}]]", ""])
                    continue
                role = item.get("role_hint")
                if role in {"subheading_candidate", "heading_2_candidate", "heading_3_candidate"}:
                    level = self._source_heading_level(text, str(role or ""))
                    display_heading = self._format_heading_display(text, level, chapter_number, policy)
                    lines.extend([f"{'#' * level} {display_heading}", ""])
                elif role == "figure_caption" and figures:
                    figures[-1]["caption"] = text
                    figures[-1]["caption_body_index"] = item.get("body_index")
                    figures[-1]["caption_paragraph_index"] = item.get("paragraph_index")
                    figures[-1]["caption_position"] = "after"
                    if not self._caption_matches_previous_figure(figures[-1], item):
                        lines.extend([text, ""])
                elif role == "table_caption" and tables:
                    tables[-1]["caption"] = text
                    lines.extend([text, ""])
                elif text:
                    lines.extend([text, ""])
            files[filename] = "\n".join(lines).rstrip() + "\n"
        if not files:
            files["01-正文.md"] = "# 正文\n\n"
        for filename, content in files.items():
            for figure in figures:
                if not figure.get("position_hint") and figure.get("path") and str(figure.get("path")) in content:
                    figure["position_hint"] = filename
        return files, tables, figures, equations

    def _table_rows_with_equation_refs(self, item: dict[str, Any], equations_by_id: dict[str, Any]) -> list[list[Any]]:
        rows = item.get("rows") if isinstance(item.get("rows"), list) else []
        cell_equations = item.get("cell_equations") if isinstance(item.get("cell_equations"), list) else []
        result: list[list[Any]] = []
        for row_index, row in enumerate(rows):
            if not isinstance(row, list):
                continue
            output_row: list[Any] = []
            equation_row = cell_equations[row_index] if row_index < len(cell_equations) and isinstance(cell_equations[row_index], list) else []
            for cell_index, cell in enumerate(row):
                refs = equation_row[cell_index] if cell_index < len(equation_row) and isinstance(equation_row[cell_index], list) else []
                if refs:
                    output_row.append({"text": str(cell or ""), "equations": [self._normalized_equation_ref(ref, equations_by_id) for ref in refs if isinstance(ref, dict)]})
                else:
                    output_row.append(cell)
            result.append(output_row)
        return result

    def _normalized_equation_ref(self, ref: dict[str, Any], equations_by_id: dict[str, Any]) -> dict[str, Any]:
        equation_id = str(ref.get("id") or "")
        meta = equations_by_id.get(equation_id) if isinstance(equations_by_id.get(equation_id), dict) else {}
        path = str(meta.get("path") or ref.get("path") or "")
        return {
            "id": equation_id,
            "source_type": str(meta.get("source_type") or ref.get("source_type") or "omml_xml"),
            "path": path,
            "filename": str(meta.get("filename") or ref.get("filename") or Path(path).name),
            "text": str(meta.get("text") or ref.get("text") or ""),
            "sha256": str(meta.get("sha256") or ref.get("sha256") or ""),
        }

    def _cell_equation_refs(self, cell: Any) -> list[dict[str, Any]]:
        if not isinstance(cell, dict):
            return []
        refs = cell.get("equations")
        return [ref for ref in refs if isinstance(ref, dict)] if isinstance(refs, list) else []

    def _equation_index_entry(
        self,
        equation_ref: dict[str, Any],
        chapter_number: int,
        equations_by_id: dict[str, Any],
    ) -> dict[str, Any] | None:
        equation_id = str(equation_ref.get("id") or "")
        if not equation_id:
            return None
        meta = equations_by_id.get(equation_id) if isinstance(equations_by_id.get(equation_id), dict) else {}
        path = str(meta.get("path") or equation_ref.get("path") or "")
        source_type = str(meta.get("source_type") or equation_ref.get("source_type") or "omml_xml")
        render = "omml" if source_type == "omml_xml" and path else "placeholder"
        return {
            "id": equation_id,
            "chapter": chapter_number,
            "source_type": source_type,
            "path": path,
            "filename": str(meta.get("filename") or equation_ref.get("filename") or Path(path).name),
            "text": str(meta.get("text") or equation_ref.get("text") or ""),
            "sha256": str(meta.get("sha256") or equation_ref.get("sha256") or ""),
            "display_mode": "block",
            "render": render,
        }

    def _normalize_equation_package(
        self,
        package: dict[str, Any],
        raw: dict[str, Any],
        assets: dict[str, dict[str, str]],
    ) -> dict[str, Any]:
        equations_by_id = assets.get("equations") if isinstance(assets.get("equations"), dict) else {}
        source_equations = {str(item.get("id") or ""): item for item in raw.get("equations", []) if isinstance(item, dict) and item.get("id")}
        existing = package.get("equations") if isinstance(package.get("equations"), list) else []
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in existing:
            if not isinstance(item, dict):
                continue
            equation_id = str(item.get("id") or "")
            if not equation_id or equation_id in seen:
                continue
            meta = equations_by_id.get(equation_id) if isinstance(equations_by_id.get(equation_id), dict) else {}
            source = source_equations.get(equation_id, {})
            path = str(item.get("path") or meta.get("path") or "")
            source_type = str(item.get("source_type") or meta.get("source_type") or source.get("source_type") or "omml_xml")
            render = str(item.get("render") or "").strip()
            if source_type == "omml_xml" and path:
                render = "omml"
            elif not render:
                render = "placeholder"
            normalized.append(
                {
                    **item,
                    "id": equation_id,
                    "source_type": source_type,
                    "path": path,
                    "filename": str(item.get("filename") or meta.get("filename") or Path(path).name),
                    "text": str(item.get("text") or meta.get("text") or source.get("text") or ""),
                    "sha256": str(item.get("sha256") or meta.get("sha256") or source.get("sha256") or ""),
                    "render": render,
                }
            )
            seen.add(equation_id)
        package["equations"] = normalized
        return package

    def _figure_candidates_by_body_index(self, items: list[dict[str, Any]]) -> dict[int, dict[str, dict[str, Any]]]:
        candidates: dict[int, dict[str, dict[str, Any]]] = {}
        raw_candidates: list[dict[str, Any]] = []
        for item in items:
            if isinstance(item.get("_figure_candidate"), dict):
                raw_candidates.append(item["_figure_candidate"])
        # Normal path: attach raw-level candidates to the synthetic first item
        # via _attach_figure_candidates_to_items().
        if items and isinstance(items[0].get("_figure_candidates"), list):
            raw_candidates.extend(candidate for candidate in items[0]["_figure_candidates"] if isinstance(candidate, dict))
        for candidate in raw_candidates:
            body_index = self._safe_int(candidate.get("body_index"))
            image_id = str(candidate.get("image_id") or "").strip()
            if body_index is None or not image_id:
                continue
            candidates.setdefault(body_index, {})[image_id] = candidate
        return candidates

    def _attach_figure_candidates_to_items(self, items: list[dict[str, Any]], raw: dict[str, Any]) -> list[dict[str, Any]]:
        if not items:
            return items
        candidates = raw.get("figure_candidates") if isinstance(raw.get("figure_candidates"), list) else []
        if not candidates:
            return items
        copied = [dict(item) for item in items]
        copied[0]["_figure_candidates"] = [candidate for candidate in candidates if isinstance(candidate, dict)]
        return copied

    def _safe_int(self, value: Any) -> int | None:
        try:
            if value is None or value == "":
                return None
            return int(value)
        except Exception:
            return None

    def _caption_matches_previous_figure(self, figure: dict[str, Any], item: dict[str, Any]) -> bool:
        figure_caption_index = self._safe_int(figure.get("caption_body_index"))
        item_body_index = self._safe_int(item.get("body_index"))
        return figure_caption_index is not None and item_body_index is not None and figure_caption_index == item_body_index

    def _drawing_image_id_for_item(
        self,
        item: dict[str, Any],
        *,
        image_ids: list[str],
        assets: dict[str, dict[str, str]],
        used_image_ids: set[str],
        image_cursor: int,
    ) -> tuple[str | None, int]:
        asset_images = assets.get("images") or {}
        for image_id in self._drawing_image_ids(item):
            if image_id in asset_images and image_id not in used_image_ids:
                return image_id, image_cursor
        while image_cursor < len(image_ids):
            fallback_id = image_ids[image_cursor]
            image_cursor += 1
            if fallback_id not in used_image_ids:
                return fallback_id, image_cursor
        return None, image_cursor

    def _drawing_image_ids(self, item: dict[str, Any]) -> list[str]:
        result: list[str] = []
        raw_ids = item.get("drawing_image_ids")
        if isinstance(raw_ids, list):
            for value in raw_ids:
                image_id = str(value or "").strip()
                if image_id and image_id not in result:
                    result.append(image_id)
        refs = item.get("drawing_image_refs")
        if isinstance(refs, list):
            for ref in refs:
                if not isinstance(ref, dict):
                    continue
                image_id = str(ref.get("image_id") or "").strip()
                if image_id and image_id not in result:
                    result.append(image_id)
        return result

    def _abstract_markdown(self, items: list[dict[str, Any]], *, title: str) -> str:
        lines = [title, ""]
        for item in items:
            text = str(item.get("text") or "")
            if not text:
                continue
            if item.get("role_hint") in {"cn_abstract_title", "en_abstract_title"}:
                continue
            lines.extend([text, ""])
        return "\n".join(lines).rstrip() + "\n"

    def _references_markdown(self, items: list[dict[str, Any]]) -> str:
        lines = ["# 参考文献", ""]
        for entry in self._reference_entries(items):
            lines.extend([str(entry.get("display_text") or entry.get("raw_text") or ""), ""])
        return "\n".join(lines).rstrip() + "\n"

    def _reference_index(
        self,
        reference_items: list[dict[str, Any]],
        markdown_files: dict[str, str],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        references = [
            {
                "id": f"ref_{int(entry['number'])}",
                "number": int(entry["number"]),
                "raw_text": str(entry.get("display_text") or entry.get("raw_text") or ""),
                "body_text": str(entry.get("body_text") or ""),
                "source": "REFERENCES.md",
                "source_body_index": entry.get("source_body_index"),
                "source_paragraph_index": entry.get("source_paragraph_index"),
                "source_numbering": entry.get("source_numbering") or {},
                "source_numbering_kind": entry.get("source_numbering_kind"),
            }
            for entry in self._reference_entries(reference_items)
        ]
        inline: list[dict[str, Any]] = []
        for filename, text in markdown_files.items():
            if filename == "REFERENCES.md":
                continue
            for match in re.finditer(r"\[(\d+)\]", text):
                inline.append({"number": int(match.group(1)), "text": match.group(0), "file": filename})
        return references, inline

    def _reference_entries(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        next_number = 1
        for item in items:
            if item.get("type") not in {None, "paragraph"}:
                continue
            text = str(item.get("text") or "").strip()
            if not text or item.get("role_hint") == "references_title":
                continue
            if item.get("role_hint") == "chapter_heading_candidate" and entries:
                break
            explicit = re.match(r"^\[(\d+)\]\s*(.*)$", text)
            numbering = item.get("numbering") if isinstance(item.get("numbering"), dict) else None
            if explicit:
                number = int(explicit.group(1))
                body_text = explicit.group(2).strip()
                source_numbering_kind = "textual"
                next_number = max(next_number, number + 1)
            else:
                number = next_number
                body_text = text
                source_numbering_kind = "word_numPr" if numbering else "sequential_fallback"
                next_number += 1
            if not body_text:
                continue
            entries.append(
                {
                    "number": number,
                    "display_text": f"[{number}] {body_text}",
                    "raw_text": text,
                    "body_text": body_text,
                    "source_body_index": item.get("body_index"),
                    "source_paragraph_index": item.get("paragraph_index"),
                    "source_numbering": numbering or {},
                    "source_numbering_kind": source_numbering_kind,
                }
            )
        return entries

    def _write_package_files(self, output_dir: Path, package: dict[str, Any]) -> None:
        manifest: Phase111Manifest = package["manifest"]
        manifest.write_json(output_dir / "manifest.json")
        for name, content in package["markdown_files"].items():
            (output_dir / name).write_text(content, encoding="utf-8")
        TableIndex(package["tables"]).write_json(output_dir / "table_index.json")
        FigureIndex(package["figures"]).write_json(output_dir / "figure_index.json")
        ReferenceIndex(package["references"], inline_citations=package["inline_citations"]).write_json(output_dir / "reference_index.json")
        EquationIndex(package["equations"]).write_json(output_dir / "equation_index.json")

    def _write_structure_index(self, output_dir: Path, package: dict[str, Any]) -> dict[str, Any]:
        manifest: Phase111Manifest = package["manifest"]
        markdown_files = package.get("markdown_files") if isinstance(package.get("markdown_files"), dict) else {}
        heading_tree: list[dict[str, Any]] = []
        sections: list[dict[str, Any]] = []
        ordered_files = [
            manifest.abstract_cn_file,
            manifest.abstract_en_file,
            *list(manifest.chapter_order),
        ]
        seen_paths: set[str] = set()
        for order, path in enumerate(ordered_files, start=1):
            if not path or path in seen_paths:
                continue
            seen_paths.add(path)
            content = str(markdown_files.get(path) or "")
            section_type = self._section_type_for_path(path, manifest)
            file_headings: list[dict[str, Any]] = []
            for line_no, line in enumerate(content.splitlines(), start=1):
                match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
                if not match:
                    continue
                markdown_level = len(match.group(1))
                text = match.group(2).strip()
                semantic_level = self._semantic_heading_level(text, markdown_level, section_type)
                record = {
                    "path": path,
                    "line": line_no,
                    "markdown_level": markdown_level,
                    "semantic_level": semantic_level,
                    "text": text,
                    "section_type": section_type,
                }
                heading_tree.append(record)
                file_headings.append(record)
            sections.append(
                {
                    "path": path,
                    "order": order,
                    "section_type": section_type,
                    "title": file_headings[0]["text"] if file_headings else "",
                    "heading_count": len(file_headings),
                    "headings": file_headings,
                }
            )
        payload = {
            "schema_version": PHASE111_STRUCTURE_INDEX_SCHEMA_VERSION,
            "status": "PASS",
            "source": "deterministic_section_boundary+renderer_semantic_guard",
            "sections": sections,
            "heading_tree": heading_tree,
            "summary": {
                "section_count": len(sections),
                "heading_count": len(heading_tree),
                "chapter_count": len([section for section in sections if section["section_type"] == "chapter"]),
                "reference_recorded": any(section["section_type"] == "references" for section in sections),
            },
        }
        (output_dir / "structure_index.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload

    def _semantic_heading_level(self, text: str, markdown_level: int, section_type: str) -> int:
        if section_type in {"abstract_cn", "abstract_en", "references"}:
            return 1
        compact = re.sub(r"\s+", "", str(text or ""))
        if re.match(r"^第[一二三四五六七八九十百零〇\d]+章", compact):
            return 1
        match = re.match(r"^\d+(?:\.\d+)+", compact)
        if match:
            return min(match.group(0).count(".") + 1, 6)
        if re.match(r"^\d+[\s\u3000]+", str(text or "")):
            return 1
        return markdown_level

    def _content_lock_report(
        self,
        baseline_package: dict[str, Any],
        candidate_package: dict[str, Any],
        *,
        mode: str,
        ai_status: str,
    ) -> dict[str, Any]:
        baseline_files = baseline_package.get("markdown_files") if isinstance(baseline_package.get("markdown_files"), dict) else {}
        candidate_files = candidate_package.get("markdown_files") if isinstance(candidate_package.get("markdown_files"), dict) else {}
        manifest = baseline_package.get("manifest")
        issues: list[dict[str, Any]] = []
        checked_files = 0
        for path in self._content_lock_file_order(baseline_files, manifest):
            baseline_units = self._locked_content_units(str(baseline_files.get(path) or ""), include_headings=False)
            candidate_units = self._locked_content_units(str(candidate_files.get(path) or ""), include_headings=False)
            checked_files += 1
            for unit in baseline_units:
                if unit["fingerprint"] not in {item["fingerprint"] for item in candidate_units}:
                    issues.append(
                        {
                            "severity": "blocking",
                            "code": "locked_content_missing",
                            "path": path,
                            "line": unit["line"],
                            "text": unit["text"][:120],
                        }
                    )
            baseline_fingerprints = {item["fingerprint"] for item in baseline_units}
            for unit in candidate_units:
                if unit["fingerprint"] not in baseline_fingerprints:
                    issues.append(
                        {
                            "severity": "blocking",
                            "code": "locked_content_added",
                            "path": path,
                            "line": unit["line"],
                            "text": unit["text"][:120],
                        }
                    )
        status = "FAIL" if issues else "PASS"
        return {
            "schema_version": PHASE111_CONTENT_LOCK_REPORT_SCHEMA_VERSION,
            "status": status,
            "mode": mode,
            "ai_status": ai_status,
            "baseline": "deterministic_source_markdown_package",
            "checked_files": checked_files,
            "rules": [
                "Markdown heading display changes are allowed.",
                "Non-heading thesis content lines must be preserved one-for-one after normalization.",
                "Table, figure and equation placeholders are program-owned and locked.",
            ],
            "issues": issues[:200],
            "summary": {
                "blocking_count": len(issues),
                "checked_files": checked_files,
                "content_edit": "forbidden",
            },
        }

    def _content_lock_file_order(self, markdown_files: dict[str, Any], manifest: Any) -> list[str]:
        order: list[str] = []
        for candidate in [
            getattr(manifest, "abstract_cn_file", "00-摘要.md"),
            getattr(manifest, "abstract_en_file", "00-Abstract.md"),
            *list(getattr(manifest, "chapter_order", [])),
        ]:
            if candidate and candidate in markdown_files and candidate not in order:
                order.append(candidate)
        for path in markdown_files:
            if path.endswith(".md") and path not in order and path != "toc_source_evidence.md":
                order.append(path)
        return order

    def _locked_content_units(self, markdown: str, *, include_headings: bool) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for line_no, raw_line in enumerate(str(markdown or "").splitlines(), start=1):
            text = raw_line.strip()
            if not text:
                continue
            if text.startswith("<!--") and text.endswith("-->"):
                continue
            is_heading = bool(re.match(r"^#{1,6}\s+", text))
            if is_heading and not include_headings:
                continue
            normalized = self._normalize_locked_content_line(text)
            if not normalized:
                continue
            result.append({"line": line_no, "text": text, "fingerprint": normalized})
        return result

    def _normalize_locked_content_line(self, text: str) -> str:
        value = re.sub(r"^#{1,6}\s+", "", str(text or "").strip())
        value = re.sub(r"\s+", "", value)
        value = value.replace("（", "(").replace("）", ")").replace("，", ",").replace("。", ".")
        return value.lower()

    def _slice_between(self, items: list[dict[str, Any]], start: int | None, end: int | None) -> list[dict[str, Any]]:
        if start is None:
            return []
        return items[start : end if end is not None else len(items)]

    def _first_not_none_after(self, start: int | None, candidates: list[int | None]) -> int | None:
        valid = [candidate for candidate in candidates if candidate is not None and (start is None or candidate > start)]
        return min(valid) if valid else None

    def _find_index(self, items: list[dict[str, Any]], predicate: Any) -> int | None:
        for index, item in enumerate(items):
            if predicate(item):
                return index
        return None

    def _first_body_chapter_index(
        self,
        items: list[dict[str, Any]],
        *,
        cn_idx: int | None,
        en_idx: int | None,
        toc_idx: int | None,
        references_idx: int | None,
    ) -> int | None:
        landmarks = [idx for idx in [cn_idx, en_idx, toc_idx] if idx is not None]
        body_start = (max(landmarks) + 1) if landmarks else 0
        end = references_idx if references_idx is not None else len(items)
        numeric_candidate: int | None = None
        trusted_candidate: int | None = None
        for index in range(body_start, end):
            item = items[index]
            text = str(item.get("text") or "").strip()
            if item.get("role_hint") == "chapter_heading_candidate" and self._is_body_chapter_heading(text):
                if trusted_candidate is not None:
                    return trusted_candidate
                return index
            if trusted_candidate is None and self._is_trusted_body_chapter_candidate(items, index):
                trusted_candidate = index
            if numeric_candidate is None and self._is_body_chapter_heading(text):
                numeric_candidate = index
        if trusted_candidate is not None:
            return trusted_candidate
        if numeric_candidate is not None:
            return numeric_candidate
        for index in range(body_start, end):
            if items[index].get("role_hint") == "chapter_heading_candidate":
                return index
        return None

    def _is_body_chapter_heading(self, text: str) -> bool:
        compact = re.sub(r"\s+", "", str(text or ""))
        if not compact or len(compact) > 60 or "：" in compact or ":" in compact or "。" in compact:
            return False
        if re.match(r"^第[一二三四五六七八九十百零〇\d]+章", compact):
            return True
        if not re.match(r"^\d+[\s\u3000]+[^\d\s]", str(text or "").strip()):
            return False
        if re.search(r"[\u4e00-\u9fffA-Za-z]\d+$", compact):
            return False
        return True

    def _is_trusted_body_chapter_candidate(self, items: list[dict[str, Any]], index: int) -> bool:
        item = items[index]
        if item.get("role_hint") != "chapter_heading_candidate":
            return False
        text = str(item.get("text") or "").strip()
        compact = re.sub(r"\s+", "", text)
        if not compact or len(compact) > 40:
            return False
        if "：" in text or ":" in text or "。" in text:
            return False
        if compact in {
            "摘要",
            "中文摘要",
            "Abstract",
            "abstract",
            "目录",
            "参考文献",
            "致谢",
            "附录",
            "毕业设计论文原创性声明",
            "毕业论文原创性声明",
            "毕业设计论文版权使用授权声明",
            "版权使用授权声明",
        }:
            return False
        if compact in {"绪论", "绪言", "引言", "前言", "概论", "概述"}:
            return True
        for next_item in items[index + 1 : index + 8]:
            if next_item.get("role_hint") == "chapter_heading_candidate":
                break
            next_text = re.sub(r"\s+", "", str(next_item.get("text") or ""))
            if next_item.get("role_hint") in {"subheading_candidate", "heading_2_candidate", "heading_3_candidate"} and re.match(r"^1[.．]\d+", next_text):
                return True
        return False

    def _toc_evidence_markdown(self, items: list[dict[str, Any]]) -> str:
        lines = [
            "# TOC Source Evidence",
            "",
            "<!-- Raw source TOC evidence for validation only. Renderer must ignore this file. -->",
            "",
        ]
        for item in items:
            text = str(item.get("text") or "").strip()
            if text:
                lines.append(text)
        return "\n".join(lines).rstrip() + "\n"

    def _format_heading_display(self, text: str, level: int, chapter_number: int, policy: dict[str, Any]) -> str:
        original = str(text or "").strip()
        if not original:
            return original
        if level == 1:
            level_policy = policy.get("heading_1") if isinstance(policy.get("heading_1"), dict) else {}
            core_title, source_number = self._split_chapter_heading_core(original, chapter_number)
            display_core = self._format_h1_core_title(core_title, level_policy)
            numbering_style = str(level_policy.get("numbering_style") or "preserve")
            if numbering_style == "chapter_prefix":
                sep = " " if level_policy.get("chapter_marker_separator", "space") != "none" else ""
                number = source_number if source_number is not None else chapter_number
                return f"第{number}章{sep}{display_core}".strip()
            if numbering_style == "leading_number":
                sep = " " if level_policy.get("number_title_separator", "space") != "none" else ""
                number = source_number if source_number is not None else chapter_number
                return f"{number}{sep}{display_core}".strip()
            return original

        level_key = f"heading_{level}"
        level_policy = policy.get(level_key) if isinstance(policy.get(level_key), dict) else {}
        separator = str(level_policy.get("number_title_separator") or "preserve")
        if separator not in {"space", "none"}:
            return original
        match = re.match(r"^\s*(\d+(?:\.\d+)+)\s*(\S.*)$", original)
        if not match:
            return original
        title = match.group(2).strip()
        sep = self._subheading_number_title_separator(separator, title)
        return f"{match.group(1)}{sep}{title}"

    def _subheading_number_title_separator(self, separator: str, title: str) -> str:
        if separator == "space":
            return " "
        if separator == "none" and re.match(r"^[A-Za-z]", str(title or "")):
            return " "
        return ""

    def _format_h1_core_title(self, core_title: str, level_policy: dict[str, Any]) -> str:
        title = re.sub(r"\s+", " ", str(core_title or "").strip())
        compact = re.sub(r"\s+", "", title)
        if (
            level_policy.get("title_spacing") == "space_between_short_cjk_chars"
            and 2 <= len(compact) <= 3
            and re.fullmatch(r"[\u4e00-\u9fff]+", compact or "")
        ):
            return " ".join(compact)
        return title

    def _split_chapter_heading_core(self, text: str, fallback_number: int | None) -> tuple[str, int | None]:
        value = str(text or "").strip()
        chapter_match = re.match(r"^\s*第\s*([一二三四五六七八九十百零〇\d]+)\s*章\s*(.*)$", value)
        if chapter_match:
            number = self._chapter_number_value(chapter_match.group(1), fallback_number)
            return chapter_match.group(2).strip() or value, number
        numeric_match = re.match(r"^\s*(\d+)\s+(.*)$", value)
        if numeric_match:
            return numeric_match.group(2).strip() or value, int(numeric_match.group(1))
        return value, fallback_number

    def _chapter_number_value(self, raw: str, fallback: int | None) -> int | None:
        value = str(raw or "").strip()
        if value.isdigit():
            return int(value)
        digits = {
            "零": 0,
            "〇": 0,
            "一": 1,
            "二": 2,
            "三": 3,
            "四": 4,
            "五": 5,
            "六": 6,
            "七": 7,
            "八": 8,
            "九": 9,
        }
        if value in digits:
            return digits[value]
        if value == "十":
            return 10
        if value.startswith("十") and len(value) == 2 and value[1] in digits:
            return 10 + digits[value[1]]
        if value.endswith("十") and len(value) == 2 and value[0] in digits:
            return digits[value[0]] * 10
        if "十" in value:
            left, right = value.split("十", 1)
            if left in digits and right in digits:
                return digits[left] * 10 + digits[right]
        return fallback

    def _source_heading_level(self, text: str, role: str) -> int:
        if role == "heading_3_candidate":
            return 3
        if role == "heading_2_candidate":
            return 2
        compact = re.sub(r"\s+", "", str(text or ""))
        match = re.match(r"^\d+(?:\.\d+)+", compact)
        if match:
            return min(match.group(0).count(".") + 1, 6)
        return 2

    def _chapter_name(self, title: str, number: int) -> str:
        cleaned = re.sub(r"^第\s*[一二三四五六七八九十百零〇\d]+\s*章\s*", "", title).strip()
        return cleaned or f"第{number}章"

    def _safe_filename(self, filename: str) -> str:
        return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", filename).strip(" .") or "chapter.md"
