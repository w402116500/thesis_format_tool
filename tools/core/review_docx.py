"""Generate a user-facing review DOCX with Word comments.

The implementation writes a separate `review.docx` artifact and never modifies
the original thesis or formatted output in place. Comments are bound to the
same paragraph positions used by `position_id`, so report/review locations stay
traceable.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from tools.core.format_applier import ApplyResult
from tools.core.format_verifier import VerificationReport
from tools.core.ooxml_package import OoxmlPackage
from tools.core.patch_builder import PatchSet
from tools.core.position_indexer import DocumentPositionIndex
from tools.core.template_profile import NS, W_NS, _read_xml

COMMENT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
W15_NS = "http://schemas.microsoft.com/office/word/2012/wordml"
W16CID_NS = "http://schemas.microsoft.com/office/word/2016/wordml/cid"
W16CEX_NS = "http://schemas.microsoft.com/office/word/2018/wordml/cex"
PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

ET.register_namespace("w", W_NS)
ET.register_namespace("w14", W14_NS)
ET.register_namespace("w15", W15_NS)
ET.register_namespace("w16cid", W16CID_NS)
ET.register_namespace("w16cex", W16CEX_NS)


@dataclass(frozen=True)
class ReviewComment:
    comment_id: int
    position_id: str
    paragraph_index: int
    text: str
    reason: str
    action_id: str | None = None


@dataclass(frozen=True)
class ReviewDocxResult:
    schema_version: int
    input_docx: str
    output_docx: str
    comments: list[ReviewComment] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["comments"] = [asdict(comment) for comment in self.comments]
        return data

    def write_json(self, path: str | Path) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return output


class ReviewDocxGenerator:
    def generate(
        self,
        *,
        source_docx: str | Path,
        output_docx: str | Path,
        position_index: DocumentPositionIndex,
        patch_set: PatchSet,
        apply_result: ApplyResult,
        report: VerificationReport,
        result_json: str | Path | None = None,
        validate_output: bool = False,
    ) -> ReviewDocxResult:
        source_path = Path(source_docx)
        output_path = Path(output_docx)
        if not source_path.is_file():
            raise FileNotFoundError(f"Review source DOCX not found: {source_path}")
        if source_path.resolve() == output_path.resolve():
            raise ValueError("ReviewDocxGenerator must not overwrite the source DOCX")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        comments = _build_comments(position_index, patch_set, apply_result, report)

        if comments:
            with tempfile.TemporaryDirectory() as tmp:
                unpacked = Path(tmp) / "unpacked"
                OoxmlPackage().unpack(source_path, unpacked)
                _write_comments(unpacked, comments)
                OoxmlPackage().pack(unpacked, output_path, original_docx=source_path, validate=validate_output)
        else:
            shutil.copy2(source_path, output_path)

        result = ReviewDocxResult(
            schema_version=1,
            input_docx=str(source_path),
            output_docx=str(output_path),
            comments=comments,
            summary={"comment_count": len(comments)},
        )
        if result_json:
            result.write_json(result_json)
        return result


def _build_comments(
    position_index: DocumentPositionIndex,
    patch_set: PatchSet,
    apply_result: ApplyResult,
    report: VerificationReport,
) -> list[ReviewComment]:
    position_map = {position.position_id: position for position in position_index.positions}
    applied = {result.action_id: result for result in apply_result.patch_results if result.status == "applied"}
    comments: list[ReviewComment] = []
    seen: set[tuple[str, str]] = set()

    for patch in patch_set.patches:
        if patch.action_id not in applied:
            continue
        position = position_map.get(patch.position_id)
        if position is None or position.paragraph_index is None:
            continue
        before_style = patch.before.get("style_id")
        after_style = patch.after.get("style_id")
        text = f"{_position_trace_label(position)}。已按格式规则修订：{patch.reason}"
        if before_style != after_style:
            text += f"（样式 {before_style or '无'} → {after_style or '无'}）"
        key = (patch.position_id, text)
        if key not in seen:
            seen.add(key)
            comments.append(
                ReviewComment(
                    comment_id=len(comments),
                    position_id=patch.position_id,
                    paragraph_index=position.paragraph_index,
                    text=text,
                    reason=patch.reason,
                    action_id=patch.action_id,
                )
            )

    for issue in report.issues:
        if not issue.position_id:
            continue
        position = position_map.get(issue.position_id)
        if position is None or position.paragraph_index is None:
            continue
        text = f"{_position_trace_label(position)}。{issue.severity}：{issue.message}"
        key = (issue.position_id, text)
        if key in seen:
            continue
        seen.add(key)
        comments.append(
            ReviewComment(
                comment_id=len(comments),
                position_id=issue.position_id,
                paragraph_index=position.paragraph_index,
                text=text,
                reason=issue.code,
                action_id=issue.action_id,
            )
        )
    return comments


def _position_trace_label(position: Any) -> str:
    position_id = str(getattr(position, "position_id"))
    label = str(getattr(position, "user_location_label", "") or "").strip()
    if label and label != position_id:
        return f"位置：{label}（编号 {position_id}）"
    return f"位置编号：{position_id}"


def _write_comments(unpacked_dir: Path, comments: list[ReviewComment]) -> None:
    word_dir = unpacked_dir / "word"
    document_path = word_dir / "document.xml"
    if not document_path.is_file():
        raise FileNotFoundError(f"Missing document.xml in {unpacked_dir}")
    document_root = ET.fromstring(document_path.read_bytes())
    paragraph_map = _paragraph_map(document_root)
    for comment in comments:
        paragraph = paragraph_map.get(comment.paragraph_index)
        if paragraph is None:
            continue
        _insert_comment_marker(paragraph, comment.comment_id)
    ET.ElementTree(document_root).write(document_path, encoding="utf-8", xml_declaration=True)
    _write_comments_part(word_dir, comments)
    _ensure_relationships(unpacked_dir)
    _ensure_content_types(unpacked_dir)


def _paragraph_map(root: ET.Element) -> dict[int, ET.Element]:
    body = root.find("w:body", NS)
    if body is None:
        return {}
    mapping: dict[int, ET.Element] = {}
    non_empty_index = 0
    for paragraph in body.findall("w:p", NS):
        if _paragraph_text(paragraph).strip():
            mapping[non_empty_index] = paragraph
            non_empty_index += 1
    return mapping


def _paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        if node.tag == _qn("t") and node.text:
            parts.append(node.text)
        elif node.tag == _qn("tab"):
            parts.append("\t")
        elif node.tag == _qn("br"):
            parts.append("\n")
    return "".join(parts).strip()


def _insert_comment_marker(paragraph: ET.Element, comment_id: int) -> None:
    runs = [child for child in list(paragraph) if child.tag == _qn("r")]
    if not runs:
        return
    first_run = runs[0]
    last_run = runs[-1]
    start = ET.Element(_qn("commentRangeStart"))
    start.set(_qn("id"), str(comment_id))
    end = ET.Element(_qn("commentRangeEnd"))
    end.set(_qn("id"), str(comment_id))
    ref_run = ET.Element(_qn("r"))
    r_pr = ET.SubElement(ref_run, _qn("rPr"))
    r_style = ET.SubElement(r_pr, _qn("rStyle"))
    r_style.set(_qn("val"), "CommentReference")
    comment_ref = ET.SubElement(ref_run, _qn("commentReference"))
    comment_ref.set(_qn("id"), str(comment_id))

    children = list(paragraph)
    paragraph.insert(children.index(first_run), start)
    children = list(paragraph)
    paragraph.insert(children.index(last_run) + 1, end)
    children = list(paragraph)
    paragraph.insert(children.index(end) + 1, ref_run)


def _write_comments_part(word_dir: Path, comments: list[ReviewComment]) -> None:
    root = ET.Element(
        _qn("comments"),
        {
            f"xmlns:w14": W14_NS,
            f"xmlns:w15": W15_NS,
        },
    )
    for comment in comments:
        c = ET.SubElement(root, _qn("comment"))
        c.set(_qn("id"), str(comment.comment_id))
        c.set(_qn("author"), "Thesis Format Tool")
        c.set(_qn("initials"), "TFT")
        p = ET.SubElement(c, _qn("p"))
        r_ref = ET.SubElement(p, _qn("r"))
        r_ref_pr = ET.SubElement(r_ref, _qn("rPr"))
        r_ref_style = ET.SubElement(r_ref_pr, _qn("rStyle"))
        r_ref_style.set(_qn("val"), "CommentReference")
        ET.SubElement(r_ref, _qn("annotationRef"))
        r = ET.SubElement(p, _qn("r"))
        t = ET.SubElement(r, _qn("t"))
        t.text = comment.text
    ET.ElementTree(root).write(word_dir / "comments.xml", encoding="utf-8", xml_declaration=True)


def _ensure_relationships(unpacked_dir: Path) -> None:
    rels_path = unpacked_dir / "word" / "_rels" / "document.xml.rels"
    rels_path.parent.mkdir(parents=True, exist_ok=True)
    if rels_path.exists():
        root = ET.fromstring(rels_path.read_bytes())
    else:
        root = ET.Element(f"{{{PACKAGE_REL_NS}}}Relationships")
    if not any(rel.attrib.get("Target") == "comments.xml" for rel in root):
        next_rid = _next_rid(root)
        rel = ET.SubElement(root, f"{{{PACKAGE_REL_NS}}}Relationship")
        rel.set("Id", f"rId{next_rid}")
        rel.set("Type", COMMENT_NS)
        rel.set("Target", "comments.xml")
    ET.ElementTree(root).write(rels_path, encoding="utf-8", xml_declaration=True)


def _ensure_content_types(unpacked_dir: Path) -> None:
    ct_path = unpacked_dir / "[Content_Types].xml"
    root = ET.fromstring(ct_path.read_bytes())
    part_name = "/word/comments.xml"
    if not any(node.attrib.get("PartName") == part_name for node in root):
        override = ET.SubElement(root, f"{{{CONTENT_TYPES_NS}}}Override")
        override.set("PartName", part_name)
        override.set("ContentType", "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml")
    ET.ElementTree(root).write(ct_path, encoding="utf-8", xml_declaration=True)


def _next_rid(root: ET.Element) -> int:
    max_rid = 0
    for rel in root:
        rid = rel.attrib.get("Id", "")
        if rid.startswith("rId"):
            try:
                max_rid = max(max_rid, int(rid[3:]))
            except ValueError:
                pass
    return max_rid + 1


def _qn(local: str) -> str:
    return f"{{{W_NS}}}{local}"
