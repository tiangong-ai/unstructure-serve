"""Dedicated SDK for normal SCI PDF jobs. Never load the two SDKs together."""

from collections import Counter
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PROFILE = "mineru-4.4.6/sci-v2"
VERSIONS = {"mineru": "4.4.6", "docvortex": "0.8.13", "mineru-vl-utils": "2.0.9"}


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
    # This runs inside the existing supervised parse process group.
    if backend != "advanced":
        raise ValueError("Invalid SCI tier")
    project = Path(__file__).resolve().parents[2]
    python = project / ".venv-sci446/bin/python"
    output = Path(output).resolve()
    env = os.environ.copy()
    for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(name, None)
    env.update(MINERU_LONG_PAGE_PAGINATION="off", PYTHONNOUSERSITE="1")
    subprocess.run(
        [
            str(python),
            "-B",
            "-m",
            "src.services.sci_runner",
            str(Path(source).resolve()),
            str(output),
        ],
        cwd=project,
        env=env,
        check=True,
    )
    result = json.loads((output / "sci446.json").read_bytes())
    if result["versions"] != VERSIONS:
        raise RuntimeError("Invalid SCI SDK")
    folder = (output / result["directory"]).resolve()
    if not folder.is_relative_to(output) or not (folder / "middle_json.json").is_file():
        raise RuntimeError("Invalid SCI artifacts")
    return result["content"], str(folder), None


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


def main(source, output):
    actual = {name: version(name) for name in VERSIONS}
    if actual != VERSIONS or os.environ.get("MINERU_LONG_PAGE_PAGINATION") != "off":
        raise RuntimeError("SCI SDK or physical page profile mismatch")
    from src.services.mineru_service_full import parse_doc

    content, folder, _ = parse_doc([source], output / "artifacts", tier="advanced")
    if not content:
        raise ValueError("No structured evidence")
    content = preserve_image_rows(source, content)
    result = dict(versions=actual, directory=str(Path(folder).relative_to(output)), content=content)
    (output / "sci446.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
