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


def test_convert_image_to_pdf_uses_96_dpi_for_table_screenshots(tmp_path):
    from PIL import Image
    import pypdfium2 as pdfium

    src = tmp_path / "table.jpg"
    Image.new("RGB", (981, 1147), (255, 255, 255)).save(src, format="JPEG", quality=92)

    pdf_path, cleanup = file_conversion.maybe_convert_to_pdf(str(src), ".jpg")
    try:
        assert cleanup == [pdf_path]
        assert pdf_path.endswith(".pdf")
        with pdfium.PdfDocument(pdf_path) as doc:
            assert len(doc) == 1
            width_pt, height_pt = doc[0].get_size()
            assert width_pt == pytest.approx(735.75, abs=0.5)
            assert height_pt == pytest.approx(860.25, abs=0.5)
    finally:
        Path(pdf_path).unlink(missing_ok=True)


def test_convert_image_to_pdf_flattens_rgba_and_preserves_multipage_tiff(tmp_path):
    from PIL import Image
    import pypdfium2 as pdfium

    png = tmp_path / "transparent.png"
    rgba = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    rgba.save(png, format="PNG")
    pdf_path, _ = file_conversion.convert_image_to_pdf(str(png))
    try:
        with pdfium.PdfDocument(pdf_path) as doc:
            assert len(doc) == 1
            rendered = doc[0].render(scale=1).to_pil().convert("RGB")
            # Transparent pixels must flatten to white, not black.
            assert rendered.getpixel((10, 10)) == (255, 255, 255)
    finally:
        Path(pdf_path).unlink(missing_ok=True)

    tiff = tmp_path / "multi.tiff"
    pages = [
        Image.new("RGB", (300, 400), (250, 250, 250)),
        Image.new("RGB", (300, 400), (240, 240, 240)),
    ]
    pages[0].save(tiff, format="TIFF", save_all=True, append_images=pages[1:])
    tiff_pdf, _ = file_conversion.maybe_convert_to_pdf(str(tiff), ".tiff")
    try:
        with pdfium.PdfDocument(tiff_pdf) as doc:
            assert len(doc) == 2
    finally:
        Path(tiff_pdf).unlink(missing_ok=True)


def test_convert_image_to_pdf_caps_oversized_scans_and_rejects_corrupted_images(tmp_path):
    from PIL import Image
    import pypdfium2 as pdfium
    from src.utils.file_validation import InvalidInputError

    big = tmp_path / "scan.png"
    Image.new("L", (4000, 6000), 255).save(big, format="PNG")
    big_pdf, _ = file_conversion.convert_image_to_pdf(str(big))
    try:
        with pdfium.PdfDocument(big_pdf) as doc:
            width_pt, height_pt = doc[0].get_size()
            assert max(width_pt, height_pt) <= file_conversion.MAX_IMAGE_PDF_EDGE_PT + 1.0
            assert width_pt == pytest.approx(1122.67, abs=2.0)
    finally:
        Path(big_pdf).unlink(missing_ok=True)

    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"\xff\xd8\xff\xe0truncated-jpeg-bytes")
    with pytest.raises(InvalidInputError, match="corrupted image"):
        file_conversion.convert_image_to_pdf(str(broken))
