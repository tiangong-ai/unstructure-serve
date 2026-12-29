"""Lightweight magic-byte validation and input-error classification.

Uses only the Python standard library so both the lightweight cluster gateway
and execution nodes can reject mismatched or empty uploads before spooling.
"""

from __future__ import annotations

from typing import BinaryIO

HEADER_READ_BYTES = 4096

_ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
_HTML_PREFIXES = (
    b"<!doctype html",
    b"<html",
    b"<!--",
    b"<head",
    b"<body",
    b"<title",
    b"<meta",
)
_OOXML_AND_ODF_EXTENSIONS = frozenset(
    {
        ".docx",
        ".docm",
        ".dotx",
        ".pptx",
        ".pptm",
        ".ppsx",
        ".potx",
        ".xlsx",
        ".xlsm",
        ".xltx",
        ".odt",
        ".odp",
    }
)
_LEGACY_OFFICE_EXTENSIONS = frozenset({".doc", ".dot", ".ppt", ".pps", ".pot", ".xls", ".xlt"})


class InvalidInputError(ValueError):
    """Client-supplied document is empty, mismatched, corrupted, or unsupported."""


def is_invalid_input_error(exc: BaseException) -> bool:
    """Return True when an exception indicates bad client input rather than node failure."""
    if isinstance(exc, InvalidInputError):
        return True
    cls = type(exc)
    return cls.__name__ == "InvalidRequestError" and (cls.__module__ or "").startswith("mineru.")


def _normalize_extension(extension: str) -> str:
    ext = (extension or "").strip().lower()
    if ext and not ext.startswith("."):
        ext = f".{ext}"
    return ext


def _strip_bom_and_ws(header: bytes) -> bytes:
    if header.startswith(b"\xef\xbb\xbf"):
        header = header[3:]
    return header.lstrip()


def _looks_like_html(header: bytes) -> bool:
    sample = _strip_bom_and_ws(header)[:64].lower()
    return any(sample.startswith(prefix) for prefix in _HTML_PREFIXES)


def _mismatch_message(ext: str, header: bytes) -> str:
    if _looks_like_html(header):
        return f"Uploaded file content appears to be HTML, not a valid '{ext}' document."
    return f"Uploaded file content does not match the declared '{ext}' format."


def validate_file_header(header: bytes, extension: str) -> None:
    """Verify leading file bytes match the declared extension without echoing file content."""
    if not header:
        raise InvalidInputError("Uploaded file is empty.")

    ext = _normalize_extension(extension)
    if ext == ".pdf":
        # Per PDF 1.7, the %PDF- signature must appear within the first 1024 bytes.
        if b"%PDF-" not in header[:1024]:
            raise InvalidInputError(_mismatch_message(ext, header))
        return

    if ext in {".jpg", ".jpeg"}:
        if not header.startswith(b"\xff\xd8\xff"):
            raise InvalidInputError(_mismatch_message(ext, header))
        return

    if ext == ".png":
        if not header.startswith(b"\x89PNG\r\n\x1a\n"):
            raise InvalidInputError(_mismatch_message(ext, header))
        return

    if ext == ".webp":
        if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WEBP":
            raise InvalidInputError(_mismatch_message(ext, header))
        return

    if ext == ".bmp":
        if not header.startswith(b"BM"):
            raise InvalidInputError(_mismatch_message(ext, header))
        return

    if ext in {".tif", ".tiff"}:
        if header[:4] not in _TIFF_MAGIC:
            raise InvalidInputError(_mismatch_message(ext, header))
        return

    if ext in _OOXML_AND_ODF_EXTENSIONS:
        # Standard OOXML/ODF packages are ZIP archives; encrypted OOXML uses OLE2.
        if header[:4] not in _ZIP_MAGIC and not header.startswith(_OLE2_MAGIC):
            raise InvalidInputError(_mismatch_message(ext, header))
        return

    if ext in _LEGACY_OFFICE_EXTENSIONS:
        stripped = _strip_bom_and_ws(header)
        if header.startswith(_OLE2_MAGIC) or header[:4] in _ZIP_MAGIC:
            return
        if ext in {".doc", ".dot"} and (
            stripped.startswith(b"{\\rtf") or stripped.startswith(b"<?xml")
        ):
            return
        if ext in {".xls", ".xlt"} and (
            stripped.startswith(b"<?xml") or header[:2] in {b"\x09\x00", b"\x09\x02", b"\x09\x04"}
        ):
            return
        raise InvalidInputError(_mismatch_message(ext, header))


def validate_upload_header(upload, extension: str) -> None:
    """Inspect only the leading bytes of an UploadFile stream and restore its position."""
    stream: BinaryIO = upload.file
    pos = stream.tell()
    try:
        header = stream.read(HEADER_READ_BYTES)
    finally:
        stream.seek(pos)
    validate_file_header(header, extension)


__all__ = [
    "HEADER_READ_BYTES",
    "InvalidInputError",
    "is_invalid_input_error",
    "validate_file_header",
    "validate_upload_header",
]
