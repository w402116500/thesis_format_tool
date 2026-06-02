"""Template-First Rebuild planning models and storage helpers."""

from .content_extractor import ThesisContentExtractor
from .migration_planner import MigrationPlanner
from .openxml_inventory import OPENXML_INVENTORY_SCHEMA_VERSION, OpenXmlInventory, OpenXmlInventoryScanner
from .caption_reference_corpus_audit import (
    CAPTION_REFERENCE_CORPUS_AUDIT_SCHEMA_VERSION,
    CaptionReferenceCorpusAudit,
    CaptionReferenceCorpusAuditor,
)
from .object_package_corpus_audit import (
    OBJECT_PACKAGE_CORPUS_AUDIT_SCHEMA_VERSION,
    ObjectPackageCorpusAudit,
    ObjectPackageCorpusAuditor,
)
from .semantic_candidate_extractor import (
    SEMANTIC_CANDIDATES_SCHEMA_VERSION,
    SOURCE_SEMANTIC_MODEL_SCHEMA_VERSION,
    SemanticCandidateExtractor,
    SemanticCandidates,
    SourceSemanticModel,
)
from .schemas import (
    CONTENT_BLOCKS_SCHEMA_VERSION,
    MIGRATION_PLAN_SCHEMA_VERSION,
    REBUILD_RESULT_SCHEMA_VERSION,
    PDF_VISUAL_REVIEW_SCHEMA_VERSION,
    TEMPLATE_SLOTS_SCHEMA_VERSION,
    ContentBlock,
    ContentBlockSet,
    MigrationAction,
    MigrationPlan,
    RebuildArtifact,
    RebuildResult,
    RebuildStepResult,
    PdfVisualReviewItem,
    PdfVisualReviewResult,
    TemplateSlot,
    TemplateSlotSet,
)
from .render_planner import RENDER_PLAN_SCHEMA_VERSION, RenderPlan, RenderPlanner
from .phase110_pdf_gate import PHASE110_PDF_GATE_SCHEMA_VERSION, Phase110PdfGate, Phase110PdfGateResult
from .phase110_pipeline import PHASE110_PIPELINE_MODE, Phase110PipelineResult, phase110_pipeline_status, run_phase110_pipeline
from .phase110_acceptance import (
    PHASE110_ACCEPTANCE_SCHEMA_VERSION,
    Phase110AcceptanceBuilder,
    Phase110AcceptanceReport,
)
from .slot_detector import TemplateSlotDetector
from .skeleton_builder import TEMPLATE_SKELETON_MAP_SCHEMA_VERSION, TemplateSkeletonBuilder, TemplateSkeletonMap
from .skeleton_filler import SkeletonFiller
from .template_parity import TEMPLATE_PARITY_REPORT_SCHEMA_VERSION, TemplateParityChecker, TemplateParityReport
from .template_profile_extractor import (
    PHASE110_TEMPLATE_PROFILE_SCHEMA_VERSION,
    PHASE110_TEMPLATE_SLOTS_SCHEMA_VERSION,
    STYLE_ATLAS_SCHEMA_VERSION,
    Phase110TemplateProfile,
    StyleAtlas,
    TemplateProfileExtractor,
)
from .rebuilder import TemplateFirstRebuilder
from .pdf_gate import RebuildPdfGate
from .visual_qa import ZA_GEMINI_PROVIDER_NAME, ZaGeminiConfig, ZaGeminiVisualQaClient, load_za_gemini_config
from .visual_review_bridge import merge_visual_review_into_report, visual_review_items_for_human_review

__all__ = [
    "CONTENT_BLOCKS_SCHEMA_VERSION",
    "MIGRATION_PLAN_SCHEMA_VERSION",
    "REBUILD_RESULT_SCHEMA_VERSION",
    "PDF_VISUAL_REVIEW_SCHEMA_VERSION",
    "TEMPLATE_SLOTS_SCHEMA_VERSION",
    "OPENXML_INVENTORY_SCHEMA_VERSION",
    "CAPTION_REFERENCE_CORPUS_AUDIT_SCHEMA_VERSION",
    "OBJECT_PACKAGE_CORPUS_AUDIT_SCHEMA_VERSION",
    "PHASE110_TEMPLATE_PROFILE_SCHEMA_VERSION",
    "STYLE_ATLAS_SCHEMA_VERSION",
    "PHASE110_TEMPLATE_SLOTS_SCHEMA_VERSION",
    "SEMANTIC_CANDIDATES_SCHEMA_VERSION",
    "SOURCE_SEMANTIC_MODEL_SCHEMA_VERSION",
    "TEMPLATE_SKELETON_MAP_SCHEMA_VERSION",
    "RENDER_PLAN_SCHEMA_VERSION",
    "PHASE110_PDF_GATE_SCHEMA_VERSION",
    "PHASE110_ACCEPTANCE_SCHEMA_VERSION",
    "PHASE110_PIPELINE_MODE",
    "TEMPLATE_PARITY_REPORT_SCHEMA_VERSION",
    "ContentBlock",
    "ContentBlockSet",
    "MigrationAction",
    "MigrationPlan",
    "MigrationPlanner",
    "RebuildArtifact",
    "RebuildResult",
    "RebuildStepResult",
    "PdfVisualReviewItem",
    "PdfVisualReviewResult",
    "TemplateSlot",
    "TemplateSlotSet",
    "OpenXmlInventory",
    "OpenXmlInventoryScanner",
    "CaptionReferenceCorpusAudit",
    "CaptionReferenceCorpusAuditor",
    "ObjectPackageCorpusAudit",
    "ObjectPackageCorpusAuditor",
    "Phase110TemplateProfile",
    "StyleAtlas",
    "TemplateProfileExtractor",
    "SemanticCandidates",
    "SourceSemanticModel",
    "SemanticCandidateExtractor",
    "TemplateSkeletonMap",
    "TemplateSkeletonBuilder",
    "RenderPlan",
    "RenderPlanner",
    "Phase110PdfGate",
    "Phase110PdfGateResult",
    "Phase110AcceptanceBuilder",
    "Phase110AcceptanceReport",
    "run_phase110_pipeline",
    "phase110_pipeline_status",
    "Phase110PipelineResult",
    "SkeletonFiller",
    "TemplateParityReport",
    "TemplateParityChecker",
    "TemplateSlotDetector",
    "TemplateFirstRebuilder",
    "RebuildPdfGate",
    "ZA_GEMINI_PROVIDER_NAME",
    "ZaGeminiConfig",
    "ZaGeminiVisualQaClient",
    "load_za_gemini_config",
    "merge_visual_review_into_report",
    "visual_review_items_for_human_review",
    "ThesisContentExtractor",
]
