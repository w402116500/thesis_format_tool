"""Phase111 AI-first / Vision-grounded Markdown package contracts.

This package intentionally starts with schema and package-validation utilities.
The later extractor, AI package generator, renderer, and repair loop should
depend on these stable contracts instead of inventing ad-hoc JSON shapes.
"""

from .schemas import (
    PHASE111_EQUATION_INDEX_SCHEMA_VERSION,
    PHASE111_EXTRACTION_RESULT_SCHEMA_VERSION,
    PHASE111_FIELD_REFRESH_RESULT_SCHEMA_VERSION,
    PHASE111_DOCX_RAW_TEXT_SCHEMA_VERSION,
    PHASE111_FRONT_SLOT_PROFILE_SCHEMA_VERSION,
    PHASE111_BODY_SECTION_DONOR_SCHEMA_VERSION,
    PHASE111_AI_PACKAGE_REQUEST_SCHEMA_VERSION,
    PHASE111_AI_PACKAGE_RESULT_SCHEMA_VERSION,
    PHASE111_FIGURE_INDEX_SCHEMA_VERSION,
    PHASE111_STRUCTURE_INDEX_SCHEMA_VERSION,
    PHASE111_CONTENT_LOCK_REPORT_SCHEMA_VERSION,
    PHASE111_FRONT_SECTION_EVIDENCE_SCHEMA_VERSION,
    PHASE111_MANIFEST_SCHEMA_VERSION,
    PHASE111_PACKAGE_VALIDATION_SCHEMA_VERSION,
    PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION,
    PHASE111_REFERENCE_INDEX_SCHEMA_VERSION,
    PHASE111_REPAIR_PLAN_SCHEMA_VERSION,
    PHASE111_RENDER_RESULT_SCHEMA_VERSION,
    PHASE111_REPAIR_EXECUTION_SCHEMA_VERSION,
    PHASE111_STRUCTURAL_QA_SCHEMA_VERSION,
    PHASE111_COVER_MAPPING_SCHEMA_VERSION,
    PHASE111_TABLE_INDEX_SCHEMA_VERSION,
    PHASE111_TEMPLATE_ANALYSIS_SCHEMA_VERSION,
    PHASE111_TEMPLATE_PROFILE_SCHEMA_VERSION,
    Phase111Manifest,
    Phase111CoverMapping,
    Phase111ExtractionResult,
    Phase111RepairPlan,
    Phase111TemplateProfile,
    RepairAction,
    ValidationIssue,
    ValidationReport,
)
from .extractor import Phase111Extractor, Phase111ExtractorOptions
from .ai_package_generator import Phase111AiPackageGenerator, Phase111AiPackageGeneratorOptions
from .cover_mapper import PHASE111_COVER_MAPPING_RESULT_SCHEMA_VERSION, Phase111CoverMapper
from .cover_mapping_generator import (
    PHASE111_COVER_MAPPING_AI_RESULT_SCHEMA_VERSION,
    Phase111CoverMappingGenerator,
    Phase111CoverMappingGeneratorOptions,
)
from .field_refresher import Phase111FieldRefresher, Phase111FieldRefreshOptions
from .gemini_client import (
    PHASE111_GEMINI_RESPONSE_SCHEMA_VERSION,
    Phase111GeminiClient,
    Phase111GeminiClientOptions,
)
from .qa import Phase111RepairExecutor, Phase111StructuralQaChecker
from .renderer import Phase111Renderer, Phase111RendererOptions
from .section_donor import Phase111SectionDonorApplier, Phase111SectionDonorResult
from .source_front import Phase111SourceFrontMatterExtractor
from .template_analyzer import Phase111TemplateAnalyzer, Phase111TemplateAnalyzerOptions
from .visual_qa import (
    PHASE111_GEMINI_VISUAL_QA_SCHEMA_VERSION,
    PHASE111_VISUAL_QA_SCHEMA_VERSION,
    Phase111VisualQaChecker,
    Phase111VisualQaOptions,
)
from .package import (
    Phase111PackageValidator,
    Phase111TaskWorkspace,
    create_sample_markdown_package,
    create_task_workspace,
)

