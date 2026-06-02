"""LibreOffice UNO DOCX-to-PDF export helper.

This script is executed by LibreOffice's bundled Python so the ``uno`` module
is available.  It connects to a short-lived headless soffice listener, refreshes
document indexes/text fields in memory, exports PDF, and closes the document
without storing changes back into the source DOCX.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import uno  # type: ignore[import-untyped]
from com.sun.star.beans import PropertyValue  # type: ignore[import-untyped]


RESULT_MARKER = "LIBREOFFICE_PDF_EXPORT_RESULT "


def _prop(name: str, value: Any) -> PropertyValue:
    prop = PropertyValue()
    prop.Name = name
    prop.Value = value
    return prop


def _file_url(path: Path) -> str:
    return uno.systemPathToFileUrl(str(path))


def _emit(payload: dict[str, Any]) -> None:
    print(RESULT_MARKER + json.dumps(payload, ensure_ascii=False), flush=True)


def _connect(port: int, *, timeout_seconds: float = 30.0) -> Any:
    local_context = uno.getComponentContext()
    resolver = local_context.ServiceManager.createInstanceWithContext(
        "com.sun.star.bridge.UnoUrlResolver",
        local_context,
    )
    uno_url = f"uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext"
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return resolver.resolve(uno_url)
        except Exception as exc:  # pragma: no cover - depends on local UNO bridge timing
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(f"LibreOffice UNO listener unavailable: {last_error}")


def _refresh_document(doc: Any) -> dict[str, int | bool]:
    indexes_updated = 0
    fields_refreshed = False
    calculated = False
    try:
        indexes = doc.getDocumentIndexes()
        for index in range(indexes.getCount()):
            indexes.getByIndex(index).update()
            indexes_updated += 1
    except Exception:
        indexes_updated = 0
    try:
        doc.getTextFields().refresh()
        fields_refreshed = True
    except Exception:
        fields_refreshed = False
    try:
        doc.calculateAll()
        calculated = True
    except Exception:
        calculated = False
    return {
        "indexes_updated": indexes_updated,
        "fields_refreshed": fields_refreshed,
        "calculated": calculated,
    }


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        _emit({"ok": False, "error_type": "BAD_ARGUMENTS", "error": "expected DOCX PDF PORT"})
        return 2
    docx_path = Path(argv[1]).resolve()
    pdf_path = Path(argv[2]).resolve()
    port = int(argv[3])
    doc = None
    try:
        if not docx_path.is_file():
            raise FileNotFoundError(f"DOCX not found: {docx_path}")
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        remote_context = _connect(port)
        desktop = remote_context.ServiceManager.createInstanceWithContext(
            "com.sun.star.frame.Desktop",
            remote_context,
        )
        doc = desktop.loadComponentFromURL(
            _file_url(docx_path),
            "_blank",
            0,
            (
                _prop("Hidden", True),
                _prop("ReadOnly", True),
                _prop("UpdateDocMode", 4),
            ),
        )
        if doc is None:
            raise RuntimeError("LibreOffice returned no document")
        refresh_summary = _refresh_document(doc)
        doc.storeToURL(
            _file_url(pdf_path),
            (
                _prop("FilterName", "writer_pdf_Export"),
                _prop("Overwrite", True),
            ),
        )
        _emit({"ok": True, "pdf_path": str(pdf_path), **refresh_summary})
        return 0
    except Exception as exc:
        _emit({"ok": False, "error_type": exc.__class__.__name__, "error": str(exc)[:500]})
        return 1
    finally:
        if doc is not None:
            try:
                doc.close(True)
            except Exception:
                try:
                    doc.dispose()
                except Exception:
                    pass


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
