"""Unit tests for upload magic-byte validation and InvalidInput classification."""

from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from starlette.datastructures import UploadFile

from src.services.gpu_scheduler import run_isolated_call
from src.utils.file_validation import (
    HEADER_READ_BYTES,
    InvalidInputError,
    is_invalid_input_error,
    validate_file_header,
    validate_upload_header,
)


def _child_raise_invalid_request():
    from mineru.errors import InvalidRequestError

    raise InvalidRequestError("file_corrupted", "Corrupted PDF payload")


def _child_raise_invalid_input():
    raise InvalidInputError("Corrupted image stream")


def _child_raise_node_error():
    raise FileNotFoundError("Missing ONNX runtime artifact")


@pytest.mark.parametrize(
    ("ext", "payload"),
    [
        (".pdf", b"%PDF-1.7\n"),
        (".pdf", b"\x00\x00  %PDF-1.4\n"),
        (".jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF"),
        (".jpeg", b"\xff\xd8\xff\xe1\x00\x10Exif"),
        (".png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"),
        (".webp", b"RIFF\x24\x00\x00\x00WEBPVP8 "),
        (".bmp", b"BM\x36\x00\x00\x00"),
        (".tif", b"II*\x00\x08\x00\x00\x00"),
        (".tiff", b"MM\x00*\x00\x00\x00\x08"),
        (".docx", b"PK\x03\x04\x14\x00"),
        (".docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"),  # encrypted OOXML container
        (".xlsx", b"PK\x03\x04\x14\x00"),
        (".pptx", b"PK\x03\x04\x14\x00"),
        (".odt", b"PK\x03\x04\x14\x00"),
        (".doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"),
        (".doc", b"{\\rtf1\\ansi"),
        (".doc", b"<?xml version='1.0'?>"),
        (".xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"),
        (".xls", b"<?xml version='1.0'?>"),
        (".xls", b"\x09\x04\x06\x00"),
    ],
)
def test_validate_file_header_accepts_matching_signatures(ext, payload):
    validate_file_header(payload, ext)


@pytest.mark.parametrize(
    ("ext", "payload", "expect_html"),
    [
        (".pdf", b"", False),
        (".pdf", b"<!DOCTYPE html><html><body>502 Bad Gateway SECRET</body></html>", True),
        (".pdf", b"\xef\xbb\xbf  <html><body>Access Denied</body></html>", True),
        (".pdf", b"plain text pretending to be pdf", False),
        (".jpg", b"<!DOCTYPE html><html>not a jpeg</html>", True),
        (".png", b"\xff\xd8\xff\xe0jpeg-in-png", False),
        (".webp", b"RIFF\x00\x00\x00\x00WAVEfmt ", False),
        (".bmp", b"NOTBMP", False),
        (".tif", b"GIF89a", False),
        (".docx", b"<!DOCTYPE html><html>login page</html>", True),
        (".doc", b"<!DOCTYPE html><html>404 not found</html>", True),
        (".xls", b"<html><body>error</body></html>", True),
    ],
)
def test_validate_file_header_rejects_mismatched_or_empty_files(ext, payload, expect_html):
    with pytest.raises(InvalidInputError) as exc_info:
        validate_file_header(payload, ext)
    message = str(exc_info.value)
    assert "SECRET" not in message
    assert "502 Bad Gateway" not in message
    if expect_html:
        assert "HTML" in message


def test_validate_upload_header_uses_bounded_read_and_rewinds():
    reads = []

    class TrackingStream(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            return super().read(size)

    raw = b"%PDF-1.7\n" + b"x" * (HEADER_READ_BYTES * 3)
    stream = TrackingStream(raw)
    upload = UploadFile(stream, filename="report.pdf")

    validate_upload_header(upload, ".pdf")

    assert reads == [HEADER_READ_BYTES]
    assert stream.tell() == 0
    assert stream.read() == raw


def test_is_invalid_input_error_distinguishes_client_and_node_failures():
    from mineru.errors import InvalidRequestError

    assert is_invalid_input_error(InvalidInputError("bad header"))
    assert is_invalid_input_error(InvalidRequestError("file_corrupted", "corrupted"))
    assert not is_invalid_input_error(RuntimeError("node error"))
    assert not is_invalid_input_error(FileNotFoundError("missing model"))
    assert not is_invalid_input_error(SimpleNamespace())  # type: ignore[arg-type]


def test_isolated_call_preserves_invalid_input_classification():
    with pytest.raises(InvalidInputError, match="Corrupted PDF payload"):
        run_isolated_call(_child_raise_invalid_request, hard_timeout=15)

    with pytest.raises(InvalidInputError, match="Corrupted image stream"):
        run_isolated_call(_child_raise_invalid_input, hard_timeout=15)

    with pytest.raises(RuntimeError, match="Missing ONNX runtime artifact") as exc_info:
        run_isolated_call(_child_raise_node_error, hard_timeout=15)
    assert not isinstance(exc_info.value, InvalidInputError)
