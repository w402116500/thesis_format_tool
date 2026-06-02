"""Gemini-backed cover mapping generator for Phase111.

This module only generates the existing ``phase111_cover_mapping.v1`` JSON
contract.  It does not modify DOCX files; ``Phase111CoverMapper`` remains the
single programmatic writer for reference-cover slot replacement.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .gemini_client import Phase111GeminiClient
from .schemas import PHASE111_COVER_MAPPING_SCHEMA_VERSION, Phase111CoverMapping

PHASE111_COVER_MAPPING_AI_RESULT_SCHEMA_VERSION = "phase111_cover_mapping_ai_result.v1"


@dataclass(frozen=True)
class Phase111CoverMappingGeneratorOptions:
    mode: str = "deterministic_fallback"
    allow_fallback_on_ai_failure: bool = True
    max_items: int = 80
    max_pages: int = 8


class Phase111CoverMappingGenerator:
    """Create cover_mapping.json from Gemini evidence with deterministic fallback."""

    def generate(
        self,
        *,
        source_extract: Any,
        template_extract: Any,
        deterministic_mapping: dict[str, Any],
        output_json: str | Path,
        prompt_json: str | Path | None = None,
        response_json: str | Path | None = None,
        options: Phase111CoverMappingGeneratorOptions | None = None,
        gemini_client: Phase111GeminiClient | None = None,
    ) -> dict[str, Any]:
        options = options or Phase111CoverMappingGeneratorOptions()
        output_path = Path(output_json)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        prompt_path = Path(prompt_json) if prompt_json is not None else output_path.with_name("cover_mapping_prompt.json")
        response_path = Path(response_json) if response_json is not None else output_path.with_name("cover_mapping_ai_response.json")
        prompt_path.parent.mkdir(parents=True, exist_ok=True)
        response_path.parent.mkdir(parents=True, exist_ok=True)

        if options.mode != "gemini":
            mapping = self._mapping_with_note(deterministic_mapping, "deterministic_cover_mapping_generator")
            output_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
            return self._result(
                status="SKIP",
                mode=options.mode,
                mapping_source="deterministic_fallback",
                output_path=output_path,
                prompt_path=None,
                response_path=None,
                ai_status="SKIP",
                fallback_used=True,
                summary={"reason": "cover_mapping_mode_not_gemini"},
            )

        prompt_payload = self._build_prompt_payload(source_extract, template_extract, deterministic_mapping, options)
        prompt_path.write_text(json.dumps(prompt_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        client = gemini_client or Phase111GeminiClient()
        prompt = (
            "你是论文封面字段映射器。只输出 JSON 对象，不要输出 Markdown。"
            "你只能识别源封面字段与参考封面 slot 的对应关系，不能改写、翻译、补全任何内容。"
            "输出必须是 phase111_cover_mapping.v1 对象，可直接交给程序替换 DOCX。"
            "若无法安全匹配，使用 deterministic_mapping 中的保守 title 映射或输出 use_source_cover。"
            "replace_mode 只允许 paragraph_text、table_cell_text、skip、unsupported。"
            "不得生成源文档中不存在的英文题名或 Design and Implementation of... 之类补全文字。"
            "\n\n输入：\n"
            + json.dumps(prompt_payload, ensure_ascii=False, indent=2)
        )
        response = client.generate_json(
            prompt=prompt,
            response_schema_version=PHASE111_COVER_MAPPING_SCHEMA_VERSION,
        )
        response_path.write_text(json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8")
        parsed = response.get("parsed") if isinstance(response.get("parsed"), dict) else None
        if response.get("status") == "PASS" and parsed is not None:
            try:
                mapping = self._sanitize_ai_mapping(parsed, deterministic_mapping, prompt_payload=prompt_payload)
                issues = Phase111CoverMapping.from_dict(mapping).validation_issues()
                issues.extend(self._safety_validation_issues(mapping, prompt_payload))
                if not issues:
                    output_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
                    return self._result(
                        status="PASS",
                        mode=options.mode,
                        mapping_source="gemini",
                        output_path=output_path,
                        prompt_path=prompt_path,
                        response_path=response_path,
                        ai_status="PASS",
                        fallback_used=False,
                        summary={"slot_count": len(mapping.get("reference_slots", []))},
                    )
                ai_error = "; ".join(issue.message for issue in issues)
            except Exception as exc:  # noqa: BLE001 - result must remain structured.
                ai_error = str(exc)
        else:
            ai_error = str(response.get("error") or response.get("status") or "Gemini cover mapping failed")

        if options.allow_fallback_on_ai_failure:
            mapping = self._mapping_with_note(deterministic_mapping, f"gemini_cover_mapping_fallback: {ai_error}")
            output_path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
            return self._result(
                status="WARN",
                mode=options.mode,
                mapping_source="deterministic_fallback",
                output_path=output_path,
                prompt_path=prompt_path,
                response_path=response_path,
                ai_status=str(response.get("status") or "ERROR"),
                fallback_used=True,
                summary={"ai_error": ai_error},
            )

        return self._result(
            status="FAIL",
            mode=options.mode,
            mapping_source="none",
            output_path=None,
            prompt_path=prompt_path,
            response_path=response_path,
            ai_status=str(response.get("status") or "ERROR"),
            fallback_used=False,
            summary={"ai_error": ai_error},
        )

    def _build_prompt_payload(
        self,
        source_extract: Any,
        template_extract: Any,
        deterministic_mapping: dict[str, Any],
        options: Phase111CoverMappingGeneratorOptions,
    ) -> dict[str, Any]:
        source_raw = self._read_json((source_extract.artifacts or {}).get("docx_raw_text"))
        template_raw = self._read_json((template_extract.artifacts or {}).get("docx_raw_text"))
        return {
            "schema_version": "phase111_cover_mapping_request.v1",
            "task": "Generate phase111_cover_mapping.v1 without changing thesis content.",
            "hard_rules": [
                "Do not rewrite, translate, summarize, expand, shorten, polish or invent any cover field.",
                "Use only exact source field text as replacement values.",
                "If a slot is in textbox/shape/image/unknown location, mark replace_mode=unsupported unless paragraph/table-cell replacement is safe.",
                "English title may only be copied if it exists in source evidence; never generate a translated English title.",
            ],
            "output_schema_version": PHASE111_COVER_MAPPING_SCHEMA_VERSION,
            "deterministic_mapping": deterministic_mapping,
            "source_cover_items": self._front_items(source_raw, options.max_items),
            "reference_cover_items": self._front_items(template_raw, options.max_items),
            "vision_evidence": {
                "source": self._page_evidence(source_extract, options.max_pages),
                "template": self._page_evidence(template_extract, options.max_pages),
            },
        }

    def _sanitize_ai_mapping(
        self,
        mapping: dict[str, Any],
        deterministic_mapping: dict[str, Any],
        *,
        prompt_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        sanitized = dict(mapping)
        sanitized["schema_version"] = PHASE111_COVER_MAPPING_SCHEMA_VERSION
        sanitized.setdefault("strategy", deterministic_mapping.get("strategy", "use_reference_cover"))
        sanitized.setdefault("decision", deterministic_mapping.get("decision", {}))
        sanitized.setdefault("source_fields", deterministic_mapping.get("source_fields", {}))
        sanitized.setdefault("reference_slots", deterministic_mapping.get("reference_slots", []))
        sanitized.setdefault("safety_checks", deterministic_mapping.get("safety_checks", {}))
        notes = list(sanitized.get("notes") or []) if isinstance(sanitized.get("notes"), list) else []
        notes.append("gemini_cover_mapping")
        sanitized["notes"] = [str(item) for item in notes]

        source_evidence = self._source_evidence_texts(prompt_payload or {})
        original_source_fields = sanitized.get("source_fields") if isinstance(sanitized.get("source_fields"), dict) else {}
        original_slots = sanitized.get("reference_slots") if isinstance(sanitized.get("reference_slots"), list) else []
        sanitized["source_fields"] = self._sanitize_source_fields(original_source_fields, source_evidence)
        sanitized["reference_slots"] = self._sanitize_reference_slots(original_slots, sanitized["source_fields"])
        rejected_fields = [str(name) for name in original_source_fields.keys() if str(name) not in sanitized["source_fields"]]
        rejected_slots = []
        for index, slot in enumerate(sanitized["reference_slots"]):
            original = original_slots[index] if index < len(original_slots) and isinstance(original_slots[index], dict) else {}
            if original.get("replace_mode") in {"paragraph_text", "table_cell_text"} and slot.get("replace_mode") == "skip" and slot.get("skip_reason"):
                rejected_slots.append(str(slot.get("slot_id") or index))
        if rejected_fields or rejected_slots:
            sanitized["_phase111_rejected_ai_mapping"] = {"source_fields": rejected_fields, "reference_slots": rejected_slots}

        safety = sanitized.get("safety_checks") if isinstance(sanitized.get("safety_checks"), dict) else {}
        deterministic_safety = deterministic_mapping.get("safety_checks") if isinstance(deterministic_mapping.get("safety_checks"), dict) else {}
        forbidden = [str(item) for item in safety.get("forbidden_text_after_replace", []) if str(item)] if isinstance(safety.get("forbidden_text_after_replace"), list) else []
        for item in deterministic_safety.get("forbidden_text_after_replace", []) if isinstance(deterministic_safety.get("forbidden_text_after_replace"), list) else []:
            if str(item) and str(item) not in forbidden:
                forbidden.append(str(item))
        required = [str(item) for item in safety.get("required_text_after_replace", []) if str(item)] if isinstance(safety.get("required_text_after_replace"), list) else []
        for item in deterministic_safety.get("required_text_after_replace", []) if isinstance(deterministic_safety.get("required_text_after_replace"), list) else []:
            text = str(item)
            if text and text not in required and not self._looks_like_combined_cover_blob(text):
                required.append(text)
        for field in sanitized["source_fields"].values():
            if isinstance(field, dict):
                value = str(field.get("value") or "").strip()
                if value and value not in required and not self._looks_like_combined_cover_blob(value):
                    required.append(value)
        sanitized["safety_checks"] = {**safety, "forbidden_text_after_replace": forbidden, "required_text_after_replace": required}
        return sanitized

    def _sanitize_source_fields(self, source_fields: Any, source_evidence: list[str]) -> dict[str, Any]:
        if not isinstance(source_fields, dict):
            return {}
        result: dict[str, Any] = {}
        for name, raw in source_fields.items():
            field_name = str(name).strip()
            if not field_name:
                continue
            value = str(raw.get("value") if isinstance(raw, dict) else raw or "").strip()
            if not value:
                continue
            if self._looks_like_combined_cover_blob(value) and field_name in {"title_cn", "title_en", "title", "english_title"}:
                continue
            if not self._value_in_source_evidence(value, source_evidence):
                continue
            if isinstance(raw, dict):
                result[field_name] = {**raw, "value": value}
            else:
                result[field_name] = {"value": value, "confidence": 0.5, "evidence": "ai_mapping"}
        return result

    def _sanitize_reference_slots(self, slots: Any, source_fields: dict[str, Any]) -> list[dict[str, Any]]:
        if not isinstance(slots, list):
            return []
        result: list[dict[str, Any]] = []
        for slot in slots:
            if not isinstance(slot, dict):
                continue
            item = dict(slot)
            mode = str(item.get("replace_mode") or "skip")
            if mode not in {"paragraph_text", "table_cell_text", "skip", "unsupported"}:
                item["replace_mode"] = "unsupported"
                item["required"] = False
                result.append(item)
                continue
            field = str(item.get("replacement_source_field") or "")
            if mode in {"paragraph_text", "table_cell_text"} and field not in source_fields:
                item["replace_mode"] = "skip"
                item["required"] = False
                item["skip_reason"] = "source_field_rejected_or_missing"
            result.append(item)
        return result

    def _safety_validation_issues(self, mapping: dict[str, Any], prompt_payload: dict[str, Any]) -> list[Any]:
        issues = []
        rejected = mapping.get("_phase111_rejected_ai_mapping") if isinstance(mapping.get("_phase111_rejected_ai_mapping"), dict) else {}
        if rejected.get("source_fields") or rejected.get("reference_slots"):
            issues.append(self._issue("cover_ai_mapping_rejected", "_phase111_rejected_ai_mapping", f"unsafe AI cover mapping entries rejected: {rejected}"))
        source_evidence = self._source_evidence_texts(prompt_payload)
        for field_name, raw in (mapping.get("source_fields") or {}).items() if isinstance(mapping.get("source_fields"), dict) else []:
            value = str(raw.get("value") if isinstance(raw, dict) else raw or "").strip()
            if not value:
                continue
            if self._looks_like_combined_cover_blob(value) and str(field_name) in {"title_cn", "title_en", "title", "english_title"}:
                issues.append(self._issue("cover_source_field_blob", f"source_fields.{field_name}", f"cover field looks like a combined cover blob: {field_name}"))
            if not self._value_in_source_evidence(value, source_evidence):
                issues.append(self._issue("cover_source_field_not_in_source", f"source_fields.{field_name}", f"cover field value is not present in source evidence: {field_name}"))
        required = (((mapping.get("safety_checks") or {}).get("required_text_after_replace")) if isinstance(mapping.get("safety_checks"), dict) else [])
        if isinstance(required, list):
            for index, item in enumerate(required):
                text = str(item or "")
                if self._looks_like_combined_cover_blob(text):
                    issues.append(self._issue("cover_required_text_blob", f"safety_checks.required_text_after_replace[{index}]", "required cover text is too broad and looks like a combined cover blob"))
        return issues

    def _issue(self, code: str, path: str, message: str) -> Any:
        from .schemas import ValidationIssue

        return ValidationIssue("blocking", code, path, message)

    def _source_evidence_texts(self, prompt_payload: dict[str, Any]) -> list[str]:
        texts: list[str] = []
        for item in prompt_payload.get("source_cover_items", []) if isinstance(prompt_payload.get("source_cover_items"), list) else []:
            if isinstance(item, dict) and item.get("text"):
                texts.append(str(item.get("text")))
        source_pages = (((prompt_payload.get("vision_evidence") or {}).get("source") or {}).get("pages") if isinstance(prompt_payload.get("vision_evidence"), dict) else [])
        for page in source_pages if isinstance(source_pages, list) else []:
            if isinstance(page, dict) and page.get("text"):
                texts.append(str(page.get("text")))
        return texts

    def _value_in_source_evidence(self, value: str, evidence_texts: list[str]) -> bool:
        if not evidence_texts:
            return True
        compact_value = self._compact(value)
        if not compact_value:
            return False
        for text in evidence_texts:
            compact_text = self._compact(text)
            if compact_value in compact_text:
                return True
        return False

    def _looks_like_combined_cover_blob(self, value: str) -> bool:
        compact = self._compact(value)
        markers = ["学院", "专业", "班级", "学号", "学生姓名", "指导教师", "完成日期", "毕业论文", "毕业设计"]
        separated_markers = [r"学\s*院", r"专\s*业", r"班\s*级", r"学\s*号", r"学生姓名", r"学\s*生\s*姓\s*名", r"指导教师", r"指\s*导\s*教\s*师"]
        marker_count = sum(1 for marker in markers if marker in value)
        marker_count += sum(1 for pattern in separated_markers if re.search(pattern, value))
        if len(compact) > 70 and marker_count >= 3:
            return True
        if len(compact) > 120 and marker_count >= 2:
            return True
        if len(compact) > 140:
            return True
        return False

    def _compact(self, value: str) -> str:
        return re.sub(r"\s+", "", str(value or ""))

    def _mapping_with_note(self, mapping: dict[str, Any], note: str) -> dict[str, Any]:
        result = dict(mapping)
        notes = list(result.get("notes") or []) if isinstance(result.get("notes"), list) else []
        notes.append(note)
        result["notes"] = [str(item) for item in notes]
        return result

    def _front_items(self, raw: dict[str, Any], limit: int) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for item in raw.get("items", []) if isinstance(raw.get("items"), list) else []:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            role = str(item.get("role_hint") or "")
            if role == "cn_abstract_title" or text.replace(" ", "") in {"摘要", "Abstract", "目录"}:
                break
            if text:
                items.append({
                    "type": item.get("type"),
                    "body_index": item.get("body_index"),
                    "text": text[:1000],
                    "style_name": item.get("style_name"),
                    "role_hint": item.get("role_hint"),
                })
            if len(items) >= limit:
                break
        return items

    def _page_evidence(self, extract: Any, max_pages: int) -> dict[str, Any]:
        pdf_payload = ((extract.artifacts or {}).get("pdf") or {}).get("page_text") or {}
        pages = []
        for page in pdf_payload.get("pages", []) if isinstance(pdf_payload.get("pages"), list) else []:
            if isinstance(page, dict):
                pages.append({
                    "page": page.get("page"),
                    "text": str(page.get("text") or "")[:2000],
                    "image": page.get("image"),
                })
            if len(pages) >= max_pages:
                break
        return {
            "available": bool(pages),
            "provider": pdf_payload.get("provider"),
            "page_count": (pdf_payload.get("summary") or {}).get("page_count", len(pages)),
            "pages": pages,
        }

    def _read_json(self, path: Any) -> dict[str, Any]:
        if not path:
            return {}
        p = Path(str(path))
        if not p.is_file():
            return {}
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _result(
        self,
        *,
        status: str,
        mode: str,
        mapping_source: str,
        output_path: Path | None,
        prompt_path: Path | None,
        response_path: Path | None,
        ai_status: str,
        fallback_used: bool,
        summary: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "schema_version": PHASE111_COVER_MAPPING_AI_RESULT_SCHEMA_VERSION,
            "status": status,
            "mode": mode,
            "mapping_source": mapping_source,
            "output_json": str(output_path) if output_path else None,
            "prompt_json": str(prompt_path) if prompt_path else None,
            "response_json": str(response_path) if response_path else None,
            "ai_status": ai_status,
            "fallback_used": fallback_used,
            "summary": summary,
        }
