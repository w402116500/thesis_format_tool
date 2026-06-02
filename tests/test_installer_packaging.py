from __future__ import annotations

from pathlib import Path


def test_inno_setup_script_declares_expected_app_and_source() -> None:
    script = Path("tools/packaging/installer/ThesisFormatTool.iss").read_text(encoding="utf-8")

    assert "AppName={#MyAppName}" in script
    assert "DefaultDirName={localappdata}\\Programs\\ThesisFormatTool" in script
    assert 'Source: "{#SourceDir}\\*"' in script
    assert "ThesisFormatTool-Setup-{#MyAppVersion}" in script
    assert "PrivilegesRequired=lowest" in script


def test_build_installer_runs_release_qa_and_supports_signing() -> None:
    script = Path("tools/packaging/build_installer.ps1").read_text(encoding="utf-8")

    assert "release_qa.py" in script
    assert "ThesisFormatTool.iss" in script
    assert "ISCC.exe" in script
    assert "sign_windows.ps1" in script
    assert "-SkipCompile" in script
    assert "-SkipSigning" in script


def test_sign_windows_uses_signtool_without_plaintext_secret_defaults() -> None:
    script = Path("tools/packaging/sign_windows.ps1").read_text(encoding="utf-8")

    assert "signtool" in script.lower()
    assert "SIGNTOOL_CERT_PASSWORD" in script
    assert "GetEnvironmentVariable" in script
    assert "/fd" in script
    assert "SHA256" in script
    assert "/tr" in script
    assert "SIGN_WINDOWS_OK" in script
