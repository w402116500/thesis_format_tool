"""Phase111 Markdown package creation and validation helpers."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .schemas import (
    PHASE111_CONTENT_LOCK_REPORT_SCHEMA_VERSION,
    PHASE111_STRUCTURE_INDEX_SCHEMA_VERSION,
    EquationIndex,
    FigureIndex,
    Phase111Manifest,
    ReferenceIndex,
    TableIndex,
    ValidationIssue,
    ValidationReport,
)

IMAGE_RE = re.compile(r"!\[[^\]]*\]\((?P<path>[^)]+)\)")
TABLE_PLACEHOLDER_RE = re.compile(r"\[\[TABLE:(?P<id>[A-Za-z0-9_.-]+)\]\]")
EQUATION_PLACEHOLDER_RE = re.compile(r"\[\[EQUATION:(?P<id>[A-Za-z0-9_.-]+)\]\]")


@dataclass(frozen=True)
class Phase111TaskWorkspace:
    root: Path
    inputs: Path
    source_extracted: Path
    template_extracted: Path
    ai: Path
    normalized_md: Path
    render_rounds: Path

    def to_dict(self) -> dict[str, str]:
        return {
            "root": str(self.root),
            "inputs": str(self.inputs),
            "source_extracted": str(self.source_extracted),
            "template_extracted": str(self.template_extracted),
            "ai": str(self.ai),
            "normalized_md": str(self.normalized_md),
            "render_rounds": str(self.render_rounds),
        }


def create_task_workspace(base_dir: str | Path, task_id: str | None = None) -> Phase111TaskWorkspace:
    """Create the Phase111 task directory skeleton from the implementation plan."""

    root = Path(base_dir) / (task_id or f"task_{uuid.uuid4().hex}")
    workspace = Phase111TaskWorkspace(
        root=root,
        inputs=root / "inputs",
        source_extracted=root / "source_extracted",
        template_extracted=root / "template_extracted",
        ai=root / "ai",
        normalized_md=root / "normalized_md",
        render_rounds=root / "render_rounds",
    )
    for directory in [
        workspace.inputs,
        workspace.source_extracted / "pages",
        workspace.source_extracted / "assets" / "images",
        workspace.source_extracted / "assets" / "tables",
        workspace.source_extracted / "assets" / "equations",
        workspace.template_extracted / "pages",
        workspace.ai / "prompts",
        workspace.ai / "responses",
        workspace.normalized_md / "assets" / "images",
        workspace.normalized_md / "assets" / "tables",
        workspace.normalized_md / "assets" / "equations",
        workspace.render_rounds,
    ]:
        directory.mkdir(parents=True, exist_ok=True)
    return workspace


def create_sample_markdown_package(package_dir: str | Path, *, overwrite: bool = True) -> Path:
    """Create a minimal workflow_bundle-compatible Phase111 package.

    This sample is intentionally small but complete enough to exercise schema
    validation, renderer ordering, TOC policy, object indexes, and reference
    handling.
    """

    root = Path(package_dir)
    root.mkdir(parents=True, exist_ok=True)
    (root / "assets" / "images").mkdir(parents=True, exist_ok=True)
    (root / "assets" / "tables").mkdir(parents=True, exist_ok=True)
    (root / "assets" / "equations").mkdir(parents=True, exist_ok=True)

    manifest = Phase111Manifest(
        chapter_order=["01-绪论.md", "REFERENCES.md"],
    )
    files: dict[str, str] = {
        "manifest.json": json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2),
        "00-摘要.md": "# 摘  要\n\n这里是中文摘要示例。\n\n关键词：格式；模板；重排\n",
        "00-Abstract.md": "# Abstract\n\nThis is a sample abstract.\n\nKey words: format; template; rebuild\n",
        "01-绪论.md": "# 第1章 绪  论\n\n## 1.1 研究背景\n\n这里是第一章正文示例[1]。\n",
        "REFERENCES.md": "# 参考文献\n\n[1] 张三. 示例文献[J]. 示例期刊, 2024, 1(1): 1-2.\n",
    }
    for name, content in files.items():
        path = root / name
        if path.exists() and not overwrite:
            continue
        path.write_text(content, encoding="utf-8")

    TableIndex().write_json(root / "table_index.json")
    FigureIndex().write_json(root / "figure_index.json")
    ReferenceIndex(
        references=[
            {
                "id": "ref_1",
                "number": 1,
                "raw_text": "[1] 张三. 示例文献[J]. 示例期刊, 2024, 1(1): 1-2.",
                "source": "REFERENCES.md",
            }
        ],
        inline_citations=[
            {"number": 1, "text": "[1]", "chapter": 1, "file": "01-绪论.md"}
        ],
    ).write_json(root / "reference_index.json")
    EquationIndex().write_json(root / "equation_index.json")
    (root / "structure_index.json").write_text(
        json.dumps(
            {
                "schema_version": PHASE111_STRUCTURE_INDEX_SCHEMA_VERSION,
                "status": "PASS",
                "source": "sample_package",
                "sections": [
                    {
                        "path": "00-摘要.md",
                        "order": 1,
                        "section_type": "abstract_cn",
                        "title": "摘  要",
                        "heading_count": 1,
                        "headings": [{"path": "00-摘要.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "摘  要"}],
                    },
                    {
                        "path": "00-Abstract.md",
                        "order": 2,
                        "section_type": "abstract_en",
                        "title": "Abstract",
                        "heading_count": 1,
                        "headings": [{"path": "00-Abstract.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "Abstract"}],
                    },
                    {
                        "path": "01-绪论.md",
                        "order": 3,
                        "section_type": "chapter",
                        "title": "第1章 绪  论",
                        "heading_count": 2,
                        "headings": [
                            {"path": "01-绪论.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "第1章 绪  论"},
                            {"path": "01-绪论.md", "line": 3, "markdown_level": 2, "semantic_level": 2, "text": "1.1 研究背景"},
                        ],
                    },
                    {
                        "path": "REFERENCES.md",
                        "order": 4,
                        "section_type": "references",
                        "title": "参考文献",
                        "heading_count": 1,
                        "headings": [{"path": "REFERENCES.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "参考文献"}],
                    },
                ],
                "heading_tree": [
                    {"path": "00-摘要.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "摘  要", "section_type": "abstract_cn"},
                    {"path": "00-Abstract.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "Abstract", "section_type": "abstract_en"},
                    {"path": "01-绪论.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "第1章 绪  论", "section_type": "chapter"},
                    {"path": "01-绪论.md", "line": 3, "markdown_level": 2, "semantic_level": 2, "text": "1.1 研究背景", "section_type": "chapter"},
                    {"path": "REFERENCES.md", "line": 1, "markdown_level": 1, "semantic_level": 1, "text": "参考文献", "section_type": "references"},
                ],
                "summary": {"section_count": 4, "heading_count": 5, "chapter_count": 1, "reference_recorded": True},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (root / "content_lock_report.json").write_text(
        json.dumps(
            {
                "schema_version": PHASE111_CONTENT_LOCK_REPORT_SCHEMA_VERSION,
                "status": "PASS",
                "mode": "sample",
                "ai_status": "SKIP",
                "baseline": "deterministic_source_markdown_package",
                "checked_files": 4,
                "issues": [],
                "summary": {"blocking_count": 0, "checked_files": 4, "content_edit": "forbidden"},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return root


class Phase111PackageValidator:
    """Validate a normalized Phase111 Markdown package."""

    def validate(
        self,
        package_dir: str | Path,
        *,
        out_json: str | Path | None = None,
        require_audit_artifacts: bool = True,
    ) -> ValidationReport:
        root = Path(package_dir)
        issues: list[ValidationIssue] = []
        artifacts: dict[str, Any] = {"package_dir": str(root)}

        manifest_path = root / "manifest.json"
        manifest: Phase111Manifest | None = None
        raw_manifest: dict[str, Any] | None = None
        if not manifest_path.is_file():
            issues.append(ValidationIssue("blocking", "manifest_missing", "manifest.json", "manifest.json is required"))
        else:
            try:
                raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest = Phase111Manifest.from_dict(raw_manifest)
                if manifest.schema_version != Phase111Manifest().schema_version:
                    issues.append(
                        ValidationIssue(
                            "blocking",
                            "manifest_schema_version",
                            "manifest.json/schema_version",
                            f"unsupported manifest schema_version: {manifest.schema_version}",
                        )
                    )
            except Exception as exc:  # noqa: BLE001 - validation should capture malformed JSON.
                issues.append(
                    ValidationIssue(
                        "blocking",
                        "manifest_invalid_json",
                        "manifest.json",
                        f"cannot parse manifest.json: {exc}",
                    )
                )

        if manifest is not None:
            self._validate_manifest_files(root, manifest, issues)
            self._validate_manifest_policy(manifest, issues)

        index_payloads = self._validate_indexes(root, issues)
        if manifest is not None:
            self._validate_markdown_references(root, manifest, index_payloads, issues)
            self._validate_markdown_landmark_boundaries(root, manifest, issues)
            if require_audit_artifacts:
                self._validate_structure_index(root, manifest, issues)
        if require_audit_artifacts:
            self._validate_content_lock_report(root, issues)

        status = "FAIL" if any(issue.severity == "blocking" for issue in issues) else ("WARN" if issues else "PASS")
        summary = {
            "issue_count": len(issues),
            "blocking_count": sum(1 for issue in issues if issue.severity == "blocking"),
            "warning_count": sum(1 for issue in issues if issue.severity == "warning"),
            "chapter_count": len(manifest.chapter_order) if manifest else 0,
            "has_manifest": manifest is not None,
            "structure_index_recorded": (root / "structure_index.json").is_file(),
            "content_lock_recorded": (root / "content_lock_report.json").is_file(),
        }
        report = ValidationReport(status=status, issues=issues, summary=summary, artifacts=artifacts)
        if out_json is not None:
            report.write_json(out_json)
        return report

    def _validate_manifest_files(self, root: Path, manifest: Phase111Manifest, issues: list[ValidationIssue]) -> None:
        required = [
            ("abstract_cn_file", manifest.abstract_cn_file),
            ("abstract_en_file", manifest.abstract_en_file),
            ("reference_file", manifest.reference_file),
        ]
        for key, rel in required:
            if not rel:
                issues.append(ValidationIssue("blocking", f"{key}_missing", f"manifest.json/{key}", f"{key} is required"))
                continue
            if not (root / rel).is_file():
                issues.append(ValidationIssue("blocking", f"{key}_not_found", rel, f"required markdown file not found: {rel}"))

        if not manifest.chapter_order:
            issues.append(ValidationIssue("blocking", "chapter_order_empty", "manifest.json/chapter_order", "chapter_order must contain at least one markdown file"))
        for index, rel in enumerate(manifest.chapter_order):
            if not (root / rel).is_file():
                issues.append(
                    ValidationIssue(
                        "blocking",
                        "chapter_file_not_found",
                        f"manifest.json/chapter_order[{index}]",
                        f"chapter/reference file not found: {rel}",
                    )
                )

    def _validate_manifest_policy(self, manifest: Phase111Manifest, issues: list[ValidationIssue]) -> None:
        if manifest.toc.render_mode != "word_toc_field":
            issues.append(
                ValidationIssue(
                    "warning",
                    "toc_render_mode_nonstandard",
                    "manifest.json/toc/render_mode",
                    f"Phase111 MVP expects word_toc_field, got {manifest.toc.render_mode}",
                )
            )
        if manifest.table_policy.default_border_model != "three_line_table":
            issues.append(
                ValidationIssue(
                    "warning",
                    "table_border_model_nonstandard",
                    "manifest.json/table_policy/default_border_model",
                    "Phase111 MVP defaults all tables to three_line_table",
                )
            )
        if manifest.reference_policy.content_edit != "forbidden":
            issues.append(
                ValidationIssue(
                    "blocking",
                    "reference_content_edit_not_forbidden",
                    "manifest.json/reference_policy/content_edit",
                    "reference content editing must be forbidden",
                )
            )
        if manifest.equation_policy.content_edit != "forbidden":
            issues.append(
                ValidationIssue(
                    "blocking",
                    "equation_content_edit_not_forbidden",
                    "manifest.json/equation_policy/content_edit",
                    "equation content editing must be forbidden",
                )
            )

    def _validate_indexes(self, root: Path, issues: list[ValidationIssue]) -> dict[str, dict[str, Any]]:
        specs = {
            "table_index.json": ("phase111_table_index.v1", "tables"),
            "figure_index.json": ("phase111_figure_index.v1", "figures"),
            "reference_index.json": ("phase111_reference_index.v1", "references"),
            "equation_index.json": ("phase111_equation_index.v1", "equations"),
        }
        payloads: dict[str, dict[str, Any]] = {}
        for filename, (schema_version, key) in specs.items():
            path = root / filename
            if not path.exists():
                issues.append(ValidationIssue("warning", "index_missing", filename, f"optional index file missing: {filename}"))
                payloads[filename] = {}
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                payloads[filename] = payload
            except Exception as exc:  # noqa: BLE001
                issues.append(ValidationIssue("blocking", "index_invalid_json", filename, f"cannot parse {filename}: {exc}"))
                payloads[filename] = {}
                continue
            if payload.get("schema_version") != schema_version:
                issues.append(
                    ValidationIssue(
                        "blocking",
                        "index_schema_version",
                        f"{filename}/schema_version",
                        f"expected {schema_version}, got {payload.get('schema_version')}",
                    )
                )
            if key not in payload or not isinstance(payload.get(key), list):
                issues.append(ValidationIssue("blocking", "index_items_missing", f"{filename}/{key}", f"{filename} must contain list field {key}"))
        return payloads

    def _validate_markdown_references(
        self,
        root: Path,
        manifest: Phase111Manifest,
        index_payloads: dict[str, dict[str, Any]],
        issues: list[ValidationIssue],
    ) -> None:
        markdown_files = [
            manifest.abstract_cn_file,
            manifest.abstract_en_file,
            *manifest.chapter_order,
        ]
        table_ids = {
            str(item.get("id"))
            for item in index_payloads.get("table_index.json", {}).get("tables", [])
            if isinstance(item, dict) and item.get("id")
        }
        equation_ids = {
            str(item.get("id"))
            for item in index_payloads.get("equation_index.json", {}).get("equations", [])
            if isinstance(item, dict) and item.get("id")
        }
        figure_items = [
            item
            for item in index_payloads.get("figure_index.json", {}).get("figures", [])
            if isinstance(item, dict)
        ]
        figure_ids = {str(item.get("id") or "") for item in figure_items if item.get("id")}
        figure_paths = {str(item.get("path") or "").replace("\\", "/") for item in figure_items if item.get("path")}
        for index, item in enumerate(figure_items):
            figure_path = str(item.get("path") or "").replace("\\", "/").strip()
            if not figure_path:
                issues.append(ValidationIssue("blocking", "figure_path_missing", f"figure_index.json/figures[{index}]/path", "figure entry must contain image path"))
            elif not (root / figure_path).resolve().is_file():
                issues.append(ValidationIssue("blocking", "figure_index_asset_not_found", f"figure_index.json/figures[{index}]/path", f"figure image asset not found: {figure_path}"))
            if not str(item.get("caption") or "").strip():
                issues.append(ValidationIssue("warning", "figure_caption_missing", f"figure_index.json/figures[{index}]/caption", "figure entry has no caption"))
        for rel in dict.fromkeys(markdown_files):
            path = root / rel
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            for match in IMAGE_RE.finditer(text):
                raw = match.group("path").strip()
                if raw.startswith(("http://", "https://", "data:")):
                    continue
                if not (path.parent / raw).resolve().is_file():
                    issues.append(
                        ValidationIssue(
                            "blocking",
                            "image_asset_not_found",
                            f"{rel}:{match.start()}",
                            f"image asset not found: {raw}",
                        )
                    )
                alt_match = re.match(r"!\[(?P<alt>[^\]]*)\]", match.group(0))
                alt = alt_match.group("alt").strip() if alt_match else ""
                normalized_raw = raw.replace("\\", "/")
                if alt and alt in figure_ids:
                    continue
                if normalized_raw in figure_paths:
                    continue
                issues.append(
                    ValidationIssue(
                        "warning",
                        "image_markdown_unindexed",
                        f"{rel}:{match.start()}",
                        f"Markdown image is not represented in figure_index.json: {raw}",
                    )
                )
            for match in TABLE_PLACEHOLDER_RE.finditer(text):
                table_id = match.group("id")
                if table_id not in table_ids:
                    issues.append(
                        ValidationIssue(
                            "blocking",
                            "table_placeholder_unindexed",
                            f"{rel}:{match.start()}",
                            f"TABLE placeholder has no table_index entry: {table_id}",
                        )
                    )
            for match in EQUATION_PLACEHOLDER_RE.finditer(text):
                equation_id = match.group("id")
                if equation_id not in equation_ids:
                    issues.append(
                        ValidationIssue(
                            "blocking",
                            "equation_placeholder_unindexed",
                            f"{rel}:{match.start()}",
                            f"EQUATION placeholder has no equation_index entry: {equation_id}",
                        )
                    )

    def _validate_markdown_landmark_boundaries(
        self,
        root: Path,
        manifest: Phase111Manifest,
        issues: list[ValidationIssue],
    ) -> None:
        """Block raw source TOC/front-matter bleed into renderable Markdown."""

        checks = [
            (
                manifest.abstract_cn_file,
                [
                    (r"(?im)^\s*#?\s*Abstract\s*$", "cn_abstract_contains_en_abstract"),
                    (r"(?m)^\s*目\s*录\s*$", "cn_abstract_contains_toc"),
                    (r"(?m)^\s*(第\s*1\s*章|1[\.、\s]+绪)", "cn_abstract_contains_chapter"),
                ],
            ),
            (
                manifest.abstract_en_file,
                [
                    (r"(?m)^\s*目\s*录\s*$", "en_abstract_contains_toc"),
                    (r"(?m)^\s*(第\s*1\s*章|1[\.、\s]+绪)", "en_abstract_contains_chapter"),
                    (r"(?m)^\s*参考文献\s*$", "en_abstract_contains_references"),
                ],
            ),
        ]
        for rel, patterns in checks:
            path = root / rel
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            for pattern, code in patterns:
                if re.search(pattern, text):
                    issues.append(
                        ValidationIssue(
                            "blocking",
                            code,
                            rel,
                            f"{rel} contains downstream landmark text that must be split out before rendering",
                        )
                    )

        forbidden_chapter_patterns = [
            (r"(?m)^\s*摘\s*要\s*$", "chapter_contains_cn_abstract"),
            (r"(?im)^\s*Abstract\s*$", "chapter_contains_en_abstract"),
            (r"(?m)^\s*目\s*录\s*$", "chapter_contains_toc"),
        ]
        for rel in manifest.chapter_order:
            if rel == manifest.reference_file:
                continue
            path = root / rel
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            for pattern, code in forbidden_chapter_patterns:
                if re.search(pattern, text):
                    issues.append(
                        ValidationIssue(
                            "blocking",
                            code,
                            rel,
                            f"{rel} contains front-matter landmark text that must not be rendered as a chapter",
                        )
                    )

    def _validate_structure_index(self, root: Path, manifest: Phase111Manifest, issues: list[ValidationIssue]) -> None:
        path = root / "structure_index.json"
        if not path.is_file():
            issues.append(ValidationIssue("blocking", "structure_index_missing", "structure_index.json", "structure_index.json is required"))
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            issues.append(ValidationIssue("blocking", "structure_index_invalid_json", "structure_index.json", f"cannot parse structure_index.json: {exc}"))
            return
        if payload.get("schema_version") != PHASE111_STRUCTURE_INDEX_SCHEMA_VERSION:
            issues.append(
                ValidationIssue(
                    "blocking",
                    "structure_index_schema_version",
                    "structure_index.json/schema_version",
                    f"expected {PHASE111_STRUCTURE_INDEX_SCHEMA_VERSION}, got {payload.get('schema_version')}",
                )
            )
        sections = payload.get("sections")
        heading_tree = payload.get("heading_tree")
        if not isinstance(sections, list) or not sections:
            issues.append(ValidationIssue("blocking", "structure_index_sections_missing", "structure_index.json/sections", "structure_index must contain non-empty sections[]"))
        if not isinstance(heading_tree, list) or not heading_tree:
            issues.append(ValidationIssue("blocking", "structure_index_heading_tree_missing", "structure_index.json/heading_tree", "structure_index must contain non-empty heading_tree[]"))
        paths = {str(item.get("path") or "") for item in sections if isinstance(item, dict)} if isinstance(sections, list) else set()
        required_paths = {manifest.abstract_cn_file, manifest.abstract_en_file, *manifest.chapter_order}
        missing = sorted(path for path in required_paths if path and path not in paths)
        if missing:
            issues.append(
                ValidationIssue(
                    "blocking",
                    "structure_index_manifest_paths_missing",
                    "structure_index.json/sections",
                    f"structure_index missing manifest paths: {', '.join(missing[:5])}",
                )
            )
        for index, item in enumerate(heading_tree if isinstance(heading_tree, list) else []):
            if not isinstance(item, dict):
                issues.append(ValidationIssue("blocking", "structure_index_heading_invalid", f"structure_index.json/heading_tree[{index}]", "heading_tree entries must be objects"))
                continue
            if not item.get("path") or not item.get("text"):
                issues.append(ValidationIssue("blocking", "structure_index_heading_missing_fields", f"structure_index.json/heading_tree[{index}]", "heading entries need path and text"))
            if self._safe_int(item.get("semantic_level")) is None:
                issues.append(ValidationIssue("blocking", "structure_index_heading_semantic_level_missing", f"structure_index.json/heading_tree[{index}].semantic_level", "heading entries need semantic_level"))

    def _validate_content_lock_report(self, root: Path, issues: list[ValidationIssue]) -> None:
        path = root / "content_lock_report.json"
        if not path.is_file():
            issues.append(ValidationIssue("blocking", "content_lock_report_missing", "content_lock_report.json", "content_lock_report.json is required"))
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            issues.append(ValidationIssue("blocking", "content_lock_report_invalid_json", "content_lock_report.json", f"cannot parse content_lock_report.json: {exc}"))
            return
        if payload.get("schema_version") != PHASE111_CONTENT_LOCK_REPORT_SCHEMA_VERSION:
            issues.append(
                ValidationIssue(
                    "blocking",
                    "content_lock_report_schema_version",
                    "content_lock_report.json/schema_version",
                    f"expected {PHASE111_CONTENT_LOCK_REPORT_SCHEMA_VERSION}, got {payload.get('schema_version')}",
                )
            )
        if payload.get("status") != "PASS":
            issues.append(
                ValidationIssue(
                    "blocking",
                    "content_lock_not_pass",
                    "content_lock_report.json/status",
                    f"content lock must PASS before rendering, got {payload.get('status')}",
                )
            )
        summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
        if int(summary.get("blocking_count") or 0) > 0:
            issues.append(
                ValidationIssue(
                    "blocking",
                    "content_lock_blocking_issues",
                    "content_lock_report.json/summary/blocking_count",
                    f"content lock reported {summary.get('blocking_count')} blocking issues",
                )
            )

    def _safe_int(self, value: Any) -> int | None:
        try:
            if value is None or value == "":
                return None
            return int(value)
        except Exception:
            return None
