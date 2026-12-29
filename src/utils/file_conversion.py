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
from src.utils.file_validation import InvalidInputError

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

# Image formats normalized to 96-DPI PDF pages before MinerU parsing so
# dense web/table screenshots are not shrunk at MinerU's internal 200-DPI default.
CONVERTIBLE_IMAGE_EXTENSIONS: Set[str] = {
    ".png",
    ".jpeg",
    ".jpg",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
}

DEFAULT_IMAGE_PDF_DPI = 96.0
# Cap generated PDF page edge at A2 height (1684 pt, ~2x A4) so very high-res
# scans do not produce oversized render canvases while screenshots stay at 96 DPI.
MAX_IMAGE_PDF_EDGE_PT = 1684.0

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


def _image_pdf_dpi(width: int, height: int) -> float:
    max_edge = max(1, width, height)
    min_dpi_for_cap = (max_edge * 72.0) / MAX_IMAGE_PDF_EDGE_PT
    return max(DEFAULT_IMAGE_PDF_DPI, min_dpi_for_cap)


def _prepare_image_frame(frame):
    from PIL import Image, ImageOps

    transposed = ImageOps.exif_transpose(frame) or frame
    if transposed.mode == "P" and "transparency" in transposed.info:
        transposed = transposed.convert("RGBA")
    if transposed.mode in {"RGBA", "LA", "RGBa"}:
        rgba = transposed.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if transposed.mode != "RGB":
        return transposed.convert("RGB")
    return transposed.copy()


def convert_image_to_pdf(input_path: str) -> Tuple[str, List[str]]:
    """Convert a single- or multi-frame image into a readable PDF for MinerU.

    Returns a tuple of (converted_pdf_path, extra_cleanup_paths).
    """
    from PIL import Image, ImageSequence, UnidentifiedImageError

    src = Path(input_path)
    if not src.exists():
        raise RuntimeError(f"Source file for conversion not found: {input_path}")

    frames = []
    try:
        with Image.open(src) as image:
            for frame in ImageSequence.Iterator(image):
                frames.append(_prepare_image_frame(frame))
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise InvalidInputError(
            f"Invalid or corrupted image file for '{src.suffix.lower() or 'image'}'."
        ) from exc

    if not frames:
        raise InvalidInputError("Image file contains no decodable frames.")

    resolution = _image_pdf_dpi(
        max(frame.width for frame in frames),
        max(frame.height for frame in frames),
    )
    fd, final_path = tempfile.mkstemp(prefix="mineru-image-", suffix=".pdf")
    os.close(fd)
    try:
        save_kwargs = {
            "format": "PDF",
            "resolution": resolution,
            "quality": 95,
            "subsampling": 0,
        }
        if len(frames) > 1:
            save_kwargs["save_all"] = True
            save_kwargs["append_images"] = frames[1:]
        frames[0].save(final_path, **save_kwargs)
        return final_path, [final_path]
    except Exception:
        Path(final_path).unlink(missing_ok=True)
        raise
    finally:
        for frame in frames:
            frame.close()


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
    Convert supported Office documents and images to PDF, leaving PDFs untouched.

    Returns (path_to_use, extra_cleanup_paths list).
    """
    normalized_ext = _normalize_extension(extension)
    if normalized_ext in CONVERTIBLE_OFFICE_EXTENSIONS:
        return convert_office_document_to_pdf(input_path)
    if normalized_ext in CONVERTIBLE_IMAGE_EXTENSIONS:
        return convert_image_to_pdf(input_path)
    return input_path, []


__all__ = [
    "CONVERTIBLE_IMAGE_EXTENSIONS",
    "CONVERTIBLE_OFFICE_EXTENSIONS",
    "DEFAULT_IMAGE_PDF_DPI",
    "MAX_IMAGE_PDF_EDGE_PT",
    "convert_image_to_pdf",
    "convert_office_document_to_pdf",
    "format_extension_list",
    "maybe_convert_office_to_pdf",
    "maybe_convert_to_pdf",
]
