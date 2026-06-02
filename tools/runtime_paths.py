"""Runtime path helpers for source and packaged desktop execution."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def project_root() -> Path:
    """Return the project/resource root for source or PyInstaller builds."""

    override = os.environ.get("THESIS_FORMAT_TOOL_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        # PyInstaller one-folder builds expose bundled data under _MEIPASS.
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parents[1]


def user_data_dir() -> Path:
    """Return a writable per-user data directory for packaged desktop runs."""

    override = os.environ.get("THESIS_FORMAT_TOOL_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "ThesisFormatTool" / "data"
    return project_root() / "data"


PROJECT_ROOT = project_root()
DATA_DIR = user_data_dir()
