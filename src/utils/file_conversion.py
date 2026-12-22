from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Iterable, List, Set, Tuple

from loguru import logger

from src.utils import office_fonts

# Common Office-style formats that LibreOffice can convert to PDF.
CONVERTIBLE_OFFICE_EXTENSIONS: Set[str] = {
    ".doc",
    ".docx",
    ".docm",
    ".dot",
    ".dotx",
    ".ppt",
    ".pptx",
    ".pptm",
    ".pps",
    ".ppsx",
    ".pot",
    ".potx",
    ".odp",
    ".odt",
    ".xls",
    ".xlsx",
    ".xlsm",
    ".xlt",
    ".xltx",
}

_LIBREOFFICE_BINARIES: Tuple[str, ...] = ("libreoffice", "soffice")


def _normalize_extension(ext: str) -> str:
    ext = (ext or "").strip().lower()
    if not ext:
        return ""
    if not ext.startswith("."):
        ext = f".{ext}"
    return ext


def format_extension_list(extensions: Iterable[str]) -> str:
    """Return a comma-separated, sorted string of extensions."""
    normalized = {_normalize_extension(ext) for ext in extensions if ext}
    return ", ".join(sorted(normalized))


def _find_libreoffice_executable() -> str | None:
    for candidate in _LIBREOFFICE_BINARIES:
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def convert_office_document_to_pdf(input_path: str) -> Tuple[str, List[str]]:
    """
    Convert an Office document to PDF using LibreOffice.

    Returns a tuple of (converted_pdf_path, extra_cleanup_paths).
    """
    libreoffice = _find_libreoffice_executable()
    if not libreoffice:
        raise RuntimeError(
            "LibreOffice executable not found in PATH. Install LibreOffice or expose 'soffice' "
            "to enable automatic Office-to-PDF conversion."
        )

    src = Path(input_path)
    if not src.exists():
        raise RuntimeError(f"Source file for conversion not found: {input_path}")

    timeout_seconds = int(os.getenv("MINERU_OFFICE_CONVERT_TIMEOUT_SECONDS", "180"))
    deadline = time.monotonic() + timeout_seconds

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise RuntimeError("LibreOffice conversion timed out")
        return seconds

    with tempfile.TemporaryDirectory(prefix="mineru-office-") as directory:
        work = Path(directory)
        expected = office_fonts.embedded_text_counts(src)
        pdf = _convert_once(libreoffice, src, work / "original", remaining())
        if expected:
            coverage = office_fonts.pdf_coverage(pdf, expected, remaining())
            if coverage < office_fonts.MIN_COVERAGE:
                logger.warning(
                    "DOCX Han coverage {:.1%}, retrying without embedded fonts", coverage
                )
                retry = work / ("fallback" + src.suffix)
                office_fonts.copy_without_font_references(src, retry)
                pdf = _convert_once(libreoffice, retry, work / "retry", remaining())
                coverage = office_fonts.pdf_coverage(pdf, expected, remaining())
                if coverage < office_fonts.MIN_COVERAGE:
                    raise RuntimeError(
                        f"DOCX Han coverage after font retry too low ({coverage:.1%})"
                    )
                logger.info("DOCX Han coverage after font retry {:.1%}", coverage)

        fd, final_path = tempfile.mkstemp(prefix="mineru-office-", suffix=".pdf")
        os.close(fd)
        try:
            os.replace(pdf, final_path)
        except OSError:
            Path(final_path).unlink(missing_ok=True)
            raise
        return final_path, [final_path]


def _convert_once(
    libreoffice: str, src: Path, tmp_output_dir: Path, timeout_seconds: float
) -> Path:
    tmp_output_dir.mkdir()
    profile_dir = tmp_output_dir / "profile"
    env = os.environ.copy()
    if office_fonts.FONT_CONFIG.is_file():
        env.setdefault("FONTCONFIG_FILE", str(office_fonts.FONT_CONFIG))

    cmd = [
        libreoffice,
        "--headless",
        "--nologo",
        "--nofirststartwizard",
        "--norestore",
        "--nolockcheck",
        f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(tmp_output_dir),
        str(src),
    ]

    proc = subprocess.Popen(
        cmd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )

    try:
        proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise RuntimeError("LibreOffice conversion timed out") from None

    if proc.returncode != 0:
        raise RuntimeError(f"LibreOffice conversion failed with exit code {proc.returncode}")
    converted_pdf = tmp_output_dir / f"{src.stem}.pdf"
    if not converted_pdf.is_file():
        raise RuntimeError("LibreOffice conversion did not produce the expected PDF output file.")
    return converted_pdf


def maybe_convert_office_to_pdf(input_path: str, extension: str) -> Tuple[str, List[str]]:
    """
    Convert the given file to PDF if it is an Office document.

    Returns (path_to_use, extra_cleanup_paths list).
    """
    normalized_ext = _normalize_extension(extension)
    if normalized_ext not in CONVERTIBLE_OFFICE_EXTENSIONS:
        return input_path, []
    return convert_office_document_to_pdf(input_path)


def maybe_convert_to_pdf(input_path: str, extension: str) -> Tuple[str, List[str]]:
    """
    Convert supported Office documents to PDF, leaving other formats untouched.

    Returns (path_to_use, extra_cleanup_paths list).
    """
    normalized_ext = _normalize_extension(extension)
    if normalized_ext in CONVERTIBLE_OFFICE_EXTENSIONS:
        return convert_office_document_to_pdf(input_path)
    return input_path, []


__all__ = [
    "CONVERTIBLE_OFFICE_EXTENSIONS",
    "convert_office_document_to_pdf",
    "format_extension_list",
    "maybe_convert_office_to_pdf",
    "maybe_convert_to_pdf",
]
