"""Phase110 acceptance rollup report.

The Phase110 pipeline now writes many focused artifacts: template/source
inventories, semantic model, render plan, rebuild result, parity report, PDF
gate report, and optional corpus audits.  This module builds a compact
deliverability manifest over those artifacts so CLI/GUI/corpus runs can be
checked from one machine-readable report without copying raw thesis text into
the report.
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

PHASE110_ACCEPTANCE_SCHEMA_VERSION = "phase110_acceptance.v1"
PHASE110_PIPELINE_SUMMARY_NAME = "phase110_pipeline_summary.json"


@dataclass(frozen=True)
class Phase110AcceptanceReport:
    schema_version: str
    status: str
    deliverable: bool
    summary: dict[str, Any] = field(default_factory=dict)
    pipelines: list[dict[str, Any]] = field(default_factory=list)
    external_reports: list[dict[str, Any]] = field(default_factory=list)
    gates: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Phase110AcceptanceReport":
        if data.get("schema_version") != PHASE110_ACCEPTANCE_SCHEMA_VERSION:
            raise ValueError("unsupported phase110 acceptance schema_version")
        return cls(**dict(data))

    @classmethod
    def read_json(cls, path: str | Path) -> "Phase110AcceptanceReport":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class Phase110AcceptanceBuilder:
    """Build a compact acceptance manifest from existing Phase110 artifacts."""

    def build(
        self,
        *,
        pipeline_dirs: Iterable[str | Path] | None = None,
        pipeline_summaries: Iterable[str | Path] | None = None,
        caption_corpus_reports: Iterable[str | Path] | None = None,
        object_package_corpus_reports: Iterable[str | Path] | None = None,
        corpus_qa_reports: Iterable[str | Path] | None = None,
        output_json: str | Path | None = None,
        require_pdf_gate: bool = False,
    ) -> Phase110AcceptanceReport:
        summary_paths = _pipeline_summary_paths(pipeline_dirs, pipeline_summaries)
        if not summary_paths:
            raise ValueError("at least one Phase110 pipeline directory or summary is required")

        pipeline_records: list[dict[str, Any]] = []
        gates: list[dict[str, Any]] = []
        for index, summary_path in enumerate(summary_paths, start=1):
            pipeline = _pipeline_record(summary_path, index=index, require_pdf_gate=require_pdf_gate)
            pipeline_records.append(pipeline)
            gates.extend(pipeline.get("gates", []))

        external_reports = _external_report_records(caption_corpus_reports, object_package_corpus_reports, corpus_qa_reports)
        gates.extend(_external_report_gates(external_reports))

        summary = _acceptance_summary(pipeline_records, external_reports, gates, require_pdf_gate=require_pdf_gate)
        report = Phase110AcceptanceReport(
            schema_version=PHASE110_ACCEPTANCE_SCHEMA_VERSION,
            status=str(summary["status"]),
            deliverable=bool(summary["deliverable"]),
            summary=summary,
            pipelines=pipeline_records,
            external_reports=external_reports,
            gates=gates,
        )
        if output_json:
            report.write_json(output_json)
        return report


def _pipeline_summary_paths(
    pipeline_dirs: Iterable[str | Path] | None,
    pipeline_summaries: Iterable[str | Path] | None,
) -> list[Path]:
    paths: list[Path] = []
    for directory in pipeline_dirs or []:
        paths.append(Path(directory) / PHASE110_PIPELINE_SUMMARY_NAME)
    for summary in pipeline_summaries or []:
        paths.append(Path(summary))
    seen: set[str] = set()
    unique: list[Path] = []
    for path in paths:
        key = str(path.resolve())
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _pipeline_record(summary_path: Path, *, index: int, require_pdf_gate: bool) -> dict[str, Any]:
    pipeline_id = f"pipeline-{index:04d}"
    pipeline_dir = summary_path.parent
    base: dict[str, Any] = {
        "pipeline_id": pipeline_id,
        "summary_path": str(summary_path),
        "pipeline_dir": str(pipeline_dir),
        "status": "BLOCKING",
        "deliverable": False,
    }
    if not summary_path.exists():
        return {
            **base,
            "message": "phase110_pipeline_summary.json is missing",
            "gates": [
                _gate(
                    "pipeline_summary_exists",
                    "BLOCKING",
                    pipeline_id=pipeline_id,
                    message="phase110_pipeline_summary.json is missing",
                    evidence={"path": str(summary_path)},
                )
            ],
        }
    try:
        summary = _load_json(summary_path)
    except Exception as exc:  # pragma: no cover - defensive for user artifacts
        return {
            **base,
            "message": f"failed to load pipeline summary: {exc.__class__.__name__}",
            "gates": [
                _gate(
                    "pipeline_summary_loadable",
                    "BLOCKING",
                    pipeline_id=pipeline_id,
                    message=str(exc)[:240],
                    evidence={"path": str(summary_path)},
                )
            ],
        }

    gates = [_gate("pipeline_summary_exists", "PASS", pipeline_id=pipeline_id, evidence={"path": str(summary_path)})]
    formatted_docx = _path_from_summary(summary, "formatted_docx", pipeline_dir / "formatted.docx")
    formatted_pdf = _path_from_summary(summary, "formatted_pdf", None) or _path_from_summary(summary, "preview_pdf", None)
    template_parity_report = _path_from_summary(summary, "template_parity_report", pipeline_dir / "template_parity_report.json")
    source_model_path = pipeline_dir / "source_semantic_model.json"
    rebuild_result_path = pipeline_dir / "rebuild_result.json"

    formatted_docx_exists = formatted_docx.exists()
    gates.append(
        _gate(
            "formatted_docx_exists",
            "PASS" if formatted_docx_exists else "BLOCKING",
            pipeline_id=pipeline_id,
            message="formatted.docx exists" if formatted_docx_exists else "formatted.docx is missing",
            evidence={"path": str(formatted_docx)},
        )
    )
    zip_valid = bool(formatted_docx_exists and zipfile.is_zipfile(formatted_docx))
    gates.append(
        _gate(
            "formatted_docx_zip_valid",
            "PASS" if zip_valid else "BLOCKING",
            pipeline_id=pipeline_id,
            message="formatted.docx is a valid ZIP/DOCX package" if zip_valid else "formatted.docx is not a valid DOCX package",
            evidence={"path": str(formatted_docx)},
        )
    )

    parity_status = _pipeline_parity_status(summary, template_parity_report)
    gates.append(
        _gate(
            "template_parity_status",
            _normalize_status(parity_status),
            pipeline_id=pipeline_id,
            evidence={
                "status": parity_status,
                "warning_count": summary.get("parity_warning_count", 0),
                "blocking_count": summary.get("parity_blocking_count", 0),
                "path": str(template_parity_report),
                "exists": template_parity_report.exists(),
            },
        )
    )

    pdf_gate_status = summary.get("pdf_gate_status")
    if pdf_gate_status:
        gates.append(
            _gate(
                "pdf_gate_status",
                _normalize_status(str(pdf_gate_status)),
                pipeline_id=pipeline_id,
                evidence={
                    "status": pdf_gate_status,
                    "warning_count": summary.get("pdf_gate_warning_count", 0),
                    "blocking_count": summary.get("pdf_gate_blocking_count", 0),
                    "formatted_pdf": str(formatted_pdf) if formatted_pdf else None,
                    "formatted_pdf_exists": formatted_pdf.exists() if formatted_pdf else None,
                },
            )
        )
    else:
        gates.append(
            _gate(
                "pdf_gate_status",
                "BLOCKING" if require_pdf_gate else "SKIPPED",
                pipeline_id=pipeline_id,
                message="PDF Gate was not recorded",
                evidence={"require_pdf_gate": require_pdf_gate},
            )
        )

    section_judgment = _section_judgment_record(source_model_path, summary)
    gates.append(
        _gate(
            "section_content_judgment_complete",
            "PASS" if section_judgment["judgment_complete"] else "BLOCKING",
            pipeline_id=pipeline_id,
            message=section_judgment.get("message"),
            evidence={
                key: value
                for key, value in section_judgment.items()
                if key
                in {
                    "source_model_path",
                    "source_model_exists",
                    "section_node_count",
                    "judged_node_count",
                    "missing_judgment_count",
                    "scope_counts",
                    "judgment_status_counts",
                    "empty_section_node_count",
                    "section_content_warning_count",
                }
            },
        )
    )

    caption_reference = _caption_reference_record(summary)
    gates.append(
        _gate(
            "caption_reference_policy_status",
            _normalize_status(str(caption_reference.get("status") or "PASS")),
            pipeline_id=pipeline_id,
            evidence=caption_reference,
        )
    )

    pipeline_status = _normalize_status(str(summary.get("status") or "BLOCKING"))
    gates.append(
        _gate(
            "phase110_pipeline_status",
            pipeline_status,
            pipeline_id=pipeline_id,
            evidence={
                "status": summary.get("status"),
                "warning_count": summary.get("warning_count", 0),
                "blocking_count": summary.get("blocking_count", 0),
            },
        )
    )

    gate_status = _rollup_status([item["status"] for item in gates if item.get("pipeline_id") == pipeline_id])
    status = _rollup_status([pipeline_status, gate_status])
    deliverable = status in {"PASS", "WARNING"}
    return {
        **base,
        "status": status,
        "deliverable": deliverable,
        "task_id": summary.get("task_id"),
        "mode": summary.get("mode"),
        "pipeline_status": summary.get("status"),
        "delivery_status": summary.get("delivery_status"),
        "formatted_docx": str(formatted_docx),
        "formatted_pdf": str(formatted_pdf) if formatted_pdf else None,
        "artifact_checks": {
            "formatted_docx_exists": formatted_docx_exists,
            "formatted_docx_zip_valid": zip_valid,
            "template_parity_report_exists": template_parity_report.exists(),
            "source_semantic_model_exists": source_model_path.exists(),
            "rebuild_result_exists": rebuild_result_path.exists(),
            "formatted_pdf_exists": formatted_pdf.exists() if formatted_pdf else None,
        },
        "section_judgment": section_judgment,
        "caption_reference": caption_reference,
        "counts": {
            "chapter_count": summary.get("chapter_count", 0),
            "section_node_count": summary.get("section_node_count", 0),
            "object_count": summary.get("object_count", 0),
            "risky_object_count": summary.get("risky_object_count", 0),
            "figure_caption_label_count": summary.get("figure_caption_label_count", 0),
            "table_caption_label_count": summary.get("table_caption_label_count", 0),
            "body_figure_reference_count": summary.get("body_figure_reference_count", 0),
            "body_table_reference_count": summary.get("body_table_reference_count", 0),
            "unresolved_caption_reference_count": summary.get("unresolved_caption_reference_count", 0),
        },
        "gates": [item for item in gates if item.get("pipeline_id") == pipeline_id],
    }


def _load_json(path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("JSON root must be an object")
    return data


def _path_from_summary(summary: dict[str, Any], key: str, fallback: Path | None) -> Path | None:
    value = summary.get(key)
    if value:
        return Path(str(value))
    return fallback


def _pipeline_parity_status(summary: dict[str, Any], template_parity_report: Path) -> str:
    phase110 = summary.get("phase110") if isinstance(summary.get("phase110"), dict) else {}
    if phase110.get("parity_status"):
        return str(phase110["parity_status"])
    if template_parity_report.exists():
        try:
            data = _load_json(template_parity_report)
            return str(data.get("status") or "BLOCKING")
        except Exception:
            return "BLOCKING"
    if int(summary.get("parity_blocking_count") or 0) > 0:
        return "BLOCKING"
    if int(summary.get("parity_warning_count") or 0) > 0:
        return "WARNING"
    return "PASS"


def _section_judgment_record(source_model_path: Path, pipeline_summary: dict[str, Any]) -> dict[str, Any]:
    base: dict[str, Any] = {
        "source_model_path": str(source_model_path),
        "source_model_exists": source_model_path.exists(),
        "judgment_complete": False,
        "section_node_count": int(pipeline_summary.get("section_node_count") or 0),
        "empty_section_node_count": int(pipeline_summary.get("empty_section_node_count") or 0),
        "section_content_warning_count": int(pipeline_summary.get("section_content_warning_count") or 0),
        "scope_counts": pipeline_summary.get("section_content_scope_counts") or {},
        "judgment_status_counts": pipeline_summary.get("section_content_judgment_status_counts") or {},
    }
    if not source_model_path.exists():
        return {**base, "message": "source_semantic_model.json is missing; cannot prove per-section judgment"}
    try:
        model = _load_json(source_model_path)
    except Exception as exc:
        return {**base, "message": f"failed to load source semantic model: {exc.__class__.__name__}"}

    coverage = ((model.get("body") or {}).get("section_content_coverage") or {}) if isinstance(model.get("body"), dict) else {}
    nodes = coverage.get("nodes") if isinstance(coverage, dict) else []
    if not isinstance(nodes, list):
        nodes = []
    missing = [
        {
            "node_id": node.get("node_id") or node.get("path_id"),
            "title": node.get("title"),
        }
        for node in nodes
        if not isinstance(node, dict) or not node.get("content_scope") or not node.get("judgment_status")
    ]
    section_node_count = len(nodes)
    scope_counts = _count_node_values(nodes, "content_scope")
    judgment_status_counts = _count_node_values(nodes, "judgment_status")
    expected_count = int(pipeline_summary.get("section_node_count") or section_node_count)
    judgment_complete = bool(nodes) and not missing and section_node_count == expected_count
    return {
        **base,
        "judgment_complete": judgment_complete,
        "section_node_count": section_node_count,
        "judged_node_count": section_node_count - len(missing),
        "missing_judgment_count": len(missing),
        "missing_judgment_nodes": missing[:50],
        "scope_counts": scope_counts or base["scope_counts"],
        "judgment_status_counts": judgment_status_counts or base["judgment_status_counts"],
        "empty_section_node_count": int(scope_counts.get("empty", base["empty_section_node_count"])),
        "section_content_warning_count": int(judgment_status_counts.get("WARNING", base["section_content_warning_count"])),
        "message": "every section node has content_scope and judgment_status"
        if judgment_complete
        else "one or more section nodes lack content_scope/judgment_status or count parity failed",
    }


def _count_node_values(nodes: list[Any], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        value = node.get(key)
        if not value:
            continue
        counts[str(value)] = counts.get(str(value), 0) + 1
    return counts


def _caption_reference_record(summary: dict[str, Any]) -> dict[str, Any]:
    policy = summary.get("caption_reference_policy") if isinstance(summary.get("caption_reference_policy"), dict) else {}
    parity = summary.get("caption_reference_parity") if isinstance(summary.get("caption_reference_parity"), dict) else {}
    status = parity.get("status") or policy.get("status") or ("WARNING" if int(summary.get("unresolved_caption_reference_count") or 0) else "PASS")
    return {
        "status": status,
        "check_status": parity.get("status"),
        "figure_caption_label_count": summary.get("figure_caption_label_count", policy.get("figure_caption_label_count", 0)),
        "table_caption_label_count": summary.get("table_caption_label_count", policy.get("table_caption_label_count", 0)),
        "body_figure_reference_count": summary.get("body_figure_reference_count", policy.get("body_figure_reference_count", 0)),
        "body_table_reference_count": summary.get("body_table_reference_count", policy.get("body_table_reference_count", 0)),
        "caption_sequence_field_count": summary.get("caption_sequence_field_count", policy.get("caption_sequence_field_count", 0)),
        "unresolved_caption_reference_count": summary.get(
            "unresolved_caption_reference_count", policy.get("unresolved_caption_reference_count", 0)
        ),
    }


def _external_report_records(
    caption_corpus_reports: Iterable[str | Path] | None,
    object_package_corpus_reports: Iterable[str | Path] | None,
    corpus_qa_reports: Iterable[str | Path] | None,
) -> list[dict[str, Any]]:
    reports: list[dict[str, Any]] = []
    for path in caption_corpus_reports or []:
        reports.append(_external_report_record(Path(path), kind="caption_reference_corpus_audit"))
    for path in object_package_corpus_reports or []:
        reports.append(_external_report_record(Path(path), kind="object_package_corpus_audit"))
    for path in corpus_qa_reports or []:
        reports.append(_external_report_record(Path(path), kind="docx_corpus_qa"))
    return reports


def _external_report_record(path: Path, *, kind: str) -> dict[str, Any]:
    base = {"kind": kind, "path": str(path), "exists": path.exists(), "status": "BLOCKING"}
    if not path.exists():
        return {**base, "message": "report is missing"}
    try:
        data = _load_json(path)
    except Exception as exc:
        return {**base, "message": f"failed to load report: {exc.__class__.__name__}"}
    status = _normalize_external_status(str(data.get("status") or (data.get("summary") or {}).get("status") or "BLOCKING"))
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    return {
        **base,
        "status": status,
        "schema_version": data.get("schema_version"),
        "summary": _compact_external_summary(kind, summary),
    }


def _compact_external_summary(kind: str, summary: dict[str, Any]) -> dict[str, Any]:
    keys_by_kind = {
        "caption_reference_corpus_audit": [
            "input_count",
            "processed",
            "failed",
            "warning_count",
            "blocking_count",
            "documents_with_unresolved_references",
            "documents_with_caption_sequence_fields",
            "figure_caption_label_count",
            "table_caption_label_count",
            "body_figure_reference_count",
            "body_table_reference_count",
            "unresolved_caption_reference_count",
            "caption_sequence_field_count",
        ],
        "docx_corpus_qa": [
            "processed",
            "failed",
            "warning_count",
            "blocking_count",
            "phase110_processed",
            "original_hash_unchanged",
            "template_hash_unchanged",
        ],
        "object_package_corpus_audit": [
            "input_count",
            "processed",
            "failed",
            "warning_count",
            "blocking_count",
            "package_part_count",
            "relationship_count",
            "nested_relationship_count",
            "sidecar_relationship_part_count",
            "sidecar_relationship_count",
            "family_counts",
            "relationship_family_counts",
            "documents_with_nested_relationships",
            "documents_with_sidecar_relationships",
            "documents_needing_nested_part_merge",
        ],
    }
    keys = keys_by_kind.get(kind, ["processed", "failed", "warning_count", "blocking_count"])
    return {key: summary.get(key) for key in keys if key in summary}


def _external_report_gates(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    gates: list[dict[str, Any]] = []
    for index, report in enumerate(reports, start=1):
        gates.append(
            _gate(
                f"external_report_{report.get('kind')}",
                _normalize_status(str(report.get("status") or "BLOCKING")),
                pipeline_id=f"external-{index:04d}",
                message=report.get("message"),
                evidence={
                    "kind": report.get("kind"),
                    "path": report.get("path"),
                    "exists": report.get("exists"),
                    "status": report.get("status"),
                    "summary": report.get("summary", {}),
                },
            )
        )
    return gates


def _acceptance_summary(
    pipelines: list[dict[str, Any]],
    external_reports: list[dict[str, Any]],
    gates: list[dict[str, Any]],
    *,
    require_pdf_gate: bool,
) -> dict[str, Any]:
    gate_counts = _status_counts(item.get("status") for item in gates)
    pipeline_status_counts = _status_counts(item.get("status") for item in pipelines)
    external_status_counts = _status_counts(item.get("status") for item in external_reports)
    status = _rollup_status([*(item.get("status") for item in pipelines), *(item.get("status") for item in external_reports), *(item.get("status") for item in gates)])
    deliverable = status in {"PASS", "WARNING"}
    latest = _latest_deliverable(pipelines)
    section_node_count = sum(int((item.get("section_judgment") or {}).get("section_node_count") or 0) for item in pipelines)
    judged_node_count = sum(int((item.get("section_judgment") or {}).get("judged_node_count") or 0) for item in pipelines)
    missing_judgment_count = sum(int((item.get("section_judgment") or {}).get("missing_judgment_count") or 0) for item in pipelines)
    return {
        "status": status,
        "deliverable": deliverable,
        "delivery_status": "deliverable" if deliverable else "not_deliverable",
        "delivery_message": _delivery_message(status),
        "require_pdf_gate": require_pdf_gate,
        "pipeline_count": len(pipelines),
        "external_report_count": len(external_reports),
        "pipeline_status_counts": pipeline_status_counts,
        "external_report_status_counts": external_status_counts,
        "gate_status_counts": gate_counts,
        "blocking_count": int(gate_counts.get("BLOCKING", 0)) + int(pipeline_status_counts.get("BLOCKING", 0)) + int(external_status_counts.get("BLOCKING", 0)),
        "warning_count": int(gate_counts.get("WARNING", 0)) + int(pipeline_status_counts.get("WARNING", 0)) + int(external_status_counts.get("WARNING", 0)),
        "formatted_docx_count": sum(1 for item in pipelines if ((item.get("artifact_checks") or {}).get("formatted_docx_exists"))),
        "formatted_docx_zip_valid_count": sum(1 for item in pipelines if ((item.get("artifact_checks") or {}).get("formatted_docx_zip_valid"))),
        "section_node_count": section_node_count,
        "judged_section_node_count": judged_node_count,
        "missing_section_judgment_count": missing_judgment_count,
        "section_judgment_complete": section_node_count > 0 and missing_judgment_count == 0 and judged_node_count == section_node_count,
        "empty_section_node_count": sum(int((item.get("section_judgment") or {}).get("empty_section_node_count") or 0) for item in pipelines),
        "section_content_warning_count": sum(int((item.get("section_judgment") or {}).get("section_content_warning_count") or 0) for item in pipelines),
        "figure_caption_label_count": sum(int((item.get("caption_reference") or {}).get("figure_caption_label_count") or 0) for item in pipelines),
        "table_caption_label_count": sum(int((item.get("caption_reference") or {}).get("table_caption_label_count") or 0) for item in pipelines),
        "body_figure_reference_count": sum(int((item.get("caption_reference") or {}).get("body_figure_reference_count") or 0) for item in pipelines),
        "body_table_reference_count": sum(int((item.get("caption_reference") or {}).get("body_table_reference_count") or 0) for item in pipelines),
        "unresolved_caption_reference_count": sum(int((item.get("caption_reference") or {}).get("unresolved_caption_reference_count") or 0) for item in pipelines),
        "latest_deliverable": latest,
    }


def _latest_deliverable(pipelines: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidates: list[tuple[float, dict[str, Any]]] = []
    for item in pipelines:
        path = Path(str(item.get("formatted_docx") or ""))
        if not item.get("deliverable") or not path.exists():
            continue
        candidates.append(
            (
                path.stat().st_mtime,
                {
                    "pipeline_id": item.get("pipeline_id"),
                    "task_id": item.get("task_id"),
                    "formatted_docx": str(path),
                    "formatted_pdf": item.get("formatted_pdf"),
                    "summary_path": item.get("summary_path"),
                },
            )
        )
    if not candidates:
        return None
    return sorted(candidates, key=lambda item: item[0])[-1][1]


def _gate(
    gate_id: str,
    status: str,
    *,
    pipeline_id: str,
    message: str | None = None,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "gate_id": gate_id,
        "pipeline_id": pipeline_id,
        "status": status,
        "message": message,
        "evidence": evidence or {},
    }


def _normalize_external_status(status: str) -> str:
    if status.upper() == "FAIL":
        return "BLOCKING"
    return _normalize_status(status)


def _normalize_status(status: str) -> str:
    normalized = str(status or "").upper()
    if normalized in {"PASS", "WARNING", "BLOCKING", "SKIPPED"}:
        return normalized
    if normalized in {"FAIL", "FAILED", "ERROR"}:
        return "BLOCKING"
    return "BLOCKING"


def _rollup_status(statuses: Iterable[Any]) -> str:
    normalized = [_normalize_status(str(status)) for status in statuses if status]
    if any(status == "BLOCKING" for status in normalized):
        return "BLOCKING"
    if any(status == "WARNING" for status in normalized):
        return "WARNING"
    return "PASS"


def _status_counts(statuses: Iterable[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for status in statuses:
        if not status:
            continue
        normalized = _normalize_status(str(status))
        counts[normalized] = counts.get(normalized, 0) + 1
    return counts


def _delivery_message(status: str) -> str:
    if status == "PASS":
        return "可交付：Phase110 验收汇总未发现阻断或警告"
    if status == "WARNING":
        return "可交付但需关注：Phase110 验收汇总存在警告项"
    return "不可交付：Phase110 验收汇总存在阻断项"