__all__ = [
    "PHASE111_EQUATION_INDEX_SCHEMA_VERSION",
    "PHASE111_EXTRACTION_RESULT_SCHEMA_VERSION",
    "PHASE111_FIELD_REFRESH_RESULT_SCHEMA_VERSION",
    "PHASE111_FRONT_SLOT_PROFILE_SCHEMA_VERSION",
    "PHASE111_GEMINI_RESPONSE_SCHEMA_VERSION",
    "PHASE111_DOCX_RAW_TEXT_SCHEMA_VERSION",
    "PHASE111_BODY_SECTION_DONOR_SCHEMA_VERSION",
    "PHASE111_AI_PACKAGE_REQUEST_SCHEMA_VERSION",
    "PHASE111_AI_PACKAGE_RESULT_SCHEMA_VERSION",
    "PHASE111_FIGURE_INDEX_SCHEMA_VERSION",
    "PHASE111_STRUCTURE_INDEX_SCHEMA_VERSION",
    "PHASE111_CONTENT_LOCK_REPORT_SCHEMA_VERSION",
    "PHASE111_FRONT_SECTION_EVIDENCE_SCHEMA_VERSION",
    "PHASE111_MANIFEST_SCHEMA_VERSION",
    "PHASE111_PACKAGE_VALIDATION_SCHEMA_VERSION",
    "PHASE111_PDF_PAGE_TEXT_SCHEMA_VERSION",
    "PHASE111_REFERENCE_INDEX_SCHEMA_VERSION",
    "PHASE111_REPAIR_PLAN_SCHEMA_VERSION",
    "PHASE111_RENDER_RESULT_SCHEMA_VERSION",
    "PHASE111_REPAIR_EXECUTION_SCHEMA_VERSION",
    "PHASE111_STRUCTURAL_QA_SCHEMA_VERSION",
    "PHASE111_COVER_MAPPING_SCHEMA_VERSION",
    "PHASE111_COVER_MAPPING_RESULT_SCHEMA_VERSION",
    "PHASE111_COVER_MAPPING_AI_RESULT_SCHEMA_VERSION",
    "PHASE111_TABLE_INDEX_SCHEMA_VERSION",
    "PHASE111_TEMPLATE_ANALYSIS_SCHEMA_VERSION",
    "PHASE111_TEMPLATE_PROFILE_SCHEMA_VERSION",
    "PHASE111_GEMINI_VISUAL_QA_SCHEMA_VERSION",
    "PHASE111_VISUAL_QA_SCHEMA_VERSION",
    "Phase111ExtractionResult",
    "Phase111FieldRefresher",
    "Phase111FieldRefreshOptions",
    "Phase111GeminiClient",
    "Phase111GeminiClientOptions",
    "Phase111Extractor",
    "Phase111ExtractorOptions",
    "Phase111AiPackageGenerator",
    "Phase111AiPackageGeneratorOptions",
    "Phase111Manifest",
    "Phase111CoverMapping",
    "Phase111CoverMapper",
    "Phase111CoverMappingGenerator",
    "Phase111CoverMappingGeneratorOptions",
    "Phase111PackageValidator",
    "Phase111Renderer",
    "Phase111RendererOptions",
    "Phase111RepairExecutor",
    "Phase111RepairPlan",
    "Phase111SectionDonorApplier",
    "Phase111SectionDonorResult",
    "RepairAction",
    "Phase111StructuralQaChecker",
    "Phase111SourceFrontMatterExtractor",
    "Phase111TaskWorkspace",
    "Phase111TemplateProfile",
    "Phase111TemplateAnalyzer",
    "Phase111TemplateAnalyzerOptions",
    "Phase111VisualQaChecker",
    "Phase111VisualQaOptions",
    "ValidationIssue",
    "ValidationReport",
    "create_sample_markdown_package",
    "create_task_workspace",
]
