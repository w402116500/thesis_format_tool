# PyInstaller spec for Thesis Format Tool desktop client.
# Build with: pyinstaller tools/packaging/thesis_format_tool.spec --clean --noconfirm

from __future__ import annotations

from pathlib import Path

ROOT = Path.cwd()

block_cipher = None

a = Analysis(
    [str(ROOT / "client" / "desktop" / "__main__.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / "docx_tool"), "docx_tool"),
        (str(ROOT / "tools" / "windows" / "word_refresh_fields.ps1"), "tools/windows"),
        (str(ROOT / "tools" / "windows" / "word_export_pdf.ps1"), "tools/windows"),
        (str(ROOT / "tools" / "db" / "schema.sql"), "tools/db"),
        (str(ROOT / "tools" / "db" / "migrations"), "tools/db/migrations"),
        (str(ROOT / ".env.example"), "."),
        (str(ROOT / "README.md"), "."),
        (str(ROOT / "PLANNING.md"), "."),
    ],
    hiddenimports=[
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "openai",
        "langgraph",
        "langgraph.checkpoint.sqlite",
        "langchain",
        "langchain_core",
        "langchain_community",
        "docx2pdf",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tests", ".venv"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ThesisFormatTool",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="ThesisFormatTool",
)
