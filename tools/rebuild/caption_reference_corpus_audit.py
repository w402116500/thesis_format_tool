"""Phase 110 caption/reference corpus audit.

This module runs the Phase110 source semantic extractor across a set of DOCX
files and emits a compact, label-only report for figure/table caption parity.
It intentionally avoids writing raw paragraph previews or OOXML into the corpus
report; full semantic models can still be produced by the lower-level
``phase110-source-semantics`` command when needed.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .openxml_inventory import OpenXmlInventoryScanner
from .semantic_candidate_extractor import SemanticCandidateExtractor

CAPTION_REFERENCE_CORPUS_AUDIT_SCHEMA_VERSION = "caption_reference_corpus_audit.v1"


@dataclass(frozen=True)
class CaptionReferenceCorpusAudit:
    schema_version: str
    status: str
    summary: dict[str, Any] = field(default_factory=dict)
    documents: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CaptionReferenceCorpusAudit":
        if data.get("schema_version") != CAPTION_REFERENCE_CORPUS_AUDIT_SCHEMA_VERSION:
            raise ValueError("unsupported caption reference corpus audit schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "CaptionReferenceCorpusAudit":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class CaptionReferenceCorpusAuditor:
    """Run a read-only caption/reference audit for multiple DOCX files."""

    def audit(
        self,
        inputs: Iterable[str | Path],
        *,
        report_json: str | Path | None = None,
    ) -> CaptionReferenceCorpusAudit:
        paths = [Path(item) for item in inputs]
        documents = [_audit_one(path, index) for index, path in enumerate(paths, start=1)]
        summary = _aggregate_summary(documents)
        report = CaptionReferenceCorpusAudit(
            schema_version=CAPTION_REFERENCE_CORPUS_AUDIT_SCHEMA_VERSION,
            status=str(summary["status"]),
            summary=summary,
            documents=documents,
        )
        if report_json:
            report.write_json(report_json)
        return report


def _audit_one(path: Path, index: int) -> dict[str, Any]:
    document_id = f"doc-{index:04d}"
    base: dict[str, Any] = {
        "document_id": document_id,
        "path": str(path),
        "status": "BLOCKING",
    }
    try:
        inventory = OpenXmlInventoryScanner().scan(path, document_id=document_id)
        _, model = SemanticCandidateExtractor().extract(inventory, source_document_id=document_id)
        policy = _caption_reference_summary_policy((model.metadata or {}).get("caption_reference_policy", {}))
        unresolved = int(policy.get("unresolved_caption_reference_count") or 0)
        status = "WARNING" if unresolved else "PASS"
        return {
            **base,
            "status": status,
            "docx_hash": inventory.docx_hash,
            "candidate_count": model.summary.get("candidate_count", 0),
            "chapter_count": model.summary.get("chapter_count", 0),
            "caption_reference_policy": policy,
        }
    except Exception as exc:  # pragma: no cover - exercised through invalid user files
        return {
            **base,
            "error_type": exc.__class__.__name__,
            "error_message": str(exc)[:240],
        }


def _caption_reference_summary_policy(policy: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(policy, dict) or not policy:
        return {}
    return {
        "status": policy.get("status"),
        "figure_caption_label_count": policy.get("figure_caption_label_count", 0),
        "table_caption_label_count": policy.get("table_caption_label_count", 0),
        "body_figure_reference_count": policy.get("body_figure_reference_count", 0),
        "body_table_reference_count": policy.get("body_table_reference_count", 0),
        "body_figure_reference_label_count": policy.get("body_figure_reference_label_count", 0),
        "body_table_reference_label_count": policy.get("body_table_reference_label_count", 0),
        "caption_sequence_field_count": policy.get("caption_sequence_field_count", 0),
        "caption_sequence_paragraph_count": policy.get("caption_sequence_paragraph_count", 0),
        "unresolved_caption_reference_count": policy.get("unresolved_caption_reference_count", 0),
        "figure_caption_labels": list(policy.get("figure_caption_labels") or [])[:200],
        "table_caption_labels": list(policy.get("table_caption_labels") or [])[:200],
        "body_figure_reference_labels": list(policy.get("body_figure_reference_labels") or [])[:200],
        "body_table_reference_labels": list(policy.get("body_table_reference_labels") or [])[:200],
        "unresolved_figure_reference_labels": list(policy.get("unresolved_figure_reference_labels") or [])[:200],
        "unresolved_table_reference_labels": list(policy.get("unresolved_table_reference_labels") or [])[:200],
    }


def _aggregate_summary(documents: list[dict[str, Any]]) -> dict[str, Any]:
    blocking_count = sum(1 for item in documents if item.get("status") == "BLOCKING")
    warning_count = sum(1 for item in documents if item.get("status") == "WARNING")
    status = "BLOCKING" if blocking_count else ("WARNING" if warning_count else "PASS")
    totals = {
        "figure_caption_label_count": 0,
        "table_caption_label_count": 0,
        "body_figure_reference_count": 0,
        "body_table_reference_count": 0,
        "caption_sequence_field_count": 0,
        "caption_sequence_paragraph_count": 0,
        "unresolved_caption_reference_count": 0,
    }
    aggregate_labels: dict[str, set[str]] = {
        "figure_caption_labels": set(),
        "table_caption_labels": set(),
        "body_figure_reference_labels": set(),
        "body_table_reference_labels": set(),
        "unresolved_figure_reference_labels": set(),
        "unresolved_table_reference_labels": set(),
    }
    for doc in documents:
        policy = doc.get("caption_reference_policy") if isinstance(doc.get("caption_reference_policy"), dict) else {}
        for key in totals:
            totals[key] += int(policy.get(key) or 0)
        for key in aggregate_labels:
            aggregate_labels[key].update(str(value) for value in policy.get(key) or [])
    return {
        "status": status,
        "input_count": len(documents),
        "processed": sum(1 for item in documents if item.get("status") in {"PASS", "WARNING"}),
        "failed": blocking_count,
        "warning_count": warning_count,
        "blocking_count": blocking_count,
        "documents_with_unresolved_references": [
            item.get("document_id")
            for item in documents
            if int(((item.get("caption_reference_policy") or {}).get("unresolved_caption_reference_count") or 0)) > 0
        ],
        "documents_with_caption_sequence_fields": [
            item.get("document_id")
            for item in documents
            if int(((item.get("caption_reference_policy") or {}).get("caption_sequence_field_count") or 0)) > 0
        ],
        **totals,
        **{key: sorted(values)[:500] for key, values in aggregate_labels.items()},
    }
