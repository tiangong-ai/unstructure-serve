import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.utils import file_conversion, office_fonts


def test_format_extension_list_normalizes_and_sorts():
    result = file_conversion.format_extension_list([".Doc", "pptx", "md", None, ""])
    assert result == ".doc, .md, .pptx"


def test_maybe_convert_office_to_pdf_skips_non_office():
    original = "/tmp/sample.txt"
    path, cleanup = file_conversion.maybe_convert_office_to_pdf(original, ".txt")
    assert path == original
    assert cleanup == []


def test_maybe_convert_office_to_pdf_calls_converter(monkeypatch):
    def fake_convert(path):
        assert path == "/tmp/sample.docx"
        return "/tmp/sample.pdf", ["/tmp/sample.pdf"]

    monkeypatch.setattr(
        file_conversion,
        "convert_office_document_to_pdf",
        fake_convert,
    )

    path, cleanup = file_conversion.maybe_convert_office_to_pdf("/tmp/sample.docx", ".docx")
    assert path.endswith(".pdf")
    assert cleanup == [path]


def test_maybe_convert_to_pdf_delegates_for_office(monkeypatch):
    def fake_convert(path):
        return "/tmp/converted.pdf", ["/tmp/converted.pdf"]

    monkeypatch.setattr(file_conversion, "convert_office_document_to_pdf", fake_convert)
    path, cleanup = file_conversion.maybe_convert_to_pdf("/tmp/sample.pptx", ".pptx")
    assert path == "/tmp/converted.pdf"
    assert cleanup == ["/tmp/converted.pdf"]


def test_convert_office_document_to_pdf_fails_without_libreoffice(monkeypatch):
    monkeypatch.setattr(file_conversion, "_find_libreoffice_executable", lambda: None)

    with pytest.raises(RuntimeError) as excinfo:
        file_conversion.convert_office_document_to_pdf("/tmp/missing.docx")

    assert "LibreOffice executable not found" in str(excinfo.value)


def _docx(path, text, embedded=True):
    from zipfile import ZipFile

    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    refs = "<w:embedRegular/><w:embedBoldItalic/>" if embedded else ""
    with ZipFile(path, "w") as package:
        package.writestr(
            "word/fontTable.xml",
            f'<w:fonts xmlns:w="{ns}"><w:font w:name="test">{refs}</w:font></w:fonts>',
        )
        package.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{ns}"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>',
        )
        package.writestr("word/media/image1.png", b"unchanged")


@pytest.mark.parametrize(
    "embedded,text", [(False, "文" * 200), (True, "短文"), (True, "abc" * 200)]
)
def test_skip_unaffected_documents(tmp_path, embedded, text):
    src = tmp_path / "test.docx"
    _docx(src, text, embedded)
    assert not office_fonts.embedded_text_counts(src)


@pytest.mark.parametrize("second", [True, False])
def test_font_retry_is_private_and_checked(tmp_path, monkeypatch, second):
    from zipfile import ZipFile

    src = tmp_path / "sample.DOCX"
    _docx(src, "正文" * 100)
    original = src.read_bytes()
    attempts = []

    def convert(binary, path, output, timeout):
        output.mkdir()
        attempts.append((path, output, timeout))
        if path != src:
            with ZipFile(path) as retry, ZipFile(src) as before:
                for name in ["word/document.xml", "word/media/image1.png"]:
                    assert retry.read(name) == before.read(name)
                assert b"embed" not in retry.read("word/fontTable.xml")
                assert b"test" in retry.read("word/fontTable.xml")
        target = output / "out.pdf"
        target.write_bytes(b"original" if path == src else b"fallback")
        return target

    def extract(cmd, **kwargs):
        assert cmd[0] == "pdftotext" and kwargs["timeout"] > 0
        # A repeated character must not count for missing characters.
        result = "正文" * 100 if second and len(attempts) == 2 else "文" * 300
        return subprocess.CompletedProcess(cmd, 0, stdout=result.encode())

    monkeypatch.setattr(file_conversion, "_find_libreoffice_executable", lambda: "soffice")
    monkeypatch.setattr(file_conversion, "_convert_once", convert)
    monkeypatch.setattr(office_fonts.subprocess, "run", extract)
    if second:
        path, cleanup = file_conversion.convert_office_document_to_pdf(str(src))
        try:
            assert cleanup == [path] and Path(path).read_bytes() == b"fallback"
        finally:
            Path(path).unlink()
    else:
        with pytest.raises(RuntimeError, match="coverage after font retry too low"):
            file_conversion.convert_office_document_to_pdf(str(src))
    assert len(attempts) == 2
    assert 0 < attempts[1][2] < attempts[0][2]
    assert attempts[0][1] != attempts[1][1]
    assert all(not work.exists() for _, work, _ in attempts)
    assert not attempts[1][0].exists() and src.read_bytes() == original


def test_healthy_embedded_text_uses_original_and_process_local_fonts(tmp_path, monkeypatch):
    import os

    src = tmp_path / "good.docx"
    _docx(src, "正文" * 100)
    calls = []

    def launch(cmd, **kwargs):
        calls.append(cmd[-1])
        assert kwargs["env"]["FONTCONFIG_FILE"] == str(office_fonts.FONT_CONFIG)
        out = Path(cmd[cmd.index("--outdir") + 1])
        (out / "good.pdf").write_bytes(b"one")
        return SimpleNamespace(returncode=0, communicate=lambda timeout: (b"", b""))

    monkeypatch.delenv("FONTCONFIG_FILE", raising=False)
    monkeypatch.setattr(file_conversion, "_find_libreoffice_executable", lambda: "soffice")
    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(office_fonts, "pdf_coverage", lambda *_: 0.85)
    path, _ = file_conversion.convert_office_document_to_pdf(str(src))
    Path(path).unlink()
    assert calls == [str(src)]
    assert "FONTCONFIG_FILE" not in os.environ
