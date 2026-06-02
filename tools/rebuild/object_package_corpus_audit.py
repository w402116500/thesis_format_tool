"""Phase110 object package-part corpus audit.

This read-only audit scans DOCX OPC relationships for object package families
that Phase110 must preserve deterministically: media, embeddings, charts, and
diagrams.  It emits counts and package-part names only; it does not copy OOXML
payloads or paragraph text into the report.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .openxml_inventory import OpenXmlInventoryScanner

OBJECT_PACKAGE_CORPUS_AUDIT_SCHEMA_VERSION = "object_package_corpus_audit.v1"

OBJECT_FAMILIES = ("media", "embeddings", "charts", "diagrams")


@dataclass(frozen=True)
class ObjectPackageCorpusAudit:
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
    def from_dict(cls, data: dict[str, Any]) -> "ObjectPackageCorpusAudit":
        if data.get("schema_version") != OBJECT_PACKAGE_CORPUS_AUDIT_SCHEMA_VERSION:
            raise ValueError("unsupported object package corpus audit schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "ObjectPackageCorpusAudit":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class ObjectPackageCorpusAuditor:
    """Run a read-only object package-part audit for multiple DOCX files."""

    def audit(
        self,
        inputs: Iterable[str | Path],
        *,
        report_json: str | Path | None = None,
    ) -> ObjectPackageCorpusAudit:
        paths = [Path(item) for item in inputs]
        documents = [_audit_one(path, index) for index, path in enumerate(paths, start=1)]
        summary = _aggregate_summary(documents)
        report = ObjectPackageCorpusAudit(
            schema_version=OBJECT_PACKAGE_CORPUS_AUDIT_SCHEMA_VERSION,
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
        relationships = _object_relationships((inventory.relationships or {}).get("by_part", {}))
        object_parts = _object_parts(inventory.package.get("parts") or [])
        sidecars = _sidecar_relationship_parts(object_parts, inventory.relationships.get("by_part", {}))
        family_counts = _family_counts(object_parts)
        relationship_family_counts = _relationship_family_counts(relationships)
        nested_relationship_count = sum(1 for item in relationships if item.get("source_family") in {"charts", "diagrams", "embeddings"})
        sidecar_relationship_count = sum(item.get("relationship_count", 0) for item in sidecars)
        status = "WARNING" if sidecars or nested_relationship_count else "PASS"
        return {
            **base,
            "status": status,
            "docx_hash": inventory.docx_hash,
            "package_part_count": len(object_parts),
            "object_parts": object_parts[:500],
            "family_counts": family_counts,
            "relationship_count": len(relationships),
            "relationship_family_counts": relationship_family_counts,
            "nested_relationship_count": nested_relationship_count,
            "sidecar_relationship_part_count": len(sidecars),
            "sidecar_relationship_count": sidecar_relationship_count,
            "sidecar_relationship_parts": sidecars[:200],
            "documents_needing_nested_part_merge": bool(sidecars or nested_relationship_count),
        }
    except Exception as exc:  # pragma: no cover - defensive for invalid user files
        return {
            **base,
            "error_type": exc.__class__.__name__,
            "error_message": str(exc)[:240],
        }


def _object_parts(parts: Iterable[Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for value in sorted(str(item).replace("\\", "/").lstrip("/") for item in parts):
        family = _object_family(value)
        if not family:
            continue
        output.append(
            {
                "part_name": value,
                "family": family,
                "extension": Path(value).suffix.lstrip(".").lower(),
            }
        )
    return output


def _object_relationships(by_part: dict[str, Any]) -> list[dict[str, Any]]:
    relationships: list[dict[str, Any]] = []
    if not isinstance(by_part, dict):
        return relationships
    for source_part, items in sorted(by_part.items()):
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or item.get("target_mode") == "External":
                continue
            target_part = str(item.get("target_part") or "").replace("\\", "/").lstrip("/")
            target_family = _object_family(target_part)
            if not target_family:
                continue
            source = None if source_part == "(package)" else str(source_part or "")
            relationships.append(
                {
                    "source_part": source,
                    "source_family": _object_family(source or ""),
                    "id": item.get("id"),
                    "type": item.get("type"),
                    "target": item.get("target"),
                    "target_part": target_part,
                    "target_family": target_family,
                }
            )
    return relationships


def _sidecar_relationship_parts(object_parts: list[dict[str, Any]], by_part: dict[str, Any]) -> list[dict[str, Any]]:
    sidecars: list[dict[str, Any]] = []
    if not isinstance(by_part, dict):
        return sidecars
    object_part_names = {item["part_name"] for item in object_parts}
    for part in sorted(object_part_names):
        rels = by_part.get(part)
        if not isinstance(rels, list):
            continue
        object_targets = [
            str(item.get("target_part") or "").replace("\\", "/").lstrip("/")
            for item in rels
            if isinstance(item, dict)
            and item.get("target_mode") != "External"
            and _object_family(str(item.get("target_part") or ""))
        ]
        sidecars.append(
            {
                "owner_part": part,
                "owner_family": _object_family(part),
                "relationship_count": len(rels),
                "object_target_count": len(object_targets),
                "object_target_families": _counts(_object_family(target) for target in object_targets),
                "object_targets": sorted(set(object_targets))[:100],
            }
        )
    return sidecars


def _family_counts(object_parts: list[dict[str, Any]]) -> dict[str, int]:
    counts = {family: 0 for family in OBJECT_FAMILIES}
    for item in object_parts:
        family = item.get("family")
        if family in counts:
            counts[family] += 1
    return counts


def _relationship_family_counts(relationships: list[dict[str, Any]]) -> dict[str, int]:
    return {family: sum(1 for item in relationships if item.get("target_family") == family) for family in OBJECT_FAMILIES}


def _object_family(part_name: str | None) -> str | None:
    normalized = (part_name or "").replace("\\", "/").lstrip("/")
    prefixes = {
        "word/media/": "media",
        "word/embeddings/": "embeddings",
        "word/charts/": "charts",
        "word/diagrams/": "diagrams",
    }
    for prefix, family in prefixes.items():
        if normalized.startswith(prefix) and "/_rels/" not in normalized:
            return family
    return None


def _counts(values: Iterable[str | None]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        if not value:
            continue
        counts[value] = counts.get(value, 0) + 1
    return counts


def _aggregate_summary(documents: list[dict[str, Any]]) -> dict[str, Any]:
    blocking_count = sum(1 for item in documents if item.get("status") == "BLOCKING")
    warning_count = sum(1 for item in documents if item.get("status") == "WARNING")
    status = "BLOCKING" if blocking_count else ("WARNING" if warning_count else "PASS")
    family_counts = {family: 0 for family in OBJECT_FAMILIES}
    relationship_family_counts = {family: 0 for family in OBJECT_FAMILIES}
    for doc in documents:
        for family in OBJECT_FAMILIES:
            family_counts[family] += int((doc.get("family_counts") or {}).get(family) or 0)
            relationship_family_counts[family] += int((doc.get("relationship_family_counts") or {}).get(family) or 0)
    return {
        "status": status,
        "input_count": len(documents),
        "processed": sum(1 for item in documents if item.get("status") in {"PASS", "WARNING"}),
        "failed": blocking_count,
        "warning_count": warning_count,
        "blocking_count": blocking_count,
        "package_part_count": sum(int(item.get("package_part_count") or 0) for item in documents),
        "relationship_count": sum(int(item.get("relationship_count") or 0) for item in documents),
        "nested_relationship_count": sum(int(item.get("nested_relationship_count") or 0) for item in documents),
        "sidecar_relationship_part_count": sum(int(item.get("sidecar_relationship_part_count") or 0) for item in documents),
        "sidecar_relationship_count": sum(int(item.get("sidecar_relationship_count") or 0) for item in documents),
        "family_counts": family_counts,
        "relationship_family_counts": relationship_family_counts,
        "documents_with_nested_relationships": [
            item.get("document_id")
            for item in documents
            if int(item.get("nested_relationship_count") or 0) > 0
        ],
        "documents_with_sidecar_relationships": [
            item.get("document_id")
            for item in documents
            if int(item.get("sidecar_relationship_part_count") or 0) > 0
        ],
        "documents_needing_nested_part_merge": [
            item.get("document_id")
            for item in documents
            if item.get("documents_needing_nested_part_merge")
        ],
    }
