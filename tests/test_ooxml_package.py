from pathlib import Path
import subprocess
from zipfile import ZipFile

from tests.fixtures.docx_factory import create_minimal_docx
from tools.core.ooxml_package import OoxmlPackage


def test_ooxml_package_round_trip(tmp_path: Path):
    source = create_minimal_docx(tmp_path / "source.docx", "Round trip test")
    unpacked = tmp_path / "unpacked"
    output = tmp_path / "output.docx"

    package = OoxmlPackage()
    unpack_result, pack_result, validation = package.round_trip(
        source,
        unpacked,
        output,
        validate_output=True,
    )

    assert unpack_result.ok
    assert pack_result.ok
    assert output.exists()
    assert (unpacked / "word" / "document.xml").exists()
    assert validation is not None
    assert validation.ok, validation.stdout + validation.stderr
    with ZipFile(output) as zf:
        assert "word/document.xml" in zf.namelist()


def test_ooxml_package_rejects_missing_file(tmp_path: Path):
    package = OoxmlPackage()
    try:
        package.unpack(tmp_path / "missing.docx", tmp_path / "out")
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("Expected FileNotFoundError")


def test_ooxml_package_validate_passes_absolute_paths_to_subprocess(tmp_path: Path, monkeypatch):
    source = create_minimal_docx(tmp_path / "source.docx", "Validate path test")
    original = create_minimal_docx(tmp_path / "original.docx", "Original")
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["cwd"] = kwargs.get("cwd")
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    monkeypatch.setattr("tools.core.ooxml_package.subprocess.run", fake_run)

    result = OoxmlPackage().validate(source, original_docx=original)

    assert result.ok is True
    command = captured["command"]
    assert isinstance(command, list)
    assert Path(command[2]).is_absolute()
    assert Path(command[4]).is_absolute()


def test_docx_tool_core_properties_schema_uses_local_dublin_core_imports():
    schema = Path("docx_tool/scripts/office/schemas/ecma/fouth-edition/opc-coreProperties.xsd")
    text = schema.read_text(encoding="utf-8")
    assert 'schemaLocation="dc.xsd"' in text
    assert 'schemaLocation="dcterms.xsd"' in text
    assert "http://dublincore.org/schemas/" not in text
    assert schema.with_name("dc.xsd").is_file()
    assert schema.with_name("dcterms.xsd").is_file()
