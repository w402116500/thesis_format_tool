"""Template slot detection for Template-First Rebuild.

Phase 86 provides a conservative MVP: infer stable insertion slots from the
existing template profile without mutating the template. Later phases can refine
slots by scanning concrete placeholder paragraphs and section boundaries.
"""

from __future__ import annotations

from pathlib import Path

from tools.core.template_profile import TemplateProfile, TemplateProfiler
from tools.rebuild.schemas import TemplateSlot, TemplateSlotSet


class TemplateSlotDetector:
    """Build `template_slots.v1` artifacts from a template DOCX/profile."""

    def __init__(self, profiler: TemplateProfiler | None = None) -> None:
        self.profiler = profiler or TemplateProfiler()

    def detect(
        self,
        template_docx: str | Path,
        *,
        template_document_id: str = "template",
        out_json: str | Path | None = None,
        profile_out_json: str | Path | None = None,
    ) -> TemplateSlotSet:
        profile = self.profiler.extract(template_docx, profile_out_json)
        return self.from_profile(profile, template_document_id=template_document_id, out_json=out_json)

    def from_profile(
        self,
        profile: TemplateProfile,
        *,
        template_document_id: str = "template",
        out_json: str | Path | None = None,
    ) -> TemplateSlotSet:
        role_candidates = profile.role_candidates or {}
        slots: list[TemplateSlot] = []
        self._append_if_style(
            slots,
            slot_id="slot:abstract:000000",
            slot_type="abstract",
            label="摘要槽位",
            target_style_id=role_candidates.get("body"),
            accepted_block_types=["abstract_heading", "abstract", "paragraph"],
            required=False,
            confidence=0.62,
            metadata={"inferred_from": "body style candidate", "preserve_template_page_setup": True},
        )
        self._append_if_style(
            slots,
            slot_id="slot:keywords:000000",
            slot_type="keywords",
            label="关键词槽位",
            target_style_id=role_candidates.get("body"),
            accepted_block_types=["keyword", "paragraph"],
            required=False,
            confidence=0.58,
            metadata={"inferred_from": "body style candidate", "preserve_template_page_setup": True},
        )
        slots.append(
            TemplateSlot(
                slot_id="slot:body:000000",
                slot_type="body",
                order=len(slots),
                label="正文主槽位",
                target_style_id=role_candidates.get("body"),
                accepted_block_types=[
                    "heading",
                    "paragraph",
                    "list",
                    "table",
                    "figure",
                    "figure_caption",
                    "table_caption",
                    "equation",
                ],
                required=True,
                confidence=0.78 if role_candidates.get("body") else 0.55,
                metadata={
                    "inferred_from": "template profile role candidates",
                    "heading_1_style": role_candidates.get("heading_1"),
                    "heading_2_style": role_candidates.get("heading_2"),
                    "heading_3_style": role_candidates.get("heading_3"),
                    "preserve_template_page_setup": True,
                    "preserve_template_header_footer": True,
                },
            ).validated()
        )
        slots.append(
            TemplateSlot(
                slot_id="slot:references:000000",
                slot_type="references",
                order=len(slots),
                label="参考文献槽位",
                target_style_id=role_candidates.get("reference") or role_candidates.get("body"),
                accepted_block_types=["reference_heading", "reference_item", "paragraph"],
                required=False,
                confidence=0.7 if role_candidates.get("reference") else 0.56,
                metadata={"inferred_from": "reference/body style candidate", "preserve_template_page_setup": True},
            ).validated()
        )
        slot_set = TemplateSlotSet.create(
            template_document_id=template_document_id,
            template_path=profile.template_path,
            template_hash=profile.template_hash,
            slots=slots,
            summary={
                "detector": "TemplateSlotDetector",
                "source_style_count": len(profile.styles),
                "preserves_page_settings": bool(profile.summary.get("has_page_settings")),
                "role_candidates": {key: value for key, value in role_candidates.items() if value},
            },
        )
        if out_json:
            slot_set.write_json(out_json)
        return slot_set

    def _append_if_style(
        self,
        slots: list[TemplateSlot],
        *,
        slot_id: str,
        slot_type: str,
        label: str,
        target_style_id: str | None,
        accepted_block_types: list[str],
        required: bool,
        confidence: float,
        metadata: dict[str, object],
    ) -> None:
        slots.append(
            TemplateSlot(
                slot_id=slot_id,
                slot_type=slot_type,
                order=len(slots),
                label=label,
                target_style_id=target_style_id,
                accepted_block_types=accepted_block_types,
                required=required,
                confidence=confidence,
                metadata=metadata,
            ).validated()
        )
