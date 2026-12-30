"""SCI PDF parsing profile running inside the unified main application SDK."""

from collections import Counter
import os
from pathlib import Path
import re

# Wire-compatibility envelope identifier checked by downstream sci-backfill
# (internal/artifact/artifact.go: Structured). Runtime package versions are
# recorded separately in durable_pipeline._execution_profile().
PROFILE = "mineru-4.4.6/sci-v2"


def selected(record):
    """The gateway forwards the multipart basename unchanged and fingerprints it."""
    opts = record["options"]
    return (
        record["mode"] == "parse"
        and opts.get("priority", "normal") == "normal"
        and opts.get("backend") == "advanced"
        and opts.get("chunk_type") is True
        and opts.get("return_txt") is True
        and bool(record.get("source_sha256"))
        and record.get("source") == f"input/sci-v2-{record['source_sha256']}.pdf"
    )


def parse_isolated(source, output, *, backend):
    """Parse an SCI PDF inside the supervised parse process with physical pagination."""
    if backend != "advanced":
        raise ValueError("Invalid SCI tier")
    from src.services.mineru_service_full import parse_doc

    if os.environ.get("MINERU_LONG_PAGE_PAGINATION") != "off":
        raise RuntimeError("SCI parse requires MINERU_LONG_PAGE_PAGINATION=off")
    source_path = Path(source).resolve()
    output_dir = Path(output).resolve()
    content, folder, _ = parse_doc([source_path], output_dir / "artifacts", tier="advanced")
    if not content:
        raise ValueError("No structured evidence")
    content = preserve_image_rows(source_path, content)
    folder_path = Path(folder).resolve()
    if not folder_path.is_relative_to(output_dir) or not (folder_path / "middle_json.json").is_file():
        raise RuntimeError("Invalid SCI artifacts")
    return content, str(folder_path), None


def _missing_rows(text, caption):
    # A chart and a nearby table may share one visual box. Keep consecutive
    # numeric lines verbatim, never guess their columns or create table HTML.
    def numbers(value):
        return Counter(re.findall(r"\d+(?:[.,]\d+)?", value))

    group = []
    for line in [*text.splitlines(), ""]:
        if len(line.split()) >= 3 and numbers(line).total() >= 2:
            group.append(line)
            continue
        if len(group) >= 4:
            rows = "\n".join(group)
            if (numbers(rows) - numbers(caption)).total() >= 8:
                yield rows
        group = []


def preserve_image_rows(source, content):
    import pypdfium2 as pdfium

    result = []
    with pdfium.PdfDocument(str(source)) as doc:
        for item in content:
            result.append(item)
            if item["type"] != "image" or not item.get("bbox") or item.get("bbox_normalized"):
                continue
            page = doc[item["page_idx"]]
            try:
                w, h = page.get_size()
                if page.get_rotation() or tuple(page.get_bbox()) != (0, 0, w, h):
                    continue
                left, top, right, bottom = item["bbox"]
                if not (0 <= left < right <= w and 0 <= top < bottom <= h):
                    continue
                layer = page.get_textpage()
                try:
                    text = layer.get_text_bounded(left, h - bottom, right, h - top)
                finally:
                    layer.close()
            finally:
                page.close()
            for rows in _missing_rows(text, "\n".join(item.get("img_caption") or [])):
                result.append(
                    dict(
                        type="text",
                        text=rows,
                        page_idx=item["page_idx"],
                        bbox=item["bbox"],
                        page_size=[w, h],
                        origin="pdf_image_text",
                    )
                )
    return result
