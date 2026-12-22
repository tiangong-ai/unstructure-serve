"""Check Chinese text retention for DOCX files carrying embedded fonts."""

from collections import Counter
from pathlib import Path
import re
import shutil
import subprocess
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from lxml import etree

FONT_CONFIG = Path(__file__).resolve().parents[2] / "deploy" / "office-fonts.conf"
_FONT_TABLE = "word/fontTable.xml"
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_EMBED = {_WORD + "embed" + style for style in ("Regular", "Bold", "Italic", "BoldItalic")}
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_MIN_HAN = 128
MIN_COVERAGE = 0.85


def _xml(package, name):
    info = package.getinfo(name)
    if info.file_size > 32 * 1024 * 1024:
        raise RuntimeError("DOCX XML exceeds the font check size limit")
    return etree.fromstring(
        package.read(info), parser=etree.XMLParser(resolve_entities=False, no_network=True)
    )


def embedded_text_counts(src: Path) -> Counter:
    """Avoid parsing document.xml unless this package really embeds fonts."""
    if src.suffix.lower() not in {".docx", ".docm"}:
        return Counter()
    try:
        with ZipFile(src) as package:
            if _FONT_TABLE not in package.namelist():
                return Counter()
            if not any(node.tag in _EMBED for node in _xml(package, _FONT_TABLE).iter()):
                return Counter()
            doc = _xml(package, "word/document.xml")
    except (BadZipFile, KeyError, etree.XMLSyntaxError):
        # Let LibreOffice handle non-ZIP (including encrypted) and malformed input.
        return Counter()
    counts = Counter()
    for node in doc.iter(_WORD + "t"):
        counts.update(_HAN.findall(node.text or ""))
    return counts if counts.total() >= _MIN_HAN else Counter()


def pdf_coverage(pdf: Path, expected: Counter, timeout: float) -> float:
    # Compare multiplicities so repeated headers cannot hide missing paragraphs.
    result = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", str(pdf), "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=timeout,
    )
    actual = Counter(_HAN.findall(result.stdout.decode("utf-8", errors="replace")))
    return (expected & actual).total() / expected.total()


def copy_without_font_references(src: Path, dest: Path) -> None:
    """Retain document content, styles, media and parts. Never extract ZIP paths."""
    with ZipFile(src) as package, ZipFile(dest, "x", compression=ZIP_DEFLATED) as out:
        if sum(item.file_size for item in package.infolist()) > 512 * 1024 * 1024:
            raise RuntimeError("DOCX exceeds the font retry size limit")
        for item in package.infolist():
            if item.filename == _FONT_TABLE:
                root = _xml(package, _FONT_TABLE)
                for node in list(root.iter()):
                    if node.tag in _EMBED:
                        node.getparent().remove(node)
                out.writestr(
                    _FONT_TABLE, etree.tostring(root, encoding="UTF-8", xml_declaration=True)
                )
            else:
                with package.open(item) as reader, out.open(item.filename, "w") as writer:
                    shutil.copyfileobj(reader, writer, length=1024 * 1024)
