"""Stable JSON contracts for Phase111.

The implementation plan deliberately uses a workflow_bundle-compatible
Markdown directory plus a small set of explicit sidecar JSON files.  These
dataclasses provide a deterministic, dependency-light contract layer for that
middle representation.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar

PHASE111_MANIFEST_SCHEMA_VERSION = "phase111_markdown_package.v1"
PHASE111_TEMPLATE_PROFILE_SCHEMA_VERSION = "phase111_template_profile.v1"
PHASE111_FRONT_SLOT_PROFILE_SCHEMA_VERSION = "phase111_front_slot_profile.v1"
PHASE111_TABLE_INDEX_SCHEMA_VERSION = "phase111_table_index.v1"
PHASE111_FIGURE_INDEX_SCHEMA_VERSION = "phase111_figure_index.v1"
PHASE111_REFERENCE_INDEX_SCHEMA_VERSION = "phase111_reference_index.v1"
PHASE111_EQUATION_INDEX_SCHEMA_VERSION = "phase111_equation_index.v1"
PHASE111_STRUCTURE_INDEX_SCHEMA_VERSION = "phase111_structure_index.v1"
PHASE111_CONTENT_LOCK_REPORT_SCHEMA_VERSION = "phase111_content_lock_report.v1"
PHASE111_FRONT_SECTION_EVIDENCE_SCHEMA_VERSION = "phase111_front_section_evidence.v1"
PHASE111_REPAIR_PLAN_SCHEMA_VERSION = "phase111_repair_plan.v1"
PHASE111_PACKAGE_VALIDATION_SCHEMA_VERSION = "phase111_package_validation.v1"
PHASE111_DOCX_RAW_TEXT_SCHEMA_VERSION = "phase111_docx_raw_text.v1"
PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION = "phase111_pdf_page_text.v1"
PHASE111_EXTRACTION_RESULT_SCHEMA_VERSION = "phase111_extraction_result.v1"
PHASE111_TEMPLATE_ANALYSIS_SCHEMA_VERSION = "phase111_template_analysis.v1"
PHASE111_BODY_SECTION_DONOR_SCHEMA_VERSION = "phase111_body_section_donor.v1"
PHASE111_AI_PACKAGE_REQUEST_SCHEMA_VERSION = "phase111_ai_package_request.v1"
PHASE111_AI_PACKAGE_RESULT_SCHEMA_VERSION = "phase111_ai_package_result.v1"
PHASE111_RENDER_RESULT_SCHEMA_VERSION = "phase111_render_result.v1"
PHASE111_FIELD_REFRESH_RESULT_SCHEMA_VERSION = "phase111_field_refresh_result.v1"
PHASE111_STRUCTURAL_QA_SCHEMA_VERSION = "phase111_structural_qa.v1"
PHASE111_REPAIR_EXECUTION_SCHEMA_VERSION = "phase111_repair_execution.v1"
PHASE111_COVER_MAPPING_SCHEMA_VERSION = "phase111_cover_mapping.v1"


def _read_json(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8"))


def _write_json(path: str | Path, payload: dict[str, Any]) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def _clean_dict(value: dict[str, Any]) -> dict[str, Any]:
    """Return a dict without None values, recursively for simple JSON objects."""

    cleaned: dict[str, Any] = {}
    for key, item in value.items():
        if item is None:
            continue
        if isinstance(item, dict):
            cleaned[key] = _clean_dict(item)
        elif isinstance(item, list):
            cleaned[key] = [
                _clean_dict(x) if isinstance(x, dict) else x
                for x in item
            ]
        else:
            cleaned[key] = item
    return cleaned


@dataclass(frozen=True)
class ValidationIssue:
    severity: str
    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ValidationReport:
    schema_version: str = PHASE111_PACKAGE_VALIDATION_SCHEMA_VERSION
    status: str = "PASS"
    issues: list[ValidationIssue] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["issues"] = [issue.to_dict() for issue in self.issues]
        return data

    def write_json(self, path: str | Path) -> Path:
        return _write_json(path, self.to_dict())


@dataclass(frozen=True)
class Phase111ExtractionResult:
    """Structured artifact index emitted by the Phase111 extractor.

    The extractor is deliberately separate from the AI Markdown package.  It
    only produces neutral evidence files that later prompts/renderers may
    consume: raw DOCX text/order, extracted images/equations, optional PDF page
    text and page images, and a compact summary.
    """

    schema_version: str = PHASE111_EXTRACTION_RESULT_SCHEMA_VERSION
    status: str = "PASS"
    document_id: str = ""
    source_docx: str = ""
    output_dir: str = ""
    artifacts: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return _clean_dict(asdict(self))

    def write_json(self, path: str | Path) -> Path:
        return _write_json(path, self.to_dict())

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Phase111ExtractionResult":
        return cls(
            schema_version=str(raw.get("schema_version", PHASE111_EXTRACTION_RESULT_SCHEMA_VERSION)),
            status=str(raw.get("status", "PASS") or "PASS"),
            document_id=str(raw.get("document_id", "") or ""),
            source_docx=str(raw.get("source_docx", "") or ""),
            output_dir=str(raw.get("output_dir", "") or ""),
            artifacts=raw.get("artifacts") if isinstance(raw.get("artifacts"), dict) else {},
            summary=raw.get("summary") if isinstance(raw.get("summary"), dict) else {},
            warnings=[str(item) for item in raw.get("warnings", [])] if isinstance(raw.get("warnings"), list) else [],
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "Phase111ExtractionResult":
        return cls.from_dict(_read_json(path))


@dataclass(frozen=True)
class TocPolicy:
    render_mode: str = "word_toc_field"
    title: str = "目  录"
    levels: str = "1-3"
    end_break: str = "section_break_next_page"

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "TocPolicy":
        raw = raw or {}
        return cls(
            render_mode=str(raw.get("render_mode", "word_toc_field") or "word_toc_field"),
            title=str(raw.get("title", "目  录") or "目  录"),
            levels=str(raw.get("levels", "1-3") or "1-3"),
            end_break=str(raw.get("end_break", "section_break_next_page") or "section_break_next_page"),
        )


@dataclass(frozen=True)
class PaginationPolicy:
    front_matter: str = "page_break"
    after_cn_abstract: str = "page_break"
    after_en_abstract: str = "page_break"
    between_chapters: str = "page_break"
    inside_chapter: str = "continuous"

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "PaginationPolicy":
        raw = raw or {}
        return cls(
            front_matter=str(raw.get("front_matter", "page_break") or "page_break"),
            after_cn_abstract=str(raw.get("after_cn_abstract", "page_break") or "page_break"),
            after_en_abstract=str(raw.get("after_en_abstract", "page_break") or "page_break"),
            between_chapters=str(raw.get("between_chapters", "page_break") or "page_break"),
            inside_chapter=str(raw.get("inside_chapter", "continuous") or "continuous"),
        )


@dataclass(frozen=True)
class FrontTemplatePolicy:
    source: str = "template_before_cn_abstract"
    preserve: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "FrontTemplatePolicy":
        raw = raw or {}
        return cls(
            source=str(raw.get("source", "template_before_cn_abstract") or "template_before_cn_abstract"),
            preserve=bool(raw.get("preserve", True)),
        )


@dataclass(frozen=True)
class CoverSectionPolicy:
    source: str = "reference_cover_ai_mapped"
    header_footer: str = "none"
    page_number: str = "none"
    preserve: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "CoverSectionPolicy":
        raw = raw or {}
        return cls(
            source=str(raw.get("source", "reference_cover_ai_mapped") or "reference_cover_ai_mapped"),
            header_footer=str(raw.get("header_footer", "none") or "none"),
            page_number=str(raw.get("page_number", "none") or "none"),
            preserve=bool(raw.get("preserve", True)),
        )


@dataclass(frozen=True)
class FrontMatterSectionPolicy:
    source: str
    header_footer: str = "template_best_effort"
    page_number: str = "template_or_roman"
    start_break: str = "page_break"

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None, *, default_source: str) -> "FrontMatterSectionPolicy":
        raw = raw or {}
        return cls(
            source=str(raw.get("source", default_source) or default_source),
            header_footer=str(raw.get("header_footer", "template_best_effort") or "template_best_effort"),
            page_number=str(raw.get("page_number", "template_or_roman") or "template_or_roman"),
            start_break=str(raw.get("start_break", "page_break") or "page_break"),
        )


@dataclass(frozen=True)
class TocSectionPolicy:
    source: str = "template_toc_section"
    render_mode: str = "word_toc_field_with_static_fallback"
    header_footer: str = "template_best_effort"
    page_number: str = "template_or_roman"
    start_break: str = "page_break"

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "TocSectionPolicy":
        raw = raw or {}
        return cls(
            source=str(raw.get("source", "template_toc_section") or "template_toc_section"),
            render_mode=str(raw.get("render_mode", "word_toc_field_with_static_fallback") or "word_toc_field_with_static_fallback"),
            header_footer=str(raw.get("header_footer", "template_best_effort") or "template_best_effort"),
            page_number=str(raw.get("page_number", "template_or_roman") or "template_or_roman"),
            start_break=str(raw.get("start_break", "page_break") or "page_break"),
        )


@dataclass(frozen=True)
class BodySectionPolicy:
    source: str = "template_first_chapter_section"
    start_at: str = "chapter_1"
    start_break: str = "section_break_next_page"
    header_footer_donor: str = "template_first_chapter_section"
    page_number: str = "template_body"

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "BodySectionPolicy":
        raw = raw or {}
        return cls(
            source=str(raw.get("source", "template_first_chapter_section") or "template_first_chapter_section"),
            start_at=str(raw.get("start_at", "chapter_1") or "chapter_1"),
            start_break=str(raw.get("start_break", "section_break_next_page") or "section_break_next_page"),
            header_footer_donor=str(raw.get("header_footer_donor", "template_first_chapter_section") or "template_first_chapter_section"),
            page_number=str(raw.get("page_number", "template_body") or "template_body"),
        )


@dataclass(frozen=True)
class SectionPolicy:
    front_template: FrontTemplatePolicy = field(default_factory=FrontTemplatePolicy)
    front_slots: dict[str, Any] = field(
        default_factory=lambda: {
            "mode": "template_profile_order",
            "render_expected_roles": True,
            "boundary_policy": "page_or_section_break_between_slots",
        }
    )
    cover: CoverSectionPolicy = field(default_factory=CoverSectionPolicy)
    abstract_cn: FrontMatterSectionPolicy = field(default_factory=lambda: FrontMatterSectionPolicy(source="template_cn_abstract_section"))
    abstract_en: FrontMatterSectionPolicy = field(default_factory=lambda: FrontMatterSectionPolicy(source="template_en_abstract_section"))
    toc: TocSectionPolicy = field(default_factory=TocSectionPolicy)
    body: BodySectionPolicy = field(default_factory=BodySectionPolicy)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "SectionPolicy":
        raw = raw or {}
        # Backward compatibility: earlier Phase111 manifests only carried
        # `front_template` and `body`.  Keep those fields readable while adding
        # explicit cover/abstract/toc/body policy slots for the AI-first plan.
        front_template = FrontTemplatePolicy.from_dict(raw.get("front_template"))
        front_slots = raw.get("front_slots") if isinstance(raw.get("front_slots"), dict) else cls().front_slots
        cover_raw = raw.get("cover") if isinstance(raw.get("cover"), dict) else {}
        if "source" not in cover_raw and isinstance(raw.get("front_template"), dict):
            cover_raw = {**cover_raw, "source": raw["front_template"].get("source", front_template.source), "preserve": raw["front_template"].get("preserve", front_template.preserve)}
        return cls(
            front_template=front_template,
            front_slots=front_slots,
            cover=CoverSectionPolicy.from_dict(cover_raw),
            abstract_cn=FrontMatterSectionPolicy.from_dict(raw.get("abstract_cn"), default_source="template_cn_abstract_section"),
            abstract_en=FrontMatterSectionPolicy.from_dict(raw.get("abstract_en"), default_source="template_en_abstract_section"),
            toc=TocSectionPolicy.from_dict(raw.get("toc")),
            body=BodySectionPolicy.from_dict(raw.get("body")),
        )


@dataclass(frozen=True)
class TablePolicy:
    default_border_model: str = "three_line_table"
    style_source: str = "template_table_style_profile"
    ai_outputs_table_index: bool = True
    fallback: dict[str, Any] = field(
        default_factory=lambda: {
            "caption_position": "above",
            "caption_align": "center",
            "cell_align": "center",
            "cell_vertical_align": "center",
        }
    )

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "TablePolicy":
        raw = raw or {}
        fallback = raw.get("fallback")
        return cls(
            default_border_model=str(raw.get("default_border_model", "three_line_table") or "three_line_table"),
            style_source=str(raw.get("style_source", "template_table_style_profile") or "template_table_style_profile"),
            ai_outputs_table_index=bool(raw.get("ai_outputs_table_index", True)),
            fallback=fallback if isinstance(fallback, dict) else cls().fallback,
        )


@dataclass(frozen=True)
class FigurePolicy:
    style_source: str = "template_figure_style_profile"
    image_source: str = "extracted_assets"
    keep_with_caption: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "FigurePolicy":
        raw = raw or {}
        return cls(
            style_source=str(raw.get("style_source", "template_figure_style_profile") or "template_figure_style_profile"),
            image_source=str(raw.get("image_source", "extracted_assets") or "extracted_assets"),
            keep_with_caption=bool(raw.get("keep_with_caption", True)),
        )


@dataclass(frozen=True)
class ReferencePolicy:
    content_edit: str = "forbidden"
    title: str = "参考文献"
    start_break: str = "page_break"
    style_source: str = "template_reference_style_profile"
    fallback_font_cn: str = "SimSun"
    fallback_font_en: str = "Times New Roman"
    fallback_size_pt: float = 10.5
    enable_reference_bookmarks: bool = True
    enable_inline_ref_fields: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "ReferencePolicy":
        raw = raw or {}
        return cls(
            content_edit=str(raw.get("content_edit", "forbidden") or "forbidden"),
            title=str(raw.get("title", "参考文献") or "参考文献"),
            start_break=str(raw.get("start_break", "page_break") or "page_break"),
            style_source=str(raw.get("style_source", "template_reference_style_profile") or "template_reference_style_profile"),
            fallback_font_cn=str(raw.get("fallback_font_cn", "SimSun") or "SimSun"),
            fallback_font_en=str(raw.get("fallback_font_en", "Times New Roman") or "Times New Roman"),
            fallback_size_pt=float(raw.get("fallback_size_pt", 10.5) or 10.5),
            enable_reference_bookmarks=bool(raw.get("enable_reference_bookmarks", True)),
            enable_inline_ref_fields=bool(raw.get("enable_inline_ref_fields", True)),
        )


@dataclass(frozen=True)
class EquationPolicy:
    mode: str = "weak_preserve"
    block_equation_render: str = "image_or_placeholder"
    inline_equation_render: str = "plain_text"
    style_source: str = "template_equation_style_profile"
    content_edit: str = "forbidden"

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "EquationPolicy":
        raw = raw or {}
        return cls(
            mode=str(raw.get("mode", "weak_preserve") or "weak_preserve"),
            block_equation_render=str(raw.get("block_equation_render", "image_or_placeholder") or "image_or_placeholder"),
            inline_equation_render=str(raw.get("inline_equation_render", "plain_text") or "plain_text"),
            style_source=str(raw.get("style_source", "template_equation_style_profile") or "template_equation_style_profile"),
            content_edit=str(raw.get("content_edit", "forbidden") or "forbidden"),
        )


@dataclass(frozen=True)
class Phase111Manifest:
    schema_version: str = PHASE111_MANIFEST_SCHEMA_VERSION
    package_type: str = "normalized_source"
    input_dir: str = "."
    abstract_cn_file: str = "00-摘要.md"
    abstract_en_file: str = "00-Abstract.md"
    reference_file: str = "REFERENCES.md"
    chapter_order: list[str] = field(default_factory=lambda: ["01-绪论.md", "REFERENCES.md"])
    toc: TocPolicy = field(default_factory=TocPolicy)
    pagination_policy: PaginationPolicy = field(default_factory=PaginationPolicy)
    section_policy: SectionPolicy = field(default_factory=SectionPolicy)
    table_policy: TablePolicy = field(default_factory=TablePolicy)
    figure_policy: FigurePolicy = field(default_factory=FigurePolicy)
    reference_policy: ReferencePolicy = field(default_factory=ReferencePolicy)
    equation_policy: EquationPolicy = field(default_factory=EquationPolicy)

    def to_dict(self) -> dict[str, Any]:
        return _clean_dict(asdict(self))

    def write_json(self, path: str | Path) -> Path:
        return _write_json(path, self.to_dict())

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Phase111Manifest":
        return cls(
            schema_version=str(raw.get("schema_version", PHASE111_MANIFEST_SCHEMA_VERSION)),
            package_type=str(raw.get("package_type", "normalized_source") or "normalized_source"),
            input_dir=str(raw.get("input_dir", ".") or "."),
            abstract_cn_file=str(raw.get("abstract_cn_file", "00-摘要.md") or "00-摘要.md"),
            abstract_en_file=str(raw.get("abstract_en_file", "00-Abstract.md") or "00-Abstract.md"),
            reference_file=str(raw.get("reference_file", "REFERENCES.md") or "REFERENCES.md"),
            chapter_order=[str(item) for item in (raw.get("chapter_order") or [])],
            toc=TocPolicy.from_dict(raw.get("toc")),
            pagination_policy=PaginationPolicy.from_dict(raw.get("pagination_policy")),
            section_policy=SectionPolicy.from_dict(raw.get("section_policy")),
            table_policy=TablePolicy.from_dict(raw.get("table_policy")),
            figure_policy=FigurePolicy.from_dict(raw.get("figure_policy")),
            reference_policy=ReferencePolicy.from_dict(raw.get("reference_policy")),
            equation_policy=EquationPolicy.from_dict(raw.get("equation_policy")),
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "Phase111Manifest":
        return cls.from_dict(_read_json(path))


@dataclass(frozen=True)
class Phase111TemplateProfile:
    schema_version: str = PHASE111_TEMPLATE_PROFILE_SCHEMA_VERSION
    source_template_docx: str = ""
    front_template: dict[str, Any] = field(
        default_factory=lambda: {"mode": "before_cn_abstract", "path": "front_matter_template.docx"}
    )
    front_slot_profile: dict[str, Any] = field(default_factory=dict)
    section_profiles: dict[str, Any] = field(default_factory=dict)
    heading_style_profile: dict[str, Any] = field(default_factory=dict)
    abstract_style_profile: dict[str, Any] = field(default_factory=dict)
    keyword_style_profile: dict[str, Any] = field(default_factory=dict)
    body_style_profile: dict[str, Any] = field(default_factory=dict)
    toc_style_profile: dict[str, Any] = field(default_factory=dict)
    table_style_profile: dict[str, Any] = field(default_factory=dict)
    figure_style_profile: dict[str, Any] = field(default_factory=dict)
    reference_style_profile: dict[str, Any] = field(default_factory=dict)
    equation_style_profile: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return _clean_dict(asdict(self))

    def write_json(self, path: str | Path) -> Path:
        return _write_json(path, self.to_dict())

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Phase111TemplateProfile":
        return cls(
            schema_version=str(raw.get("schema_version", PHASE111_TEMPLATE_PROFILE_SCHEMA_VERSION)),
            source_template_docx=str(raw.get("source_template_docx", "") or ""),
            front_template=raw.get("front_template") if isinstance(raw.get("front_template"), dict) else cls().front_template,
            front_slot_profile=raw.get("front_slot_profile") if isinstance(raw.get("front_slot_profile"), dict) else {},
            section_profiles=raw.get("section_profiles") if isinstance(raw.get("section_profiles"), dict) else {},
            heading_style_profile=raw.get("heading_style_profile") if isinstance(raw.get("heading_style_profile"), dict) else {},
            abstract_style_profile=raw.get("abstract_style_profile") if isinstance(raw.get("abstract_style_profile"), dict) else {},
            keyword_style_profile=raw.get("keyword_style_profile") if isinstance(raw.get("keyword_style_profile"), dict) else {},
            body_style_profile=raw.get("body_style_profile") if isinstance(raw.get("body_style_profile"), dict) else {},
            toc_style_profile=raw.get("toc_style_profile") if isinstance(raw.get("toc_style_profile"), dict) else {},
            table_style_profile=raw.get("table_style_profile") if isinstance(raw.get("table_style_profile"), dict) else {},
            figure_style_profile=raw.get("figure_style_profile") if isinstance(raw.get("figure_style_profile"), dict) else {},
            reference_style_profile=raw.get("reference_style_profile") if isinstance(raw.get("reference_style_profile"), dict) else {},
            equation_style_profile=raw.get("equation_style_profile") if isinstance(raw.get("equation_style_profile"), dict) else {},
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "Phase111TemplateProfile":
        return cls.from_dict(_read_json(path))


@dataclass(frozen=True)
class Phase111IndexFile:
    schema_version: str
    key: str
    items: list[dict[str, Any]] = field(default_factory=list)

    EXPECTED_SCHEMA: ClassVar[str] = ""

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": self.schema_version, self.key: self.items}

    def write_json(self, path: str | Path) -> Path:
        return _write_json(path, self.to_dict())

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Phase111IndexFile":
        key = getattr(cls, "KEY", "items")
        expected = getattr(cls, "EXPECTED_SCHEMA", "")
        return cls(
            schema_version=str(raw.get("schema_version", expected)),
            key=key,
            items=raw.get(key) if isinstance(raw.get(key), list) else [],
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "Phase111IndexFile":
        return cls.from_dict(_read_json(path))


class TableIndex(Phase111IndexFile):
    KEY: ClassVar[str] = "tables"
    EXPECTED_SCHEMA: ClassVar[str] = PHASE111_TABLE_INDEX_SCHEMA_VERSION

    def __init__(self, tables: list[dict[str, Any]] | None = None, schema_version: str = PHASE111_TABLE_INDEX_SCHEMA_VERSION):
        super().__init__(schema_version=schema_version, key=self.KEY, items=tables or [])


class FigureIndex(Phase111IndexFile):
    KEY: ClassVar[str] = "figures"
    EXPECTED_SCHEMA: ClassVar[str] = PHASE111_FIGURE_INDEX_SCHEMA_VERSION

    def __init__(self, figures: list[dict[str, Any]] | None = None, schema_version: str = PHASE111_FIGURE_INDEX_SCHEMA_VERSION):
        super().__init__(schema_version=schema_version, key=self.KEY, items=figures or [])


class ReferenceIndex(Phase111IndexFile):
    KEY: ClassVar[str] = "references"
    EXPECTED_SCHEMA: ClassVar[str] = PHASE111_REFERENCE_INDEX_SCHEMA_VERSION

    def __init__(
        self,
        references: list[dict[str, Any]] | None = None,
        inline_citations: list[dict[str, Any]] | None = None,
        schema_version: str = PHASE111_REFERENCE_INDEX_SCHEMA_VERSION,
    ):
        super().__init__(schema_version=schema_version, key=self.KEY, items=references or [])
        object.__setattr__(self, "inline_citations", inline_citations or [])

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "references": self.items,
            "inline_citations": list(getattr(self, "inline_citations", [])),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ReferenceIndex":
        return cls(
            references=raw.get("references") if isinstance(raw.get("references"), list) else [],
            inline_citations=raw.get("inline_citations") if isinstance(raw.get("inline_citations"), list) else [],
            schema_version=str(raw.get("schema_version", PHASE111_REFERENCE_INDEX_SCHEMA_VERSION)),
        )


class EquationIndex(Phase111IndexFile):
    KEY: ClassVar[str] = "equations"
    EXPECTED_SCHEMA: ClassVar[str] = PHASE111_EQUATION_INDEX_SCHEMA_VERSION

    def __init__(self, equations: list[dict[str, Any]] | None = None, schema_version: str = PHASE111_EQUATION_INDEX_SCHEMA_VERSION):
        super().__init__(schema_version=schema_version, key=self.KEY, items=equations or [])


@dataclass(frozen=True)
class RepairAction:
    issue: str
    target: str
    action: str
    value: Any = None
    severity: str = "warning"
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return _clean_dict(asdict(self))

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "RepairAction":
        return cls(
            issue=str(raw.get("issue", "") or ""),
            target=str(raw.get("target", "") or ""),
            action=str(raw.get("action", "") or ""),
            value=raw.get("value"),
            severity=str(raw.get("severity", "warning") or "warning"),
            reason=str(raw.get("reason", "") or ""),
        )


@dataclass(frozen=True)
class Phase111RepairPlan:
    schema_version: str = PHASE111_REPAIR_PLAN_SCHEMA_VERSION
    round: int = 1
    repairs: list[RepairAction] = field(default_factory=list)
    manual_review_items: list[dict[str, Any]] = field(default_factory=list)

    ALLOWED_TARGET_PREFIXES: ClassVar[tuple[str, ...]] = (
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

    FORBIDDEN_TARGET_PREFIXES: ClassVar[tuple[str, ...]] = (
        "content",
        "body_text",
        "title_text",
        "abstract_text",
        "reference_content",
        "image_content",
        "equation_content",
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "round": self.round,
            "repairs": [repair.to_dict() for repair in self.repairs],
            "manual_review_items": self.manual_review_items,
        }

    def write_json(self, path: str | Path) -> Path:
        return _write_json(path, self.to_dict())

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Phase111RepairPlan":
        return cls(
            schema_version=str(raw.get("schema_version", PHASE111_REPAIR_PLAN_SCHEMA_VERSION)),
            round=int(raw.get("round", 1) or 1),
            repairs=[RepairAction.from_dict(item) for item in raw.get("repairs", []) if isinstance(item, dict)],
            manual_review_items=raw.get("manual_review_items") if isinstance(raw.get("manual_review_items"), list) else [],
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "Phase111RepairPlan":
        return cls.from_dict(_read_json(path))

    def validation_issues(self) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        if self.schema_version != PHASE111_REPAIR_PLAN_SCHEMA_VERSION:
            issues.append(
                ValidationIssue(
                    severity="blocking",
                    code="repair_plan_schema_version",
                    path="schema_version",
                    message=f"expected {PHASE111_REPAIR_PLAN_SCHEMA_VERSION}, got {self.schema_version}",
                )
            )
        for index, repair in enumerate(self.repairs):
            target = repair.target.strip()
            path = f"repairs[{index}].target"
            if not target:
                issues.append(ValidationIssue("blocking", "repair_target_missing", path, "repair target is required"))
                continue
            if target.startswith(self.FORBIDDEN_TARGET_PREFIXES):
                issues.append(
                    ValidationIssue(
                        severity="blocking",
                        code="repair_target_forbidden",
                        path=path,
                        message=f"target is forbidden for content safety: {target}",
                    )
                )
            if not target.startswith(self.ALLOWED_TARGET_PREFIXES):
                issues.append(
                    ValidationIssue(
                        severity="blocking",
                        code="repair_target_not_allowed",
                        path=path,
                        message=f"target is outside Phase111 repair whitelist: {target}",
                    )
                )
            if repair.action not in {"set", "enable", "disable", "append", "remove", "refresh"}:
                issues.append(
                    ValidationIssue(
                        severity="blocking",
                        code="repair_action_not_allowed",
                        path=f"repairs[{index}].action",
                        message=f"unsupported repair action: {repair.action}",
                    )
                )
        return issues


@dataclass(frozen=True)
class Phase111CoverMapping:
    schema_version: str = PHASE111_COVER_MAPPING_SCHEMA_VERSION
    strategy: str = "use_reference_cover"
    confidence: float = 0.0
    decision: dict[str, Any] = field(default_factory=dict)
    source_fields: dict[str, Any] = field(default_factory=dict)
    reference_slots: list[dict[str, Any]] = field(default_factory=list)
    safety_checks: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return _clean_dict(asdict(self))

    def write_json(self, path: str | Path) -> Path:
        return _write_json(path, self.to_dict())

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Phase111CoverMapping":
        return cls(
            schema_version=str(raw.get("schema_version", PHASE111_COVER_MAPPING_SCHEMA_VERSION)),
            strategy=str(raw.get("strategy", "use_reference_cover") or "use_reference_cover"),
            confidence=float(raw.get("confidence", 0.0) or 0.0),
            decision=raw.get("decision") if isinstance(raw.get("decision"), dict) else {},
            source_fields=raw.get("source_fields") if isinstance(raw.get("source_fields"), dict) else {},
            reference_slots=raw.get("reference_slots") if isinstance(raw.get("reference_slots"), list) else [],
            safety_checks=raw.get("safety_checks") if isinstance(raw.get("safety_checks"), dict) else {},
            notes=[str(item) for item in raw.get("notes", [])] if isinstance(raw.get("notes"), list) else [],
        )

    @classmethod
    def read_json(cls, path: str | Path) -> "Phase111CoverMapping":
        return cls.from_dict(_read_json(path))

    def validation_issues(self) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        if self.schema_version != PHASE111_COVER_MAPPING_SCHEMA_VERSION:
            issues.append(ValidationIssue("blocking", "cover_mapping_schema_version", "schema_version", f"expected {PHASE111_COVER_MAPPING_SCHEMA_VERSION}, got {self.schema_version}"))
        if self.strategy not in {"use_reference_cover", "use_source_cover", "skip_cover"}:
            issues.append(ValidationIssue("blocking", "cover_mapping_strategy", "strategy", f"unsupported cover strategy: {self.strategy}"))
        for index, slot in enumerate(self.reference_slots):
            if not isinstance(slot, dict):
                issues.append(ValidationIssue("blocking", "cover_slot_invalid", f"reference_slots[{index}]", "slot must be an object"))
                continue
            mode = str(slot.get("replace_mode") or "")
            if mode not in {"paragraph_text", "table_cell_text", "skip", "unsupported"}:
                issues.append(ValidationIssue("blocking", "cover_slot_replace_mode", f"reference_slots[{index}].replace_mode", f"unsupported replace_mode: {mode}"))
            field = str(slot.get("replacement_source_field") or "")
            if mode in {"paragraph_text", "table_cell_text"} and field not in self.source_fields:
                issues.append(ValidationIssue("blocking", "cover_slot_missing_source_field", f"reference_slots[{index}].replacement_source_field", f"source field not found: {field}"))
        return issues
