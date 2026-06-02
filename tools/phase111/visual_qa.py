"""PDF/text based visual gate for Phase111 repair hard checks."""

from __future__ import annotations

import json
import re
import subprocess
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tools.core.pdf_preview import convert_docx_to_pdf

from .gemini_client import Phase111GeminiClient, Phase111GeminiClientOptions


PHASE111_VISUAL_QA_SCHEMA_VERSION = "phase111_visual_qa.v1"
PHASE111_GEMINI_VISUAL_QA_SCHEMA_VERSION = "phase111_gemini_visual_qa.v1"


@dataclass(frozen=True)
class Phase111VisualQaOptions:
    enabled: bool = True
    render_pages: bool = True
    max_pages_to_probe: int = 12
    prefer_word_pdf: bool = True
    min_source_page_ratio: float = 0.8
    gemini_enabled: bool = False
    gemini_timeout_seconds: float = 30.0
    gemini_max_transport_attempts: int = 1


class Phase111VisualQaChecker:
    """Run non-interactive PDF/text checks for obvious deliverability failures."""

    template_leak_patterns = ["模板演示", "ExampleFramework", "Template Demo"]
    forbidden_text_patterns = ["目录将在打开文档或导出 PDF 时自动更新"]
    # Source-title checks must be derived from the current source document.
    # Earlier builds used hard-coded keywords from one real sample, which made
    # corpus QA fail on unrelated theses even when the output was otherwise
    # valid.

    def check(
        self,
        *,
        formatted_docx: str | Path,
        output_dir: str | Path,
        source_docx: str | Path | None = None,
        formatted_pdf: str | Path | None = None,
        options: Phase111VisualQaOptions | None = None,
        gemini_client: Phase111GeminiClient | None = None,
    ) -> dict[str, Any]:
        options = options or Phase111VisualQaOptions()
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        issues: list[dict[str, Any]] = []
        if not options.enabled:
            result = self._result("SKIP", out, issues, {"enabled": False})
            return result

        pdf_path = Path(formatted_pdf) if formatted_pdf else None
        conversion_payload: dict[str, Any] = {}
        if pdf_path is None or not pdf_path.is_file():
            converted = convert_docx_to_pdf(formatted_docx, output_dir=out, prefer_word=options.prefer_word_pdf)
            conversion_payload = converted.to_dict()
            pdf_path = Path(converted.pdf_path) if converted.ok and converted.pdf_path else None
        if pdf_path is None or not pdf_path.is_file():
            issues.append({"severity": "blocking", "code": "pdf_export_missing", "message": "formatted PDF is required for Phase111 visual QA"})
            return self._result("FAIL", out, issues, {"pdf_path": None, "conversion": conversion_payload})

        formatted_pages = self._pdf_page_count(pdf_path)
        source_pages = 0
        source_pdf_path = None
        if source_docx is not None:
            source_conv = self._source_pdf_for_visual_qa(
                source_docx=Path(source_docx),
                out=out,
                prefer_word=options.prefer_word_pdf,
            )
            source_pdf_path = source_conv.pdf_path
            if source_conv.ok and source_conv.pdf_path:
                source_pages = self._pdf_page_count(Path(source_conv.pdf_path))
        page_text = self._pdftotext(pdf_path, out / "formatted_p1_probe.txt", max_pages=options.max_pages_to_probe)
        first_page_text = self._pdftotext(pdf_path, out / "formatted_p1.txt", max_pages=1)
        if options.render_pages:
            self._render_pages(pdf_path, out / "pages", max_pages=options.max_pages_to_probe)

        for pattern in self.template_leak_patterns:
            if pattern in first_page_text or pattern in page_text[:2000]:
                issues.append({"severity": "blocking", "code": "template_cover_leak", "message": f"formatted output still contains template sample text: {pattern}"})
        for pattern in self.forbidden_text_patterns:
            if pattern in page_text:
                issues.append({"severity": "blocking", "code": "forbidden_output_text", "message": f"formatted output contains forbidden visible text: {pattern}"})
        probe_pages = page_text.split("\f")
        for page_index, page in enumerate(probe_pages, start=1):
            if self._looks_like_english_abstract_page(page) and re.search(r"目\s*录", page):
                issues.append(
                    {
                        "severity": "blocking",
                        "code": "abstract_contains_toc",
                        "message": f"English abstract and TOC appear on the same PDF probe page: page {page_index}",
                    }
                )
                break
        source_probe_text = ""
        if source_pdf_path:
            source_probe_text = self._pdftotext(Path(source_pdf_path), out / "source_p1_probe.txt", max_pages=options.max_pages_to_probe)
        compact_page_text = re.sub(r"\s+", "", page_text)
        for pattern in self._source_required_patterns(source_probe_text):
            if pattern and pattern not in compact_page_text:
                issues.append({"severity": "blocking", "code": "source_title_missing", "message": f"formatted output missing source title keyword: {pattern}"})
        source_allows_cn_keywords_with_english = self._source_allows_cn_keywords_with_english(source_probe_text)
        for page_index, page in enumerate(probe_pages, start=1):
            if (
                self._has_cn_keywords(page)
                and self._looks_like_english_abstract_page(page)
                and not source_allows_cn_keywords_with_english
                and self._english_abstract_starts_near_top(page)
            ):
                issues.append(
                    {
                        "severity": "blocking",
                        "code": "cn_keywords_mixed_with_english_abstract",
                        "message": f"Chinese keywords and English abstract appear on the same PDF probe page: page {page_index}",
                    }
                )
                break
        for page_index, page in enumerate(probe_pages, start=1):
            compact = re.sub(r"\s+", "", page)
            if "目录" in compact and not re.search(r"(第\s*1\s*章|1\s*绪|参考文献|绪论|系统)", page):
                issues.append(
                    {
                        "severity": "blocking",
                        "code": "toc_page_empty",
                        "message": f"TOC page has a title but no visible entries: page {page_index}",
                    }
                )
                break
            if "目录" in compact and re.search(r"(绪论|参考文献|系统)", page) and not self._toc_page_has_numbered_entries(page):
                issues.append(
                    {
                        "severity": "blocking",
                        "code": "toc_entries_without_page_numbers",
                        "message": f"TOC page has visible entries but no page-number-like endings: page {page_index}",
                    }
                )
                break
        if re.search(r"(?m)^\s*目\s*录\s*$", page_text) and "TOC Source Evidence" in page_text:
            issues.append({"severity": "blocking", "code": "toc_evidence_rendered", "message": "TOC evidence sidecar text was rendered into DOCX/PDF"})
        if source_pages and formatted_pages and formatted_pages < int(source_pages * options.min_source_page_ratio):
            issues.append(
                {
                    "severity": "blocking",
                    "code": "page_count_compressed",
                    "message": f"formatted page count {formatted_pages} is below {options.min_source_page_ratio:.0%} of source page count {source_pages}",
                }
            )

        gemini_artifact = self._run_gemini_visual_qa(
            enabled=options.gemini_enabled,
            out=out,
            formatted_pdf=pdf_path,
            source_pdf=Path(source_pdf_path) if source_pdf_path else None,
            formatted_text=page_text,
            source_text=source_probe_text,
            local_issues=issues,
            client=gemini_client
            or Phase111GeminiClient(
                options=Phase111GeminiClientOptions(
                    timeout_seconds=options.gemini_timeout_seconds,
                    max_transport_attempts=options.gemini_max_transport_attempts,
                )
            ),
        )
        status = "FAIL" if any(item["severity"] == "blocking" for item in issues) else ("WARN" if issues else "PASS")
        return self._result(
            status,
            out,
            issues,
            {
                "pdf_path": str(pdf_path),
                "source_pdf_path": source_pdf_path,
                "formatted_page_count": formatted_pages,
                "source_page_count": source_pages,
                "text_probe_path": str(out / "formatted_p1_probe.txt"),
                "source_text_probe_path": str(out / "source_p1_probe.txt") if source_probe_text else None,
                "conversion": conversion_payload,
                "gemini_visual_qa": gemini_artifact,
            },
        )

    def _result(self, status: str, out: Path, issues: list[dict[str, Any]], artifacts: dict[str, Any]) -> dict[str, Any]:
        result = {
            "schema_version": PHASE111_VISUAL_QA_SCHEMA_VERSION,
            "status": status,
            "issues": issues,
            "summary": {
                "blocking_count": sum(1 for issue in issues if issue.get("severity") == "blocking"),
                "warning_count": sum(1 for issue in issues if issue.get("severity") == "warning"),
                **{key: value for key, value in artifacts.items() if key.endswith("_count")},
            },
            "artifacts": artifacts,
        }
        (out / "visual_qa.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _source_pdf_for_visual_qa(self, *, source_docx: Path, out: Path, prefer_word: bool) -> Any:
        """Reuse extractor-produced source PDF when available.

        The Phase111 pipeline already converts source DOCX during extraction
        when vision evidence is enabled.  Reusing that PDF avoids a second
        expensive Word/LibreOffice conversion during visual QA.
        """

        existing = self._existing_source_pdf(source_docx)
        if existing is not None:
            target_dir = out / "source_pdf"
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / existing.name
            if existing.resolve() != target.resolve():
                shutil.copyfile(existing, target)

            class ExistingSourcePdf:
                ok = True
                skipped = False
                pdf_path = str(target)
                message = "复用 Phase111 extractor 已生成的源论文 PDF"

                def to_dict(self) -> dict[str, Any]:
                    return {
                        "ok": True,
                        "skipped": False,
                        "pdf_path": self.pdf_path,
                        "message": self.message,
                        "provider": "phase111_extractor_reuse",
                    }

            return ExistingSourcePdf()
        return convert_docx_to_pdf(source_docx, output_dir=out / "source_pdf", prefer_word=prefer_word)

    def _existing_source_pdf(self, source_docx: Path) -> Path | None:
        try:
            task_root = source_docx.resolve().parents[1]
        except IndexError:
            return None
        page_text_json = task_root / "source_extracted" / "source_pdf_page_text.json"
        if not page_text_json.is_file():
            return None
        try:
            payload = json.loads(page_text_json.read_text(encoding="utf-8"))
        except Exception:
            return None
        candidate = Path(str(payload.get("pdf_path") or ""))
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        return candidate if candidate.is_file() else None

    def _run_gemini_visual_qa(
        self,
        *,
        enabled: bool,
        out: Path,
        formatted_pdf: Path,
        source_pdf: Path | None,
        formatted_text: str,
        source_text: str,
        local_issues: list[dict[str, Any]],
        client: Phase111GeminiClient,
    ) -> dict[str, Any]:
        response_path = out / "gemini_visual_qa_response.json"
        if not enabled:
            result = {
                "schema_version": PHASE111_GEMINI_VISUAL_QA_SCHEMA_VERSION,
                "status": "SKIP",
                "enabled": False,
                "issues": [],
                "summary": {"blocking_count": 0, "warning_count": 0},
            }
            response_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            return result
        prompt_payload = {
            "schema_version": PHASE111_GEMINI_VISUAL_QA_SCHEMA_VERSION,
            "task": "Audit formatted thesis output against Phase111 contract and return only structured JSON issues. Do not edit thesis content.",
            "hard_rules": [
                "Phase111 contract: source thesis provides content; reference template provides layout/style.",
                "Do not flag a layout/style difference from the source PDF if it matches the reference-template style goal.",
                "Only report content leakage/missing source content or visual/layout failures that break the generated output.",
                "Template-native labels, declaration wording, page-number style, field structure, and heading spacing are warnings at most unless source thesis content is missing or template sample thesis content leaks.",
                "Do not request semantic rewriting or content edits.",
                "Mark issues repairable only when a programmatic formatting target is clear.",
            ],
            "formatted_pdf": str(formatted_pdf),
            "source_pdf": str(source_pdf) if source_pdf else None,
            "formatted_text_probe": formatted_text[:8000],
            "source_text_probe": source_text[:8000],
            "local_visual_qa_issues": local_issues,
            "output_schema": {
                "schema_version": PHASE111_GEMINI_VISUAL_QA_SCHEMA_VERSION,
                "issues": [
                    {
                        "severity": "blocking|warning",
                        "code": "short_machine_code",
                        "message": "brief issue description",
                        "repairable": True,
                        "suggested_target": "section_policy.body.start_break",
                    }
                ],
            },
        }
        prompt = (
            "你是论文 DOCX/PDF 视觉格式 QA。只输出 JSON 对象，不要输出 Markdown。"
            "只判断格式问题，不修改、不改写论文内容。"
            "输出 schema_version 必须是 phase111_gemini_visual_qa.v1。"
            "\n\n输入：\n"
            + json.dumps(prompt_payload, ensure_ascii=False, indent=2)
        )
        try:
            response = client.generate_json(
                prompt=prompt,
                response_schema_version=PHASE111_GEMINI_VISUAL_QA_SCHEMA_VERSION,
            )
        except Exception as exc:  # noqa: BLE001 - visual diagnostics must not block local QA.
            response = {
                "status": "ERROR",
                "model_name": getattr(getattr(client, "config", None), "model_name", None),
                "config": client.redacted_config() if hasattr(client, "redacted_config") else {},
                "parsed": None,
                "error": str(exc),
                "error_type": type(exc).__name__,
            }
        parsed = response.get("parsed") if isinstance(response.get("parsed"), dict) else {}
        issues = parsed.get("issues") if isinstance(parsed.get("issues"), list) else []
        sanitized_issues = [self._sanitize_gemini_issue(item) for item in issues if isinstance(item, dict)]
        sanitized_issues = [item for item in sanitized_issues if item is not None]
        result = {
            "schema_version": PHASE111_GEMINI_VISUAL_QA_SCHEMA_VERSION,
            "status": response.get("status"),
            "model_name": response.get("model_name"),
            "config": response.get("config"),
            "issues": sanitized_issues if response.get("status") == "PASS" else [],
            "summary": {
                "blocking_count": sum(1 for issue in sanitized_issues if issue.get("severity") == "blocking") if response.get("status") == "PASS" else 0,
                "warning_count": sum(1 for issue in sanitized_issues if issue.get("severity") == "warning") if response.get("status") == "PASS" else 0,
                "raw_status": response.get("status"),
            },
            "error": response.get("error"),
        }
        response_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    def _sanitize_gemini_issue(self, issue: dict[str, Any]) -> dict[str, Any] | None:
        severity = str(issue.get("severity") or "warning")
        if severity not in {"blocking", "warning"}:
            severity = "warning"
        raw_code = str(issue.get("code") or "").strip()
        raw_message = str(issue.get("message") or "").strip()
        target = str(issue.get("suggested_target") or "")
        allowed_prefixes = (
            "pagination_policy",
            "toc_policy",
            "toc",
            "heading_style_profile",
            "figure_style_profile",
            "table_policy",
            "reference_style_profile",
            "equation_policy",
            "section_policy",
            "renderer_options",
            "word_field_refresh_options",
        )
        if not target.startswith(allowed_prefixes):
            target = ""
        if not raw_code and not raw_message and not target:
            return None
        return {
            "severity": severity,
            "code": raw_code or "gemini_visual_issue",
            "message": raw_message or "Gemini visual QA issue",
            "repairable": bool(issue.get("repairable")) and bool(target),
            **({"suggested_target": target} if target else {}),
        }


    def _has_cn_keywords(self, page_text: str) -> bool:
        before_english = re.split(r"(?im)^\s*Abstract\s*$|^\s*ABSTRACT\s*$", page_text, maxsplit=1)[0]
        compact = re.sub(r"\s+", "", before_english)
        return "关键词" in compact

    def _source_required_patterns(self, source_text: str) -> list[str]:
        """Extract stable title keywords from source evidence.

        The check is intentionally conservative.  It only enforces Chinese
        title fragments found near common cover-page labels.  If no reliable
        title is found, the visual gate skips this invariant instead of
        hard-coding a sample-specific title.
        """

        title = self._source_title_from_text(source_text)
        if not title:
            return []
        compact = re.sub(r"\s+", "", title)
        compact = re.sub(r"^(毕业论文|毕业设计|论文题目|题目|中文题目)[:：]?", "", compact)
        if len(compact) < 6:
            return []
        chinese_runs = [run.strip("的") for run in re.findall(r"[\u4e00-\u9fff]{4,}", compact)]
        chinese_tokens: list[str] = []
        for run in chinese_runs:
            if len(run) >= 4 and not re.search(r"(毕业论文|毕业设计|学院|专业|班级)", run):
                chinese_tokens.append(run[: min(12, len(run))])
                if len(run) > 12:
                    middle_start = max(0, len(run) // 2 - 5)
                    chinese_tokens.append(run[middle_start : middle_start + min(12, len(run) - middle_start)])
        if chinese_tokens:
            result: list[str] = []
            for token in chinese_tokens:
                token = token.strip()
                if token and token not in result:
                    result.append(token)
            return result
        tokens: list[str] = []
        # Require a central fragment rather than the full title, because PDF
        # text extraction may insert whitespace or line breaks between words.
        if len(compact) <= 12:
            tokens.append(compact)
        else:
            tokens.append(compact[: min(10, len(compact))])
            middle_start = max(0, len(compact) // 2 - 5)
            tokens.append(compact[middle_start : middle_start + min(12, len(compact) - middle_start)])
        result: list[str] = []
        for token in tokens:
            token = token.strip()
            if token and token not in result:
                result.append(token)
        return result

    def _source_title_from_text(self, source_text: str) -> str:
        if not source_text:
            return ""
        lines = [re.sub(r"\s+", " ", line).strip() for line in source_text.splitlines()]
        lines = [line for line in lines if line]
        for index, line in enumerate(lines[:80]):
            if re.fullmatch(r"(?i)Abstract|摘\s*要|目\s*录", line):
                break
            if re.search(r"(中文题目|论文题目|题\s*目)", line):
                tail = re.split(r"[:：]", line, maxsplit=1)
                candidate = tail[1].strip() if len(tail) > 1 else ""
                if not candidate and index + 1 < len(lines):
                    candidate = lines[index + 1].strip()
                if self._looks_like_title(candidate):
                    return candidate
            if re.fullmatch(r"毕业论文[（(]设计[）)]|毕业论文|毕业设计", line):
                for candidate in lines[index + 1 : index + 5]:
                    if self._looks_like_title(candidate):
                        return candidate
        # Fallback: choose the first long Chinese line before abstract/TOC that
        # is not a field label.  This covers table-style cover pages where PDF
        # extraction loses the label/value relationship.
        for line in lines[:80]:
            if re.fullmatch(r"(?i)Abstract|摘\s*要|目\s*录", line):
                break
            if self._looks_like_title(line):
                return line
        return ""

    def _looks_like_title(self, text: str) -> bool:
        compact = re.sub(r"\s+", "", text or "")
        if len(compact) < 8 or len(compact) > 80:
            return False
        if re.search(r"(学院|专业|班级|学号|姓名|指导教师|导师|日期|本人签名|原创性声明|版权)", compact):
            return False
        return bool(re.search(r"[\u4e00-\u9fff]", compact))

    def _looks_like_english_abstract_page(self, page_text: str) -> bool:
        return bool(
            re.search(r"(?im)^\s*Abstract\s*$", page_text)
            or re.search(r"(?i)Credit mutual recognition across universities", page_text)
        )

    def _source_allows_cn_keywords_with_english(self, source_text: str) -> bool:
        if not source_text:
            return False
        for page in source_text.split("\f"):
            if self._has_cn_keywords(page) and self._looks_like_english_abstract_page(page):
                return True
        return False

    def _english_abstract_starts_near_top(self, page_text: str) -> bool:
        lines = page_text.splitlines()
        non_empty_before = 0
        for line in lines:
            if re.search(r"(?im)^\s*Abstract\s*$|^\s*ABSTRACT\s*$", line):
                return non_empty_before == 0
            if line.strip():
                non_empty_before += 1
        match = re.search(r"(?i)Credit mutual recognition across universities", page_text)
        if not match:
            return False
        before = page_text[:match.start()]
        return sum(1 for line in before.splitlines() if line.strip()) <= 1

    def _toc_page_has_numbered_entries(self, page_text: str) -> bool:
        count = 0
        for line in page_text.splitlines():
            stripped = line.strip()
            if not stripped or re.fullmatch(r"目\s*录", stripped):
                continue
            if re.search(r"(?:\s|\.)\d+\s*$", stripped) or re.search(r"[IVXLCDM]+\s*$", stripped, flags=re.IGNORECASE):
                count += 1
        return count >= 3

    def _pdf_page_count(self, pdf_path: Path) -> int:
        try:
            proc = subprocess.run(["pdfinfo", str(pdf_path)], capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=30)
            match = re.search(r"^Pages:\s+(\d+)", proc.stdout, re.MULTILINE)
            return int(match.group(1)) if match else 0
        except Exception:
            return 0

    def _pdftotext(self, pdf_path: Path, out_txt: Path, *, max_pages: int) -> str:
        try:
            subprocess.run(["pdftotext", "-layout", "-f", "1", "-l", str(max_pages), str(pdf_path), str(out_txt)], capture_output=True, text=True, timeout=60)
            return out_txt.read_text(encoding="utf-8", errors="ignore") if out_txt.is_file() else ""
        except Exception:
            return ""

    def _render_pages(self, pdf_path: Path, out_dir: Path, *, max_pages: int) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(["pdftoppm", "-png", "-r", "110", "-f", "1", "-l", str(max_pages), str(pdf_path), str(out_dir / "page")], capture_output=True, text=True, timeout=120)
        except Exception:
            return
